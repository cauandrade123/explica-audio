"""Voice engines for Explica Áudio.

This file runs inside the private virtual environment that explica_audio.py
creates in ~/.explica-audio/venv. It reads one JSON request on stdin and prints
one JSON result as the last line of stdout. Progress and logs go to stderr.
It never downloads anything: explica_audio.py puts the model files in place first.

Engines (both run on the CPU, with ONNX Runtime, and need no PyTorch):
  kitten  Kitten TTS 2 Mini (KittenML, Apache-2.0): Portuguese.
  kokoro  Kokoro 82M (Apache-2.0) through kokoro-onnx, int8 model: English.

The text arrives in paragraphs ("segmentos"), each with the pause that follows it. A whole
paragraph is spoken at once, because a voice that gets one sentence at a time sounds flat.
What the model leaves out is the breath between sentences, so that is added afterwards.

Requests:
  {"acao": "sintetizar", "motor", "segmentos", "idioma", "voz", "velocidade", "saida",
   "pasta" (kitten) | "modelo" + "vozes" (kokoro)}
  {"acao": "mp3", "audio"}            write a small .mp3 next to a .wav
  {"acao": "vozes", "motor", "segmentos", "idioma", "velocidade", "pasta_saida", "limite",
   "rotulo", and the engine files as in "sintetizar"}
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
import time
import traceback
import types
import wave
from pathlib import Path

import numpy as np

KOKORO_DEFAULT_VOICE = "af_heart"
KOKORO_PREFIXES = ("af_", "am_", "bf_", "bm_")
KOKORO_CHARS = 350                # what fits in one call; longer text is grouped by sentences
LEAD_IN_S = 0.15
TAIL_S = 0.35
# The silence between two sentences, in seconds at speed 1.0. Left alone, the model stops for
# 0.04 to 0.24 s, which sounds rushed.
BREATH = 0.35
QUIET_DB = -32.0                  # below the loudest moment by this much counts as a pause
SPEECH_DB = -20.0                 # every voice is brought to this average loudness

# A sentence ends at . ! ? or … (and any closing quote), before a capital letter, a digit
# or an opening quote.
SENTENCE_END = re.compile(r"[.!?…]+[\"”’)\]]*(?=\s+[\"“‘(\[¿¡]?[A-ZÀ-ÖØ-Þ0-9])")


class EngineError(Exception):
    def __init__(self, message: str, dica: str = ""):
        super().__init__(message)
        self.dica = dica


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def stub_huggingface_hub() -> None:
    """kittenml imports huggingface_hub at the top of its modules, but with a local model
    folder it never calls it. A stub saves the ~25 MB package and its dependencies."""
    if "huggingface_hub" in sys.modules or importlib.util.find_spec("huggingface_hub") is not None:
        return

    def offline(*_args, **_kwargs):
        raise EngineError("o modelo de voz não está completo nesta pasta",
                          "Rode /explica-audio setup para baixar o que falta.")

    module = types.ModuleType("huggingface_hub")
    module.hf_hub_download = offline
    module.snapshot_download = offline
    sys.modules["huggingface_hub"] = module


def write_wav(path: Path, audio, sample_rate: int) -> float:
    """float audio in [-1, 1] -> 16-bit mono WAV. Returns the duration in seconds."""
    samples = np.clip(np.asarray(audio, dtype=np.float32).reshape(-1), -1.0, 1.0)
    pcm = (samples * 32767.0).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(int(sample_rate))
        out.writeframes(pcm.tobytes())
    return len(samples) / float(sample_rate)


def write_mp3(wav_path: Path, bitrate: int = 64) -> bool:
    """A small MP3 next to the WAV, for the player in the chat. The WAV stays: the system
    players use it. Without the encoder the player falls back to the WAV."""
    try:
        import lameenc
    except ImportError:
        return False
    with wave.open(str(wav_path), "rb") as audio:
        rate, channels = audio.getframerate(), audio.getnchannels()
        pcm = audio.readframes(audio.getnframes())
    encoder = lameenc.Encoder()
    encoder.set_bit_rate(bitrate)
    encoder.set_in_sample_rate(rate)
    encoder.set_channels(channels)
    encoder.set_quality(2)
    encoder.silence()
    data = encoder.encode(pcm) + encoder.flush()
    target = wav_path.with_suffix(".mp3")
    partial = target.with_suffix(".mp3.part")
    partial.write_bytes(bytes(data))
    partial.replace(target)
    return True


def convert(request: dict) -> dict:
    return {"mp3": write_mp3(Path(request["audio"]))}


def trim_silence(audio, sample_rate: int, quiet_db: float = -45.0, keep_start: float = 0.02,
                 keep_end: float = 0.06):
    """Cut the silence the model leaves around a take, so every pause is the one we chose.
    Quiet is measured against the loudest 10 ms frame; soft word endings are kept."""
    samples = np.asarray(audio, dtype=np.float32).reshape(-1)
    loudness, frame = loudness_10ms(samples, sample_rate)
    if not loudness.size:
        return samples
    peak = float(loudness.max())
    if peak <= 0:
        return samples[:0]
    loud = np.nonzero(loudness > peak * 10 ** (quiet_db / 20))[0]
    start = max(0, int(loud[0]) * frame - int(keep_start * sample_rate))
    end = min(samples.size, (int(loud[-1]) + 1) * frame + int(keep_end * sample_rate))
    return samples[start:end]


def loudness_10ms(samples, sample_rate: int):
    frame = max(1, int(sample_rate * 0.01))
    usable = samples.size // frame * frame
    return np.sqrt((samples[:usable].reshape(-1, frame) ** 2).mean(axis=1)), frame


def add_breaths(audio, durations, symbols: list[str], sample_rate: int, breath: float):
    """Lengthen the stops between the sentences of one take up to `breath` seconds.

    durations: how many frames each token lasted, as the model reports it
    symbols:   the character of each token ("" for the padding ones)
    The cut goes in the quietest point of the stop, so no word is touched."""
    samples = np.asarray(audio, dtype=np.float32).reshape(-1)
    lengths = np.asarray(durations, dtype=np.float64).reshape(-1)
    if len(lengths) != len(symbols) or not samples.size or lengths.sum() <= 0:
        raise ValueError("durations and symbols don't match")
    ends = np.cumsum(lengths) * samples.size / lengths.sum()
    starts = np.concatenate([[0.0], ends[:-1]])
    loudness, frame = loudness_10ms(samples, sample_rate)
    if not loudness.size:
        return samples
    quiet = loudness.max() * 10 ** (QUIET_DB / 20)
    last_spoken = max((i for i, c in enumerate(symbols) if c.isalpha()), default=-1)
    parts, previous = [], 0
    for index, symbol in enumerate(symbols):
        if symbol not in (".", "?", "!", "…") or index > last_spoken:
            continue
        after = min(index + 1, len(symbols) - 1)
        first = max(0, int(starts[index]) // frame - 6)
        last = min(loudness.size, int(ends[after]) // frame + 6)
        if last <= first:
            continue
        middle = first + int(np.argmin(loudness[first:last]))
        low = high = middle
        stop = 0.0
        if loudness[middle] < quiet:
            while low > 0 and loudness[low - 1] < quiet:
                low -= 1
            while high < loudness.size - 1 and loudness[high + 1] < quiet:
                high += 1
            stop = (high - low + 1) * frame / sample_rate
        missing = breath * (1.15 if symbol == "?" else 1.0) - stop
        cut = (low + high + 1) // 2 * frame
        if missing > 0.02 and cut > previous:
            parts += [fade_edges(samples[previous:cut], sample_rate), silence(missing, sample_rate)]
            previous = cut
    parts.append(fade_edges(samples[previous:], sample_rate))
    return np.concatenate(parts)


def fade_edges(samples, sample_rate: int, seconds: float = 0.005):
    """A very short fade on both ends, so that cutting never clicks."""
    faded = np.array(samples, dtype=np.float32)
    n = min(int(seconds * sample_rate), faded.size // 8)
    if n:
        ramp = np.linspace(0, 1, n, dtype=np.float32)
        faded[:n] *= ramp
        faded[-n:] *= ramp[::-1]
    return faded


def level(audio):
    """The same loudness for every voice and every explanation, without clipping."""
    samples = np.asarray(audio, dtype=np.float32)
    peak = float(np.abs(samples).max()) if samples.size else 0.0
    if peak <= 0:
        return samples
    speech = samples[np.abs(samples) > peak * 0.03]
    gain = 10 ** (SPEECH_DB / 20) / float(np.sqrt((speech ** 2).mean()))
    return samples * min(gain, 0.89 / peak)


def silence(seconds: float, sample_rate: int):
    return np.zeros(max(0, int(seconds * sample_rate)), dtype=np.float32)


def group_sentences(text: str, limit: int) -> list[str]:
    """Split at sentence ends into groups of up to `limit` characters (a longer sentence stays whole)."""
    sentences, start = [], 0
    for match in SENTENCE_END.finditer(text):
        sentences.append(text[start:match.end()].strip())
        start = match.end()
    sentences.append(text[start:].strip())
    groups: list[str] = []
    for sentence in filter(None, sentences):
        if groups and len(groups[-1]) + 1 + len(sentence) <= limit:
            groups[-1] = f"{groups[-1]} {sentence}"
        else:
            groups.append(sentence)
    return groups


def join_takes(takes: list, sample_rate: int, breath: float):
    """Takes of the same paragraph, one breath apart (trim_silence keeps 0.08 s of it)."""
    parts = []
    for index, take in enumerate(takes):
        if index:
            parts.append(silence(breath - 0.08, sample_rate))
        parts.append(trim_silence(take, sample_rate))
    return np.concatenate(parts) if parts else silence(0, sample_rate)


class KittenEngine:
    name = "kitten"

    def __init__(self, folder: Path):
        stub_huggingface_hub()
        try:
            from kittenml import KittenTTS
        except ImportError as error:
            raise EngineError("o pacote kittenml não está instalado",
                              "Rode /explica-audio setup para refazer o ambiente de voz.") from error
        if not (folder / "config.json").is_file():
            raise EngineError("o modelo Kitten não foi baixado", "Rode /explica-audio setup.")
        log("Carregando o Kitten TTS 2 Mini...")
        self.model = KittenTTS(str(folder), weights="int8")
        self.sample_rate = int(self.model.sample_rate)

    def voices(self, language: str) -> list[dict]:
        return [{"id": v["name"], "nome": v["name"], "descricao": v.get("description", "")}
                for v in self.model.voices(language)]

    def say(self, text: str, language: str, voice: str | None, speed: float):
        breath = BREATH / max(0.5, speed)
        try:
            return self._say_with_breaths(text, language, voice, speed, breath), self.sample_rate
        except (AttributeError, IndexError, KeyError, TypeError, ValueError) as error:
            # Built on the inner methods of the pinned kittenml. If they change, speak without the breaths.
            log(f"  sem respiros entre as frases ({type(error).__name__}: {error})")
            return self.model.generate(text, voice=voice or None, language=language, speed=speed), self.sample_rate

    def _say_with_breaths(self, text: str, language: str, voice: str | None, speed: float, breath: float):
        model = self.model
        code, key = model.resolve_voice(voice or None, language)
        styles = model._pack(code, key)
        takes = []
        for phonemes in model.frontend(text, code)[0]:
            tokens = model._tokens(phonemes)
            symbols = ["", *(c for c in phonemes if c in model.vocab or c in "()"), "", ""]
            style = styles[min(len(tokens) - 1, styles.shape[0] - 1)][None]
            wave_out, durations = model._run(code, tokens, style, float(speed))
            takes.append(add_breaths(np.clip(wave_out, -1, 1), durations, symbols, self.sample_rate, breath))
        return join_takes(takes, self.sample_rate, breath)


class KokoroEngine:
    name = "kokoro"

    def __init__(self, model_path: Path, voices_path: Path):
        try:
            from kokoro_onnx import Kokoro
        except ImportError as error:
            raise EngineError("o pacote kokoro-onnx não está instalado",
                              "Rode /explica-audio setup para refazer o ambiente de voz.") from error
        if not model_path.is_file() or not voices_path.is_file():
            raise EngineError("o modelo Kokoro não foi baixado", "Rode /explica-audio setup.")
        log("Carregando o Kokoro...")
        self.model = Kokoro(str(model_path), str(voices_path))

    def voices(self, language: str) -> list[dict]:
        return [{"id": name, "nome": name, "descricao": ""}
                for name in self.model.get_voices() if name.startswith(KOKORO_PREFIXES)]

    def say(self, text: str, language: str, voice: str | None, speed: float):
        takes, sample_rate = [], 24000
        for group in group_sentences(text, KOKORO_CHARS):
            audio, sample_rate = self.model.create(group, voice=voice or KOKORO_DEFAULT_VOICE,
                                                   speed=float(speed), lang="en-us")
            takes.append(audio)
        return join_takes(takes, int(sample_rate), BREATH / max(0.5, speed)), int(sample_rate)


def load_engine(request: dict):
    if request["motor"] == "kitten":
        return KittenEngine(Path(request["pasta"]))
    if request["motor"] == "kokoro":
        return KokoroEngine(Path(request["modelo"]), Path(request["vozes"]))
    raise EngineError(f"motor desconhecido: {request['motor']!r}")


def speak(engine, segments: list[dict], language: str, voice: str | None, speed: float):
    """Each paragraph in one go, trimmed, then joined with the pause chosen for it."""
    parts, sample_rate = [], None
    for index, segment in enumerate(segments, 1):
        text = str(segment.get("texto") or "").strip()
        if not text:
            continue
        audio, sample_rate = engine.say(text, language, voice, speed)
        parts.append(trim_silence(audio, sample_rate))
        parts.append(silence(float(segment.get("pausa") or 0), sample_rate))
        log(f"  parte {index} de {len(segments)}")
    if sample_rate is None:
        raise EngineError("não havia texto para falar")
    speech = level(np.concatenate(parts))
    return np.concatenate([silence(LEAD_IN_S, sample_rate), speech, silence(TAIL_S, sample_rate)]), sample_rate


def synthesize(request: dict) -> dict:
    engine = load_engine(request)
    started = time.time()
    audio, sample_rate = speak(engine, request["segmentos"], request["idioma"], request.get("voz"),
                               float(request.get("velocidade") or 1.0))
    duration = write_wav(Path(request["saida"]), audio, sample_rate)
    return {"motor": engine.name, "voz": request.get("voz") or "padrão", "duracao_s": round(duration, 2),
            "segundos_gerando": round(time.time() - started, 2)}


def sample_voices(request: dict) -> dict:
    """The same text in each voice, each one introduced by its number."""
    folder, language = Path(request["pasta_saida"]), request["idioma"]
    engine, samples = load_engine(request), []
    for number, voice in enumerate(engine.voices(language)[:int(request.get("limite") or 8)], 1):
        intro = {"texto": request["rotulo"].format(n=number), "pausa": 0.35}
        audio, sample_rate = speak(engine, [intro, *request["segmentos"]], language, voice["nome"],
                                   float(request.get("velocidade") or 1.0))
        target = folder / f"{number:02d}-{voice['nome']}.wav".replace(" ", "_")
        samples.append({**voice, "arquivo": str(target), "duracao_s": round(write_wav(target, audio, sample_rate), 2)})
    return {"amostras": samples}


def hint_for(error: Exception) -> str:
    text = f"{type(error).__name__} {error}".lower()
    if "espeak" in text:
        return "O espeak-ng não carregou. Rode /explica-audio setup para reinstalar o ambiente de voz."
    if "onnx" in text or "protobuf" in text or "invalid_graph" in text or "no such file" in text:
        return "O arquivo do modelo parece incompleto. Apague a pasta modelos em ~/.explica-audio e rode /explica-audio setup."
    return "Rode /explica-audio setup. Se o erro continuar, abra uma issue com esta mensagem."


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        action = request.get("acao")
        handlers = {"sintetizar": synthesize, "vozes": sample_voices, "mp3": convert}
        if action not in handlers:
            raise EngineError(f"ação desconhecida: {action!r}")
        result = {"ok": True, **handlers[action](request)}
        code = 0
    except EngineError as error:
        result, code = {"ok": False, "erro": str(error), "dica": error.dica}, 1
    except Exception as error:  # noqa: BLE001 - every failure must come back as JSON
        traceback.print_exc()
        result, code = {"ok": False, "erro": f"{type(error).__name__}: {error}", "dica": hint_for(error)}, 1
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
