"""The voice of Explica Áudio.

This file runs inside the private virtual environment that explica_audio.py creates in
~/.explica-audio/venv. It reads one JSON request on stdin and prints one JSON result as the
last line of stdout. Progress and logs go to stderr. It never downloads anything:
explica_audio.py puts the model files in place first.

The voice is Supertonic 3 (Supertone): one model for Portuguese and English that runs on the
CPU with ONNX Runtime. It gets several sentences at a time, because one by one they sound
flat, and several parts are spoken at the same time, which takes half as long. What the model
overdoes is its pauses, so those get shorter.

Requests:
  {"acao": "sintetizar", "pasta", "segmentos", "idioma", "voz", "velocidade", "saida"}
  {"acao": "vozes", "pasta", "segmentos", "idioma", "vozes", "velocidade", "pasta_saida"}
  {"acao": "mp3", "audio"}            write a small .mp3 next to a .wav

"segmentos" are the parts to speak, each with the silence that follows it ("pausa").
"""
from __future__ import annotations

import json
import sys
import threading
import time
import traceback
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

PACE = 0.98                       # the model's speed for our 1.0, as approved in the listening test
SLOWEST, FASTEST = 0.7, 2.0       # what the model accepts
STEPS = 10                        # more steps give a finer sound and take longer
SEED = 1                          # see same_noise(); of the ones tried, the liveliest melody
AT_ONCE = 5                       # parts spoken at the same time
LEAD_IN_S, TAIL_S = 0.15, 0.35
KEEP_BEFORE, KEEP_AFTER = 0.03, 0.10          # silence left around each part
QUIET_DB = -32.0                  # this far below the usual loudness of the voice counts as a pause
SHORTEST_PAUSE, LONGEST_PAUSE = 0.12, 0.40    # shorter ones are part of a word; none stays longer
SPEECH_DB = -20.0                 # every voice is brought to this average loudness


class EngineError(Exception):
    def __init__(self, message: str, dica: str = ""):
        super().__init__(message)
        self.dica = dica


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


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


def silence(seconds: float, sample_rate: int):
    return np.zeros(max(0, int(seconds * sample_rate)), dtype=np.float32)


def find_quiet(samples, sample_rate: int):
    """-> (which 10 ms frames are quiet, frame size). The soft breath that the model leaves
    inside its pauses counts as quiet too."""
    frame = max(1, int(sample_rate * 0.01))
    usable = samples.size // frame * frame
    loudness = np.sqrt((samples[:usable].reshape(-1, frame) ** 2).mean(axis=1))
    if not loudness.size:
        return np.zeros(0, dtype=bool), frame
    loudness = np.convolve(loudness, np.ones(3) / 3, "same")
    return loudness < np.percentile(loudness, 95) * 10 ** (QUIET_DB / 20), frame


def trim(audio, sample_rate: int):
    """Cut the silence the model leaves around a part, so the pause there is the one we chose."""
    samples = np.asarray(audio, dtype=np.float32).reshape(-1)
    quiet, frame = find_quiet(samples, sample_rate)
    voiced = np.nonzero(~quiet)[0]
    if not voiced.size:
        return samples[:0]
    start = max(0, int(voiced[0]) * frame - int(KEEP_BEFORE * sample_rate))
    end = min(samples.size, (int(voiced[-1]) + 1) * frame + int(KEEP_AFTER * sample_rate))
    trimmed = samples[start:end].copy()
    fade = min(int(0.03 * sample_rate), trimmed.size)
    trimmed[trimmed.size - fade:] *= np.linspace(1, 0, fade, dtype=np.float32)
    return trimmed


def shorter_pause(seconds: float) -> float:
    """Left alone, the model stops for about 0.4 s at commas and up to 1 s between sentences.
    This keeps a comma shorter than a period while both get close to how people talk."""
    return min(LONGEST_PAUSE, 0.07 + 0.30 * seconds)


def tighten_pauses(audio, sample_rate: int):
    """Take the middle out of every pause. The edges stay, so no word is touched."""
    samples = np.asarray(audio, dtype=np.float32).reshape(-1)
    quiet, frame = find_quiet(samples, sample_rate)
    edges = np.flatnonzero(np.diff(np.concatenate([[False], quiet, [False]]).astype(np.int8)))
    blend = int(0.006 * sample_rate)
    rising = np.linspace(0, 1, blend, dtype=np.float32)
    parts, kept = [], 0
    for start, end in zip(edges[::2], edges[1::2]):
        length = (end - start) * frame / sample_rate
        if start == 0 or end == quiet.size or length <= SHORTEST_PAUSE:
            continue
        half = int(shorter_pause(length) / 2 * sample_rate)
        cut, resume = start * frame + half, end * frame - half
        if resume - cut <= blend:
            continue
        piece = samples[kept:cut + blend].copy()
        piece[-blend:] = piece[-blend:] * rising[::-1] + samples[resume:resume + blend] * rising
        parts.append(piece)
        kept = resume + blend
    if not parts:
        return samples
    return np.concatenate([*parts, samples[kept:]])


def level(audio):
    """The same loudness for every voice and every explanation, without clipping."""
    samples = np.asarray(audio, dtype=np.float32)
    peak = float(np.abs(samples).max()) if samples.size else 0.0
    if peak <= 0:
        return samples
    speech = samples[np.abs(samples) > peak * 0.03]
    gain = 10 ** (SPEECH_DB / 20) / float(np.sqrt((speech ** 2).mean()))
    return samples * min(gain, 0.89 / peak)


def same_noise(core) -> None:
    """The model turns random noise into speech. Always starting from the same noise makes the
    same text sound the same every time, in whatever order the parts are spoken."""
    draw, lock = core.sample_noisy_latent, threading.Lock()

    def sample(duration):
        with lock:
            np.random.seed(SEED)
            return draw(duration)

    core.sample_noisy_latent = sample


class Voice:
    def __init__(self, folder: Path):
        try:
            from supertonic import TTS
        except ImportError as error:
            raise EngineError("o motor de voz não está instalado",
                              "Rode /explica-audio setup para refazer o ambiente de voz.") from error
        if not (folder / "onnx" / "tts.json").is_file():
            raise EngineError("a voz não foi baixada", "Rode /explica-audio setup.")
        log("Carregando a voz...")
        self.model = TTS(model_dir=folder, auto_download=False)
        same_noise(self.model.model)
        self.sample_rate = int(self.model.sample_rate)

    def say(self, text: str, language: str, voice: str, speed: float):
        """One part, without the silence around it and with shorter pauses."""
        _, unknown = self.model.model.text_processor.validate_text(text)
        text = " ".join("".join(c for c in text if c not in unknown).split())
        if not any(c.isalnum() for c in text):
            return silence(0, self.sample_rate)
        audio, _ = self.model.synthesize(text, voice_style=self.model.get_voice_style(voice_name=voice),
                                         total_steps=STEPS, speed=min(FASTEST, max(SLOWEST, speed * PACE)),
                                         lang=language)
        return tighten_pauses(trim(audio, self.sample_rate), self.sample_rate)


def speak(engine, segments: list[dict], language: str, voice: str, speed: float):
    """Speak the parts at the same time, then join them in order with the pause chosen for each."""
    rate = engine.sample_rate
    segments = [s for s in segments if str(s.get("texto") or "").strip()]
    if not segments:
        raise EngineError("não havia texto para falar")
    with ThreadPoolExecutor(AT_ONCE) as pool:
        spoken = list(pool.map(lambda s: engine.say(str(s["texto"]), language, voice, speed), segments))
    parts = []
    for audio, segment in zip(spoken, segments):
        parts += [audio, silence(float(segment.get("pausa") or 0), rate)]
    return np.concatenate([silence(LEAD_IN_S, rate), level(np.concatenate(parts)), silence(TAIL_S, rate)])


def synthesize(request: dict) -> dict:
    engine, started = Voice(Path(request["pasta"])), time.time()
    audio = speak(engine, request["segmentos"], request["idioma"], request["voz"], float(request["velocidade"]))
    duration = write_wav(Path(request["saida"]), audio, engine.sample_rate)
    return {"voz": request["voz"], "duracao_s": round(duration, 2), "segundos_gerando": round(time.time() - started, 2)}


def sample_voices(request: dict) -> dict:
    """The same text in each voice, each one introduced by its name."""
    engine, samples = Voice(Path(request["pasta"])), []
    for voice in request["vozes"]:
        segments = [{"texto": voice["intro"], "pausa": 0.25}, *request["segmentos"]]
        audio = speak(engine, segments, request["idioma"], voice["nome"], float(request["velocidade"]))
        target = Path(request["pasta_saida"]) / f"{voice['nome']}.wav"
        write_wav(target, audio, engine.sample_rate)
        samples.append({"nome": voice["nome"], "arquivo": str(target)})
    return {"amostras": samples}


def hint_for(error: Exception) -> str:
    text = f"{type(error).__name__} {error}".lower()
    if any(word in text for word in ("onnx", "protobuf", "invalid_graph", "no such file", "not found")):
        return "O arquivo da voz parece incompleto. Apague a pasta modelos em ~/.explica-audio e rode /explica-audio setup."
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
