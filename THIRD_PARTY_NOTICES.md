# Third-party notices

Explica Áudio's own code, prompts and word list are MIT-licensed (see `LICENSE`).

The first time it is used, the skill downloads the voice to `~/.explica-audio`. The voice is made of other people's work,
and each part keeps its own license. The full texts are in [`motor/licenses/`](https://github.com/cauandrade123/explica-audio/tree/main/motor/licenses).

| What | Who made it | Where it is used | License |
| --- | --- | --- | --- |
| [ZONOS3-Mini](https://huggingface.co/Zyphra/ZONOS3-Mini), the voice model | Zyphra | `backbone-ptq.gguf`, `steer.gguf`, `zac-q6k.gguf` | Apache-2.0 |
| [ZONOS3-Mini](https://github.com/Zyphra/ZONOS3-Mini), the code that runs it, and its default voices (`vozes.json`) | Zyphra | `explica-voz` and this skill | MIT |
| [ggml](https://github.com/ggml-org/ggml) | the ggml authors | `explica-voz` | MIT |
| [LAME](https://lame.sourceforge.io), which writes the MP3 | the LAME developers | `explica-voz` | LGPL-2.0-or-later |
| [pocketfft](https://gitlab.mpcdf.mpg.de/mtr/pocketfft) | Max-Planck-Society | `explica-voz` | BSD-3-Clause |
| [JSON for Modern C++](https://github.com/nlohmann/json) | Niels Lohmann | `explica-voz` | MIT |

What was changed:

- `zac-q6k.gguf` is ZONOS3-Mini's own `zac-keep2.gguf` in a smaller number format (q6_k), converted with ZONOS3-Mini's
  `quantize-cli`. Nothing else in it is different.
- `explica-voz` uses the sources of ZONOS3-Mini, ggml and LAME as they are, at the versions fixed in `motor/CMakeLists.txt`.
  Anyone can change LAME, or any other part, and build the program again: `motor/README.md` shows how.

The voices are AI-generated. If you publish a recording, say so, and don't use it to deceive anyone or to pass for someone.
