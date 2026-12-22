# Third-party notices

Explica Áudio's own code, prompts and pronunciation list are MIT-licensed (see `LICENSE`).

The repository does **not** bundle any voice model or speech library. On first use, `explica_audio.py`
installs the libraries into a private environment on the user's machine (`~/.explica-audio/venv`) and
downloads the voice itself from huggingface.co. To save space it then deletes parts the voice never loads:
test suites and ONNX Runtime's offline tools. Each one keeps its own license:

| Component | What it does here | License |
| --- | --- | --- |
| [Supertonic 3 model](https://huggingface.co/Supertone/supertonic-3) (Supertone) | The voice, in Portuguese and English | OpenRAIL-M, with use restrictions |
| [supertonic](https://pypi.org/project/supertonic/) (Supertone) | Runs the model from Python | MIT |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime) | Runs neural networks on the CPU | MIT |
| [NumPy](https://numpy.org) | Audio arrays | BSD-3-Clause |
| [lameenc](https://github.com/chrisstaite/lameenc) (LAME) | Writes the small MP3 used by the in-chat player | LGPL-3.0-or-later |

The license of the voice allows free use, commercial use included, within the restrictions in its
Attachment A. Among other things, it forbids using the voice to deceive, impersonate or harm people, and it
asks that published audio be identified as machine-generated. Its full text is downloaded with the voice, to
`~/.explica-audio/modelos/supertonic-3/LICENSE`.

If you redistribute a bundle that includes any of these, follow their licenses.
