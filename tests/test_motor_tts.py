"""Tests for motor_tts.py, with a pretend voice model. They need only numpy.

    uv run --with numpy python -m unittest tests.test_motor_tts -v
"""
from __future__ import annotations

import importlib.util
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

RATE = 24000
FRAME = 600


def pauses(audio, longer_than=0.05):
    """Silent stretches inside the audio, in seconds."""
    loud = np.abs(audio) > 0.01
    where = np.nonzero(loud)[0]
    gaps = np.diff(where) / RATE
    return [round(float(g), 2) for g in gaps if g > longer_than]


class FakeModel:
    """Speaks a loud hum for every letter and silence for punctuation, like the real model does:
    it returns the wave and how many frames each token lasted. A slower token lasts longer."""
    sample_rate = RATE
    vocab = {c: i + 20 for i, c in enumerate("abcdefghijklmnopqrstuvwxyz ,.?!")}

    def __init__(self, stop_frames=4, voices=("beatriz", "iris")):
        self.stop_frames = stop_frames
        self.packs = {name: np.full((510, 256), n + 1.0, dtype=np.float32) for n, name in enumerate(voices)}
        self.styles, self.generated = [], []

    def resolve_voice(self, voice, language):
        return language, (voice or "beatriz").lower()

    def frontend(self, text, language):
        return text.lower().split("|"), []

    def _tokens(self, phonemes):
        return [0] + [self.vocab[c] for c in phonemes if c in self.vocab] + [10, 0]

    def _pack(self, language, key):
        return self.packs[key]

    def _session(self, language):
        return self

    def run(self, _outputs, inputs):
        tokens = inputs["input_ids"][0]
        speeds = np.broadcast_to(inputs["speed"], (len(tokens),))
        self.styles.append(inputs["style"][0])
        names = {v: k for k, v in self.vocab.items()}
        frames = [2 if names.get(t, "") in ("", ",") else self.stop_frames if names[t] in ".?!" else 0 if names[t] == " " else 4
                  for t in tokens]
        frames = [int(round(n / v)) for n, v in zip(frames, speeds)]
        parts = [(0.5 * np.sin(np.arange(n * FRAME) * 0.05 + 0.5) if names.get(t, "").isalpha() else np.zeros(n * FRAME))
                 for t, n in zip(tokens, frames)]
        return np.concatenate(parts).astype(np.float32), np.array(frames)

    def generate(self, text, voice=None, language=None, speed=1.0):
        self.generated.append(text)
        return np.full(RATE, 0.5, dtype=np.float32)


@unittest.skipIf(np is None, "needs numpy")
class BreathTest(unittest.TestCase):
    def engine(self, model, speed_per_sound=True):
        engine = mt.KittenEngine.__new__(mt.KittenEngine)
        engine.model, engine.sample_rate, engine.speed_per_sound = model, RATE, speed_per_sound
        return engine

    def stops(self, text, speed=1.0, **options):
        audio, rate = self.engine(FakeModel(**options)).say(text, "pt", None, speed)
        self.assertEqual(rate, RATE)
        return pauses(audio, 0.08)

    def test_a_short_stop_between_sentences_becomes_a_breath(self):
        self.assertAlmostEqual(self.stops("uma frase. outra frase.")[0], mt.breath_after(2, mt.BREATH), delta=0.03)

    def test_a_long_sentence_is_followed_by_a_longer_breath(self):
        short = self.stops("uma frase. outra frase.")[0]
        long = self.stops("uma frase bem mais longa que a outra para testar. outra frase.")[0]
        self.assertGreater(long, short + 0.05)

    def test_a_stop_that_is_already_long_is_left_alone(self):
        self.assertAlmostEqual(self.stops("uma frase. outra frase.", stop_frames=30)[0], 0.75, delta=0.03)

    def test_a_comma_gets_a_real_pause(self):
        self.assertAlmostEqual(self.stops("uma frase, com virgula.")[0], 0.05 * mt.COMMA_STRETCH, delta=0.03)

    def test_long_paragraphs_breathe_between_chunks_too(self):
        self.assertAlmostEqual(self.stops("uma frase.|outra frase.")[0], mt.BREATH, delta=0.03)

    def test_slower_speech_breathes_longer(self):
        self.assertAlmostEqual(self.stops("uma frase. outra frase.", speed=0.8)[0], mt.breath_after(2, mt.BREATH) / 0.8,
                               delta=0.03)

    def test_a_model_that_takes_a_single_speed_still_breathes(self):
        model = FakeModel()
        run = model.run
        model.run = lambda outputs, inputs: (self.assertEqual(inputs["speed"].shape, (1,)), run(outputs, inputs))[1]
        audio, _ = self.engine(model, speed_per_sound=False).say("uma frase, sim. outra frase.", "pt", None, 1.0)
        self.assertEqual(len(pauses(audio, 0.08)), 1)

    def test_if_the_library_changes_inside_it_still_speaks(self):
        model = FakeModel()
        model._session = None
        with mock.patch.object(mt, "log"):
            audio, _ = self.engine(model).say("uma frase.", "pt", None, 1.0)
        self.assertEqual(model.generated, ["uma frase."])
        self.assertEqual(audio.size, RATE)

    def test_only_the_melody_of_the_default_voice_changes(self):
        model = FakeModel()
        self.engine(model).say("uma frase.", "pt", None, 1.0)
        timbre, melody = model.styles[0][:128], model.styles[0][128:]
        self.assertTrue((timbre == 1.0).all())
        self.assertTrue((melody < 1.0).all())                    # beatriz is 1.0 and iris 2.0: away from iris
        self.engine(model).say("uma frase.", "pt", "Iris", 1.0)
        self.assertTrue((model.styles[1] == 2.0).all())

    def test_without_the_reference_voice_the_melody_stays(self):
        model = FakeModel(voices=("beatriz",))
        self.engine(model).say("uma frase.", "pt", None, 1.0)
        self.assertTrue((model.styles[0] == 1.0).all())


class SpeedInputTest(unittest.TestCase):
    DECLARED = b"\x0a\x05speed\x12\x0a\x0a\x08\x08\x01\x12\x04\x0a\x02\x08\x01"

    @unittest.skipIf(np is None, "needs numpy")
    def test_only_the_declared_size_changes(self):
        model = b"weights" + b"\x0a\x05speed\x12\x0f/Div" + self.DECLARED + b"outputs"
        opened = mt.open_speed_input(model)
        self.assertEqual(len(opened), len(model))
        changed = [i for i, (a, b) in enumerate(zip(model, opened)) if a != b]
        end = model.index(self.DECLARED) + len(self.DECLARED)
        self.assertEqual(changed, [end - 2, end - 1])

    @unittest.skipIf(np is None, "needs numpy")
    def test_an_unknown_model_is_refused(self):
        for model in (b"nothing here", b"\x0a\x05speed\x12\x02ab" + b"x" * 60 + b"\x0a\x02\x08\x01"):
            with self.assertRaises(ValueError):
                mt.open_speed_input(model)


def tone_mix(*parts):
    """(frequency, amplitude) pairs, two seconds."""
    t = np.arange(2 * RATE) / RATE
    return sum(a * np.sin(2 * np.pi * f * t + i) for i, (f, a) in enumerate(parts)).astype(np.float32)


def band_db(audio, low, high):
    power = np.abs(np.fft.rfft(audio * np.hanning(audio.size))) ** 2
    freqs = np.fft.rfftfreq(audio.size, 1 / RATE)
    return 10 * np.log10(power[(freqs >= low) & (freqs < high)].sum() + 1e-12)


@unittest.skipIf(np is None, "needs numpy")
class HissTest(unittest.TestCase):
    VOWEL = ((200, 0.3), (400, 0.2), (800, 0.1), (1600, 0.05), (2800, 0.03))

    def setUp(self):
        noise = np.random.default_rng(1).normal(size=2 * RATE)
        spectrum, freqs = np.fft.rfft(noise), np.fft.rfftfreq(2 * RATE, 1 / RATE)
        self.hiss = np.fft.irfft(spectrum * ((freqs > 4200) & (freqs < 11000)), 2 * RATE).astype(np.float32)
        self.hiss /= np.abs(self.hiss).max()
        self.vowel = tone_mix(*self.VOWEL)

    def test_breath_on_the_vowels_goes_down_and_the_voice_stays(self):
        breathy = self.vowel + 0.08 * self.hiss
        clean = mt.soften_hiss(breathy, RATE)
        self.assertEqual(clean.size, breathy.size)
        self.assertLess(band_db(clean, 4500, 11000), band_db(breathy, 4500, 11000) - 6)
        self.assertAlmostEqual(band_db(clean, 100, 3300), band_db(breathy, 100, 3300), delta=0.1)

    def test_consonants_stay_sharp(self):
        audio = np.concatenate([self.vowel + 0.08 * self.hiss, 0.3 * self.hiss, self.vowel + 0.08 * self.hiss])
        clean = mt.soften_hiss(audio, RATE)
        middle = slice(int(2.2 * RATE), int(3.8 * RATE))
        self.assertAlmostEqual(band_db(clean[middle], 6500, 11000), band_db(audio[middle], 6500, 11000), delta=1.0)

    def test_a_clean_voice_is_left_as_it_is(self):
        clean = self.vowel + 0.002 * self.hiss
        self.assertTrue(np.array_equal(mt.soften_hiss(clean, RATE), clean))

    def test_silence_and_very_short_audio_pass_through(self):
        for audio in (np.zeros(RATE, dtype=np.float32), self.vowel[:2000], np.zeros(0, dtype=np.float32)):
            self.assertTrue(np.array_equal(mt.soften_hiss(audio, RATE), audio))


@unittest.skipIf(np is None, "needs numpy")
class SpeakTest(unittest.TestCase):
    class Engine:
        def __init__(self, volume):
            self.volume, self.said = volume, []

        def say(self, text, language, voice, speed):
            self.said.append(text)
            return self.volume * np.sin(np.arange(RATE) * 0.05 + 0.5).astype(np.float32), RATE

    def setUp(self):
        quiet = mock.patch.object(mt, "log")
        quiet.start()
        self.addCleanup(quiet.stop)

    def test_paragraphs_go_whole_and_keep_their_pause(self):
        engine = self.Engine(0.5)
        audio, _ = mt.speak(engine, [{"texto": "Um. Dois.", "pausa": 0.8}, {"texto": "Três.", "pausa": 0}], "pt", None, 1.0)
        self.assertEqual(engine.said, ["Um. Dois.", "Três."])
        self.assertAlmostEqual(pauses(audio, 0.1)[0], 0.8, delta=0.1)

    def test_every_voice_comes_out_at_the_same_volume(self):
        peaks = [float(np.abs(mt.speak(self.Engine(v), [{"texto": "Oi.", "pausa": 0}], "pt", None, 1.0)[0]).max())
                 for v in (0.05, 0.9)]
        self.assertAlmostEqual(peaks[0], peaks[1], delta=0.02)
        self.assertLessEqual(max(peaks), 0.9)


@unittest.skipIf(np is None, "needs numpy")
class KokoroTest(unittest.TestCase):
    def test_long_english_paragraphs_are_grouped_by_sentences(self):
        text = "First sentence here. " * 30
        groups = mt.group_sentences(text, 200)
        self.assertGreater(len(groups), 2)
        self.assertTrue(all(len(g) <= 200 and g.endswith(".") for g in groups))
        self.assertEqual(" ".join(groups).split(), text.split())

    def test_numbers_and_quotes_do_not_end_a_sentence(self):
        self.assertEqual(mt.group_sentences('Version 2.5 is out. He said "stop." Then it ran.', 30),
                         ["Version 2.5 is out.", 'He said "stop." Then it ran.'])


if __name__ == "__main__":
    unittest.main()
