# explica-voz

The program that speaks for Explica Áudio. It reads a JSON request on stdin, speaks it with [ZONOS3-Mini](https://github.com/Zyphra/ZONOS3-Mini) on the CPU and writes a `.wav` and an `.mp3`. One file, nothing else to install. The request and the answer are described at the top of [`explica-voz.cpp`](explica-voz.cpp).

You only need this folder to change the program or to build it for a computer that has no ready-made version. The skill downloads the ready-made ones from this repository's releases.

## Build

You need CMake 3.19, a C++17 compiler (GCC or Clang), Git and Ninja. The sources of ZONOS3-Mini, ggml and LAME are downloaded at the versions fixed in `CMakeLists.txt`.

```bash
cmake -S motor -B build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build build
ctest --test-dir build
```

The Windows version is built on Ubuntu 24.04, with `g++-mingw-w64-x86-64-posix`:

```bash
cmake -S motor -B build-win -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_SYSTEM_NAME=Windows -DCMAKE_SYSTEM_PROCESSOR=x86_64 \
  -DCMAKE_C_COMPILER=x86_64-w64-mingw32-gcc-posix -DCMAKE_CXX_COMPILER=x86_64-w64-mingw32-g++-posix \
  -DCMAKE_RC_COMPILER=x86_64-w64-mingw32-windres
cmake --build build-win
```

To use your own build, set `EXPLICA_AUDIO_PROGRAMA` to its full path and run `/explica-audio setup`, which downloads the voice.

## The decoder file

`zac-q6k.gguf` turns what the voice says into sound. It is `gguf/zac-keep2.gguf` from [the model's page](https://huggingface.co/Zyphra/ZONOS3-Mini) in a smaller number format: 165 MB instead of 452, and quicker to run on a CPU. On 37 seconds of speech, its spectrum stayed within 0.8 dB of the original's on average, and the silences were just as quiet.

```bash
git clone https://github.com/Zyphra/ZONOS3-Mini && git -C ZONOS3-Mini submodule update --init servers/ggml/ggml third_party/zyphra-textnorm
cmake -S ZONOS3-Mini/servers/ggml -B ggml-build -DCMAKE_BUILD_TYPE=Release
cmake --build ggml-build --target quantize-cli
ggml-build/quantize-cli zac-keep2.gguf zac-q6k.gguf q6_k
```

## Release

1. When the program changes, raise `VERSION` in `explica-voz.cpp`.
2. Run the workflow [`motor.yml`](../.github/workflows/motor.yml) by hand. It builds everything and publishes the release `voz-<version>`, with the size and the SHA-256 of each file.
3. Copy them to `PROGRAMS` and `MODEL_FILES` in `explica_audio.py`, with the new `PROGRAM_VERSION`. Then run [`voz.yml`](../.github/workflows/voz.yml), which installs the skill and speaks on the three systems.
