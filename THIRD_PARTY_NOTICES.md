# Third-party notices

Explica Áudio's own code, prompts and pronunciation list are MIT-licensed (see `LICENSE`).

The repository does **not** bundle any voice model or speech library. On first use, `explica_audio.py`
installs these into a private environment on the user's machine (`~/.explica-audio/venv`) and downloads the
models itself (from huggingface.co and github.com). To save space it then deletes parts the voice never loads:
test suites, ONNX Runtime's offline tools and the espeak-ng dictionaries of languages the skill doesn't speak. Each one keeps its own license:

| Component | What it does here | License |
| --- | --- | --- |
| [kittenml](https://pypi.org/project/kittenml/) and the Kitten TTS 2 Mini model (KittenML) | Default voice for Portuguese and other non-English languages | Apache-2.0 |
| [kokoro-onnx](https://github.com/thewh1teagle/kokoro-onnx) and the Kokoro-82M model (hexgrad) | Voice for English | See each project (the Kokoro-82M weights are Apache-2.0) |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime) | Runs the models on the CPU | MIT |
| [phonemizer](https://github.com/bootphon/phonemizer) | Turns text into phonemes | GPL-3.0-or-later |
| [espeakng-loader](https://pypi.org/project/espeakng-loader/), which ships [espeak-ng](https://github.com/espeak-ng/espeak-ng) | Phoneme rules for each language | espeak-ng is GPL-3.0 |
| [NumPy](https://numpy.org) | Audio arrays | BSD-3-Clause |
| [lameenc](https://github.com/chrisstaite/lameenc) (LAME) | Writes the small MP3 used by the in-chat player | LGPL-3.0-or-later |

If you redistribute a bundle that includes any of these, follow their licenses.
