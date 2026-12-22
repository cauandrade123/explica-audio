"""Tests for motor_tts.py, with a pretend voice model. They need only numpy.

    uv run --with numpy python -m unittest tests.test_motor_tts -v
"""
from __future__ import annotations

import importlib.util
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    import numpy as np
except ImportError:
    np = None

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "explica-audio" / "scripts" / "motor_tts.py"
if np is not None:
    spec = importlib.util.spec_from_file_location("motor_tts", SCRIPT)
    mt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mt)

RATE = 44100


def hum(seconds, volume=0.5):
    return (volume * np.sin(np.arange(int(seconds * RATE)) * 0.05 + 0.5)).astype(np.float32)


def quiet(seconds, volume=0.0):
    """Silence, or the very soft breath the model leaves inside its pauses."""
    n = int(seconds * RATE)
    return (volume * np.random.default_rng(1).normal(size=n)).astype(np.float32)


def pauses(audio, longer_than=0.05):
    """Quiet stretches inside the audio, in seconds."""
    where = np.nonzero(np.abs(audio) > 0.03)[0]
    gaps = np.diff(where) / RATE
    return [round(float(g), 2) for g in gaps if g > longer_than]


class FakeModel:
    """Speaks a hum per word. Like the real one, it stops for a long time at commas and
    periods and leaves silence around everything."""

    sample_rate = RATE

    def __init__(self, breath=0.0):
        self.breath, self.calls = breath, []
        self.model = mock.Mock()
        self.model.text_processor.validate_text = lambda t: ("☃" not in t, ["☃"] if "☃" in t else [])

    def get_voice_style(self, voice_name):
        return voice_name

    def synthesize(self, text, voice_style, total_steps, speed, lang):
        self.calls.append({"text": text, "voice": voice_style, "steps": total_steps, "speed": speed, "lang": lang})
        parts = [quiet(0.3)]
        for word in text.split():
            parts += [hum(0.2), quiet({",": 0.45, ".": 0.9, "?": 0.9}.get(word[-1], 0.02), self.breath)]
        return np.concatenate(parts)[None], np.array([1.0])


@unittest.skipIf(np is None, "needs numpy")
class VoiceTest(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(mt, "log")
        patch.start()
        self.addCleanup(patch.stop)

    def voice(self, **options):
        voice = mt.Voice.__new__(mt.Voice)
        voice.model, voice.sample_rate = FakeModel(**options), RATE
        return voice

    def test_pauses_get_shorter_and_keep_their_order(self):
        audio = self.voice().say("uma frase, sim. outra frase aqui.", "pt", "F2", 1.0)
        comma, period = pauses(audio)
        self.assertAlmostEqual(comma, mt.shorter_pause(0.45), delta=0.03)
        self.assertAlmostEqual(period, mt.shorter_pause(0.9), delta=0.03)
        self.assertLess(comma, period)
        self.assertLessEqual(period, mt.LONGEST_PAUSE + 0.03)

    def test_the_soft_breath_inside_a_pause_counts_as_pause(self):
        audio = self.voice(breath=0.004).say("uma frase, sim. outra frase aqui.", "pt", "F2", 1.0)
        self.assertEqual(len(pauses(audio)), 2)
        self.assertLess(max(pauses(audio)), 0.45)

    def test_short_stops_inside_a_word_are_left_alone(self):
        audio = np.concatenate([hum(0.3), quiet(0.08), hum(0.3)])
        self.assertTrue(np.array_equal(mt.tighten_pauses(audio, RATE), audio))

    def test_silence_around_the_paragraph_is_trimmed(self):
        audio = self.voice().say("uma frase.", "pt", "F2", 1.0)
        spoken = 0.2 + 0.02 + 0.2
        self.assertAlmostEqual(audio.size / RATE, mt.KEEP_BEFORE + spoken + mt.KEEP_AFTER, delta=0.03)

    def test_what_the_model_is_asked(self):
        voice = self.voice()
        voice.say("uma frase.", "en", "M1", 1.1)
        call = voice.model.calls[0]
        self.assertEqual((call["voice"], call["lang"], call["steps"]), ("M1", "en", mt.STEPS))
        self.assertAlmostEqual(call["speed"], 1.1 * mt.PACE)

    def test_speed_stays_within_what_the_model_accepts(self):
        voice = self.voice()
        for speed in (0.1, 9):
            voice.say("uma frase.", "pt", "F2", speed)
        self.assertEqual([c["speed"] for c in voice.model.calls], [0.7, 2.0])

    def test_characters_the_model_does_not_know_are_dropped(self):
        voice = self.voice()
        voice.say("uma frase ☃ aqui.", "pt", "F2", 1.0)
        self.assertEqual(voice.model.calls[0]["text"], "uma frase aqui.")

    def test_a_paragraph_with_only_symbols_is_skipped(self):
        voice = self.voice()
        self.assertEqual(voice.say("--- ☃", "pt", "F2", 1.0).size, 0)
        self.assertEqual(voice.model.calls, [])


@unittest.skipIf(np is None, "needs numpy")
class SpeakTest(unittest.TestCase):
    class Echo:
        sample_rate = RATE

        def __init__(self, volume):
            self.volume, self.said = volume, []

        def say(self, text, language, voice, speed):
            self.said.append(text)
            return hum(1.0, self.volume)

    def setUp(self):
        patch = mock.patch.object(mt, "log")
        patch.start()
        self.addCleanup(patch.stop)

    def test_paragraphs_go_whole_and_keep_their_pause(self):
        voice = self.Echo(0.5)
        audio = mt.speak(voice, [{"texto": "Um. Dois.", "pausa": 0.5}, {"texto": "Três.", "pausa": 0}], "pt", "F2", 1.0)
        self.assertEqual(sorted(voice.said), ["Três.", "Um. Dois."])
        self.assertAlmostEqual(pauses(audio)[0], 0.5, delta=0.03)
        self.assertAlmostEqual(audio.size / RATE, mt.LEAD_IN_S + 2.5 + mt.TAIL_S, delta=0.03)

    def test_every_voice_comes_out_at_the_same_volume(self):
        peaks = [float(np.abs(mt.speak(self.Echo(v), [{"texto": "Oi.", "pausa": 0}], "pt", "F2", 1.0)).max())
                 for v in (0.05, 0.9)]
        self.assertAlmostEqual(peaks[0], peaks[1], delta=0.02)
        self.assertLessEqual(max(peaks), 0.9)

    def test_nothing_to_say_is_a_clear_error(self):
        with self.assertRaises(mt.EngineError):
            mt.speak(self.Echo(0.5), [{"texto": "  ", "pausa": 0}], "pt", "F2", 1.0)

    def test_parts_are_spoken_at_the_same_time_and_joined_in_order(self):
        together = threading.Barrier(3)

        class Slow(self.Echo):
            def say(self, text, *_args):
                together.wait(timeout=5)             # breaks unless the three are here at once
                time.sleep(0.1 if text == "Um." else 0)
                return hum({"Um.": 0.3, "Dois.": 0.6, "Três.": 0.9}[text])

        segments = [{"texto": t, "pausa": 0.5} for t in ("Um.", "Dois.", "Três.")]
        audio = mt.speak(Slow(0.5), segments, "pt", "F2", 1.0)
        starts = [round(mt.LEAD_IN_S + x, 1) for x in (0, 0.3 + 0.5, 0.3 + 0.5 + 0.6 + 0.5)]
        for start, length in zip(starts, (0.3, 0.6, 0.9)):
            spoken = audio[int((start + 0.05) * RATE):int((start + length - 0.05) * RATE)]
            self.assertGreater(float(np.sqrt((spoken ** 2).mean())), 0.05)
        self.assertEqual(len(pauses(audio)), 2)

    def test_the_same_text_starts_from_the_same_noise(self):
        core = mock.Mock()
        core.sample_noisy_latent = lambda duration: np.random.randn(duration)
        mt.same_noise(core)
        first = core.sample_noisy_latent(5)
        np.random.randn(3)                          # another part was drawn in between
        self.assertTrue(np.array_equal(core.sample_noisy_latent(5), first))

    def test_one_sample_per_voice(self):
        request = {"pasta": "x", "segmentos": [{"texto": "Oi.", "pausa": 0}], "idioma": "pt", "velocidade": 1.0,
                   "vozes": [{"nome": "F1", "intro": "Voz um."}, {"nome": "M1", "intro": "Voz dois."}]}
        voice = self.Echo(0.5)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(mt, "Voice", lambda folder: voice):
            samples = mt.sample_voices({**request, "pasta_saida": tmp})["amostras"]
            self.assertTrue(all(Path(s["arquivo"]).is_file() for s in samples))
        self.assertEqual([s["nome"] for s in samples], ["F1", "M1"])
        self.assertEqual(sorted(voice.said), ["Oi.", "Oi.", "Voz dois.", "Voz um."])


if __name__ == "__main__":
    unittest.main()
