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
    it returns the wave and how many frames each token lasted."""
    sample_rate = RATE
    vocab = {c: i + 20 for i, c in enumerate("abcdefghijklmnopqrstuvwxyz ,.?!")}

    def __init__(self, stop_frames=4):
        self.stop_frames = stop_frames
        self.generated = []

    def resolve_voice(self, voice, language):
        return language, voice or "beatriz"

    def frontend(self, text, language):
        return text.lower().split("|"), []

    def _tokens(self, phonemes):
        return [0] + [self.vocab[c] for c in phonemes if c in self.vocab] + [10, 0]

    def _pack(self, language, key):
        return np.zeros((510, 4), dtype=np.float32)

    def _run(self, language, tokens, style, speed):
        names = {v: k for k, v in self.vocab.items()}
        frames = [2 if names.get(t, "") in ("", ",") else self.stop_frames if names[t] in ".?!" else 0 if names[t] == " " else 4
                  for t in tokens]
        parts = [(0.5 * np.sin(np.arange(n * FRAME) * 0.05 + 0.5) if names.get(t, "").isalpha() else np.zeros(n * FRAME))
                 for t, n in zip(tokens, frames)]
        return np.concatenate(parts).astype(np.float32), np.array(frames)

    def generate(self, text, voice=None, language=None, speed=1.0):
        self.generated.append(text)
        return np.full(RATE, 0.5, dtype=np.float32)


@unittest.skipIf(np is None, "needs numpy")
class BreathTest(unittest.TestCase):
    def engine(self, model):
        engine = mt.KittenEngine.__new__(mt.KittenEngine)
        engine.model, engine.sample_rate = model, RATE
        return engine

    def test_a_short_stop_between_sentences_becomes_a_breath(self):
        audio, rate = self.engine(FakeModel()).say("uma frase. outra frase, com virgula.", "pt", None, 1.0)
        self.assertEqual(rate, RATE)
        found = pauses(audio, longer_than=0.08)
        self.assertEqual(len(found), 1)                       # the comma keeps its short stop
        self.assertAlmostEqual(found[0], mt.BREATH, delta=0.03)

    def test_a_stop_that_is_already_long_is_left_alone(self):
        audio, _ = self.engine(FakeModel(stop_frames=30)).say("uma frase. outra frase.", "pt", None, 1.0)
        self.assertAlmostEqual(pauses(audio, 0.08)[0], 0.75, delta=0.03)

    def test_long_paragraphs_breathe_between_chunks_too(self):
        audio, _ = self.engine(FakeModel()).say("uma frase.|outra frase.", "pt", None, 1.0)
        self.assertAlmostEqual(pauses(audio, 0.08)[0], mt.BREATH, delta=0.03)

    def test_slower_speech_breathes_longer(self):
        slow, _ = self.engine(FakeModel()).say("uma frase. outra frase.", "pt", None, 0.8)
        self.assertAlmostEqual(pauses(slow, 0.08)[0], mt.BREATH / 0.8, delta=0.03)

    def test_if_the_library_changes_inside_it_still_speaks(self):
        model = FakeModel()
        model._run = None
        with mock.patch.object(mt, "log"):
            audio, _ = self.engine(model).say("uma frase.", "pt", None, 1.0)
        self.assertEqual(model.generated, ["uma frase."])
        self.assertEqual(audio.size, RATE)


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
