#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Explica Áudio: turns an explanation of your code into natural speech.

This script uses only the Python standard library. The voice engines live in a
private virtual environment (~/.explica-audio/venv) that it creates with uv and
drives through motor_tts.py, so installing the skill never needs pip. The voice
model files are downloaded here too, in parallel with the libraries.

Every command prints one JSON object on stdout, except `preparar` and
`setup --fundo`, which print nothing:

  info                         state: ready, installing, delivery mode, voice
  setup [--sem-audio]          install the voice (libraries and model), then say hello
  player [--registrar]         is the in-chat player registered in Claude Code? With
                               --registrar, register it (only after the user said yes)
  preparar                     start the install in the background and return at once
                               (the plugin's SessionStart hook runs it)
  narrar [--sem-tocar]         read the narration JSON on stdin, synthesize, play or hand over
  parar                        stop what is playing on the speakers
  repetir [--tocar]            hand over (or play) the last explanation again
  vozes [nome]                 one sample per voice, all in one audio; with a name, choose it
  velocidade [numero]          show or change how fast it speaks

Environment: EXPLICA_AUDIO_HOME (data folder), EXPLICA_AUDIO_MODO (card|tocar|ambos),
EXPLICA_AUDIO_MOTOR=falso (a quiet tone instead of speech, for tests),
EXPLICA_AUDIO_SEM_TOCAR=1, EXPLICA_AUDIO_SEM_PREPARO=1 (no background install),
HF_ENDPOINT (a Hugging Face mirror).
"""
from __future__ import annotations

import argparse
import array
import http.client
import json
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import wave
from datetime import datetime
from pathlib import Path

VERSION = "0.3.0"
SCRIPTS_DIR = Path(__file__).resolve().parent
ENGINE_SCRIPT = SCRIPTS_DIR / "motor_tts.py"
LEXICON_FILE = SCRIPTS_DIR / "lexico_pt_br.json"

# The engines run in their own venv. Any Python 3.10 to 3.13 already on the machine will
# do, so uv only downloads one when there is none. kittenml and kokoro-onnx come without
# their declared dependencies: kittenml declares PyTorch, transformers and huggingface_hub
# for its big model, and the small ONNX model used here needs only ENGINE_DEPS.
ENGINE_PYTHON = ">=3.10,<3.14"
ENGINE_DEPS = ["onnxruntime>=1.20.1", "numpy>=2.0.2", "phonemizer>=3.4.0", "espeakng-loader>=0.2.4",
               "lameenc>=1.8"]
ENGINE_NODEPS = ["kittenml==0.9.9", "kokoro-onnx==0.6.1"]
ENGINE_SPEC = {"deps": ENGINE_DEPS, "nodeps": ENGINE_NODEPS, "python": ENGINE_PYTHON, "poda": 1}
# espeak-ng dictionaries kept after the install; the other ~100 languages are removed.
ESPEAK_KEEP = ("pt", "en")

KITTEN_REPO = "KittenML/kitten-tts-2-mini"
KITTEN_REVISION = "main"
KOKORO_BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
KOKORO_FILES = {"modelo": "kokoro-v1.0.int8.onnx", "vozes": "voices-v1.0.bin"}

ENGINES = {"pt": "kitten", "en": "kokoro"}      # the languages it speaks, and the engine of each
DEFAULTS = {"velocidade": 0.93, "vozes": {}}
AUDIO_DAYS = 7                                   # older recordings are deleted
PAUSE_PARAGRAPH = 0.75                           # seconds at speed 1.0; slower speech pauses longer
PLAYER_NAME = "explica-audio-player"
PLAYER_SCRIPT = SCRIPTS_DIR / "player_mcp.py"

SAMPLE_TEXT = {
    "pt": "Oi! Eu sou uma das vozes da Explica Áudio. Esta rota recebe o login, valida o token "
          "e salva a sessão no banco. Se você gostar de mim, é só me escolher.",
    "en": "Hi! I am one of the Explica Audio voices. This route receives the login, checks the token "
          "and stores the session in the database. If you like me, just pick me.",
}
HELLO_TEXT = {
    "pt": "Oi! A Explica Áudio está pronta. Quando quiser, é só pedir uma explicação do seu código.",
    "en": "Hi! Explica Audio is ready. Whenever you want, just ask me to explain your code.",
}
VOICE_LABEL = {"pt": "Voz {n}.", "en": "Voice {n}."}
SECRET_WORDS = {"pt": "um valor secreto", "en": "a secret value"}
UV_HINT = ("Instale o uv (macOS/Linux: curl -LsSf https://astral.sh/uv/install.sh | sh · Windows: "
           "powershell -ExecutionPolicy ByPass -c \"irm https://astral.sh/uv/install.ps1 | iex\") "
           "e rode /explica-audio setup.")

# Card-capable hosts show an audio player in the chat (the player MCP app, or a file card);
# the terminal and the IDE panels can't, so there the audio plays on the speakers instead.
CARD_HINTS = ("desktop", "cowork", "remote", "web", "mobile", "local-agent")
PLAY_HINTS = ("cli", "vscode", "jetbrains", "cursor")

# Windows: child processes of a process without a console would each open a console window.
NO_WINDOW = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
LOCK_STALE_S = 120


class UserError(Exception):
    def __init__(self, message: str, dica: str = ""):
        super().__init__(message)
        self.dica = dica


# ---- paths, settings and state -----------------------------------------------------------

def home() -> Path:
    return Path(os.environ.get("EXPLICA_AUDIO_HOME") or Path.home() / ".explica-audio")


def audio_dir() -> Path:
    return home() / "audios"


def models_dir() -> Path:
    return home() / "modelos"


def kitten_dir() -> Path:
    return models_dir() / "kitten-tts-2-mini"


def kokoro_dir() -> Path:
    return models_dir() / "kokoro"


def venv_dir() -> Path:
    return home() / "venv"


def venv_python() -> Path:
    return venv_dir() / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def status_path() -> Path:
    return home() / "instalacao.json"


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def load_config() -> dict:
    stored = read_json(home() / "config.json", {})
    config = {key: stored.get(key, default) for key, default in DEFAULTS.items()}
    # Older versions wrote a voice as "motor:nome".
    config["vozes"] = {language: str(voice).split(":")[-1]
                       for language, voice in (config["vozes"] or {}).items() if language in ENGINES and voice}
    return config


def save_config(config: dict) -> None:
    write_json(home() / "config.json", config)


def load_state() -> dict:
    return read_json(home() / "estado.json", {})


def save_state(state: dict) -> None:
    write_json(home() / "estado.json", state)


def set_status(**fields) -> None:
    """What the install is doing now, for `info` and for whoever waits on it."""
    try:
        write_json(status_path(), {**fields, "pid": os.getpid(), "atualizado": round(time.time())})
    except OSError:
        pass


# ---- delivery mode and playback ----------------------------------------------------------

def player_command(path: Path) -> list[str] | None:
    """The native command that plays a WAV file on this machine, or None."""
    if sys.platform == "win32":
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if not shell:
            return None
        quoted = str(path).replace("'", "''")
        return [shell, "-NoProfile", "-NonInteractive", "-Command",
                f"(New-Object Media.SoundPlayer '{quoted}').PlaySync()"]
    if sys.platform == "darwin":
        return ["afplay", str(path)] if shutil.which("afplay") else None
    for command in (["paplay"], ["pw-play"], ["aplay", "-q"],
                    ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"]):
        if shutil.which(command[0]):
            return [*command, str(path)]
    return None


def is_remote() -> bool:
    return os.environ.get("CLAUDE_CODE_REMOTE", "").lower() == "true"


def delivery_mode() -> tuple[str, str]:
    """-> (mode, reason). mode: card (player in the chat), tocar (speakers) or ambos."""
    forced = os.environ.get("EXPLICA_AUDIO_MODO")
    if forced in ("card", "tocar", "ambos"):
        return forced, "EXPLICA_AUDIO_MODO"
    entrypoint = os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").lower()
    can_play = player_command(Path("teste.wav")) is not None
    if is_remote() or any(h in entrypoint for h in CARD_HINTS):
        return "card", entrypoint or "remoto"
    if any(entrypoint == h or entrypoint.endswith(h) or h in entrypoint for h in PLAY_HINTS):
        return ("tocar" if can_play else "card"), entrypoint
    return ("ambos" if can_play else "card"), entrypoint or "desconhecido"


def process_is_player(pid: int) -> bool:
    """Guard against PID reuse: only stop a process that is still one of our players."""
    names = ("powershell", "pwsh", "afplay", "paplay", "pw-play", "aplay", "ffplay")
    try:
        if sys.platform == "win32":
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                 capture_output=True, text=True, timeout=10, **NO_WINDOW).stdout.lower()
        elif Path(f"/proc/{pid}/cmdline").exists():
            out = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="ignore").lower()
        else:
            out = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                                 capture_output=True, text=True, timeout=10).stdout.lower()
    except (OSError, subprocess.SubprocessError):
        return False
    return any(name in out for name in names)


def stop_playback() -> bool:
    state = load_state()
    pid, started, length = state.get("pid"), state.get("inicio", 0), state.get("duracao_s", 0)
    stopped = False
    if pid and time.time() - started <= length + 10 and process_is_player(pid):
        try:
            if sys.platform == "win32":
                stopped = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                                         capture_output=True, timeout=10, **NO_WINDOW).returncode == 0
            else:
                os.killpg(pid, signal.SIGTERM)
                stopped = True
        except (OSError, subprocess.SubprocessError):
            stopped = False
    if pid:
        state["pid"] = None
        save_state(state)
    return stopped


def spawn_detached(command: list[str], log: Path | None = None):
    """Start a process that outlives this one and never opens a window."""
    out = open(log, "ab") if log else subprocess.DEVNULL
    options = {"stdin": subprocess.DEVNULL, "stdout": out, "stderr": out}
    try:
        if sys.platform == "win32":
            # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP, and leave the caller's job object
            # (CREATE_BREAKAWAY_FROM_JOB) when it allows it, so closing the caller doesn't kill it.
            base = 0x00000008 | 0x00000200
            try:
                return subprocess.Popen(command, creationflags=base | 0x01000000, **options)
            except OSError:
                return subprocess.Popen(command, creationflags=base, **options)
        return subprocess.Popen(command, start_new_session=True, **options)
    finally:
        if log:
            out.close()


def start_playback(path: Path, duration: float) -> bool:
    """Play in the background, detached from this process, so the chat stays free."""
    stop_playback()
    if os.environ.get("EXPLICA_AUDIO_SEM_TOCAR") == "1":
        return False
    command = player_command(path)
    if not command:
        return False
    try:
        process = spawn_detached(command)
    except OSError:
        return False
    state = load_state()
    state.update(pid=process.pid, inicio=time.time(), duracao_s=duration, tocando=str(path))
    save_state(state)
    return True


# ---- WAV helpers -------------------------------------------------------------------------

def wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as audio:
        return audio.getnframes() / float(audio.getframerate())


def tone(seconds: float, rate: int = 24000) -> bytes:
    """A quiet 440 Hz tone, as 16-bit PCM."""
    frames = array.array("h", (int(800 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(int(seconds * rate))))
    if sys.byteorder != "little":
        frames.byteswap()
    return frames.tobytes()


def write_tone(path: Path, seconds: float, rate: int = 24000) -> None:
    """The "falso" engine: a quiet tone instead of speech, for the tests and CI."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(tone(seconds, rate))


def write_fake_speech(path: Path, segments: list[dict], speed: float, rate: int = 24000) -> None:
    """One tone per paragraph, with the same pauses real speech would get."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        for segment in segments:
            out.writeframes(tone(max(0.4, len(segment["texto"].split()) / 2.5 / speed), rate))
            out.writeframes(b"\0\0" * int(float(segment.get("pausa") or 0) * rate))


def concat_wavs(paths: list[Path], target: Path, gap_s: float = 0.8) -> Path | None:
    """Join WAVs with the same format, with a short silence between them."""
    if not paths:
        return None
    with wave.open(str(paths[0]), "rb") as first:
        params = first.getparams()
    silence = b"\0" * int(gap_s * params.framerate) * params.sampwidth * params.nchannels
    with wave.open(str(target), "wb") as out:
        out.setparams(params)
        for index, path in enumerate(paths):
            with wave.open(str(path), "rb") as part:
                if (part.getframerate(), part.getsampwidth(), part.getnchannels()) != \
                        (params.framerate, params.sampwidth, params.nchannels):
                    return None
                if index:
                    out.writeframes(silence)
                out.writeframes(part.readframes(part.getnframes()))
    return target


def format_duration(seconds: float) -> str:
    total = int(round(seconds))
    return f"{total // 60}:{total % 60:02d}"


def write_sidecar(audio: Path, title: str, duration: float, language: str) -> None:
    """Title and length next to the audio, for the in-chat player."""
    write_json(audio.with_suffix(".json"), {
        "titulo": title, "legenda": f"{title} · {format_duration(duration)}", "duracao_s": round(duration, 2),
        "idioma": language, "criado": datetime.now().isoformat(timespec="seconds")})


# ---- text for the ear ----------------------------------------------------------------------

SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s:/@]+:[^\s@]+@\S+", re.I),
    # Long random-looking runs (letters and digits). No "/" so file paths are left alone.
    re.compile(r"\b(?=[A-Za-z0-9+=_-]{32,})(?=[A-Za-z0-9+=_-]*\d)(?=[A-Za-z0-9+=_-]*[A-Za-z])"
               r"[A-Za-z0-9+=_-]{32,}"),
]
# "password = hunter42" style assignments. The value must contain a digit, so prose such as
# "o token: ele é validado" is not touched.
SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(senha|password|passwd|secret|segredo|token|api[_-]?key|chave)(\s*[:=]\s*)"
    r"((?=[^\s,;]*\d)[^\s,;]{6,})")


def redact_secrets(text: str, language: str = "pt") -> tuple[str, int]:
    """Replace anything that looks like a credential. Returns (text, how many were found)."""
    word = SECRET_WORDS.get(language, SECRET_WORDS["en"])
    count = 0
    for pattern in SECRET_PATTERNS:
        text, n = pattern.subn(word, text)
        count += n
    text, n = SECRET_ASSIGNMENT.subn(lambda m: f"{m.group(1)}{m.group(2)}{word}", text)
    return text, count + n


def strip_markup(text: str) -> str:
    """Markdown and code have no place in speech: keep the words, drop the symbols."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\b([CF])#", r"\1 sharp", text)
    text = re.sub(r"(?<!\w)\.NET\b", "dot net", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+?(?=[.,;:!?)]*(?:\s|$))", "um link", text)
    text = re.sub(r"(?m)^\s*(#{1,6}\s+|[-*+]\s+|\d+[.)]\s+|>\s*)", "", text)
    text = re.sub(r"\*\*|__|~~", "", text)
    text = re.sub(r"[*_~#|]+", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" +([,.;:!?])", r"\1", text)
    text = re.sub(r"\s*\n\s*", "\n", text)
    return text.strip()


def load_lexicon() -> dict[str, str]:
    lexicon = {k.lower(): v for k, v in read_json(LEXICON_FILE, {}).items() if not k.startswith("_")}
    lexicon.update({k.lower(): v for k, v in read_json(home() / "lexico.json", {}).items()
                    if not k.startswith("_")})
    return lexicon


def apply_lexicon(text: str, lexicon: dict[str, str]) -> str:
    if not lexicon:
        return text
    terms = sorted(lexicon, key=len, reverse=True)
    pattern = re.compile(r"(?<![\w-])(" + "|".join(re.escape(t) for t in terms) + r")(?![\w-])", re.I)
    return pattern.sub(lambda m: lexicon[m.group(0).lower()], text)


def speech_text(text: str, language: str) -> tuple[str, int]:
    spoken, secrets = redact_secrets(strip_markup(text), language)
    if language == "pt":
        spoken = apply_lexicon(spoken, load_lexicon())
    return spoken, secrets


def speech_segments(text: str, speed: float = 1.0) -> list[dict]:
    """The spoken text in paragraphs, each with the silence that follows it. A paragraph is
    spoken in one go: cut into sentences, the same voice sounds robotic."""
    paragraphs = [p.strip() for p in text.split("\n") if p.strip()]
    pause = round(PAUSE_PARAGRAPH / max(0.5, float(speed or 1.0)), 3)
    return [{"texto": p, "pausa": pause if i < len(paragraphs) else 0.0} for i, p in enumerate(paragraphs, 1)]


def slugify(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")[:40] or "explicacao"


# ---- the script map (roteiro): only lines that exist -------------------------------------

def repo_root() -> Path:
    try:
        result = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True,
                                text=True, timeout=10, **NO_WINDOW)
        if result.returncode == 0 and result.stdout.strip():
            return Path(result.stdout.strip()).resolve()
    except (OSError, subprocess.SubprocessError):
        pass
    return Path.cwd().resolve()


def count_lines(path: Path) -> int:
    with open(path, "rb") as handle:
        data = handle.read()
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def validate_markers(items: list, root: Path) -> list[dict]:
    checked = []
    for item in (items or [])[:8]:
        if not isinstance(item, dict):
            continue
        raw = str(item.get("arquivo", "")).strip().replace("\\", "/")
        note = re.sub(r"\s+", " ", str(item.get("nota", "")).strip())[:90]
        found = re.search(r"\d+", str(item.get("linha", "")))
        line = int(found.group()) if found else None
        path = Path(raw) if os.path.isabs(raw) else root / raw
        marker = {"arquivo": raw, "linha": line, "nota": note, "valido": False}
        try:
            path = path.resolve()
            relative = path.relative_to(root)
        except (ValueError, OSError):
            marker["motivo"] = "fora do repositório"
            checked.append(marker)
            continue
        marker["arquivo"] = relative.as_posix()
        if not raw or not path.is_file():
            marker["motivo"] = "arquivo não existe"
        elif line is None or line < 1:
            marker["motivo"] = "linha inválida"
        else:
            total = count_lines(path)
            if line > total:
                marker["motivo"] = f"o arquivo só tem {total} linhas"
            else:
                marker["valido"] = True
        checked.append(marker)
    return checked


# ---- downloads ---------------------------------------------------------------------------

def hf_url(path: str) -> str:
    endpoint = (os.environ.get("HF_ENDPOINT") or "https://huggingface.co").rstrip("/")
    return f"{endpoint}/{KITTEN_REPO}/resolve/{KITTEN_REVISION}/{urllib.parse.quote(path)}"


def fetch(url: str, target: Path, attempts: int = 3) -> int:
    """Download once, atomically, resuming a partial file. Returns the bytes downloaded."""
    if target.is_file() and target.stat().st_size > 0:
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    downloaded = 0
    failure: Exception | None = None
    for attempt in range(1, attempts + 1):
        have = partial.stat().st_size if partial.exists() else 0
        headers = {"User-Agent": f"explica-audio/{VERSION}"}
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as response:
                resumed = bool(have) and response.status == 206
                length = int(response.headers.get("Content-Length") or 0)
                total = (have + length) if resumed else length
                done = have if resumed else 0
                last = 0.0
                with open(partial, "ab" if resumed else "wb") as out:
                    while chunk := response.read(1 << 20):
                        out.write(chunk)
                        done += len(chunk)
                        downloaded += len(chunk)
                        if time.time() - last > 2:
                            set_status(fase="baixando a voz", arquivo=target.name, feito_mb=round(done / 1e6, 1),
                                       total_mb=round(total / 1e6, 1) if total else None)
                            last = time.time()
            if total and done != total:
                raise OSError(f"download incompleto: {done} de {total} bytes")
            partial.replace(target)
            return downloaded
        except urllib.error.HTTPError as error:
            if error.code in (401, 403, 404):
                raise UserError(f"não consegui baixar {target.name} (HTTP {error.code})", download_hint(url)) from error
            if error.code == 416:          # the partial file is complete or broken: start over
                partial.unlink(missing_ok=True)
            failure = error
        except (OSError, http.client.HTTPException, ValueError) as error:
            failure = error                # the partial file stays, the next attempt resumes it
        if attempt < attempts:
            time.sleep(2 * attempt)
    raise UserError(f"não consegui baixar {target.name}: {failure}", download_hint(url))


def download_hint(url: str) -> str:
    host = urllib.parse.urlparse(url).netloc
    return (f"Verifique a internet ou se a rede bloqueia {host}. Dá para usar um espelho do Hugging Face com "
            "a variável HF_ENDPOINT. Depois rode /explica-audio setup de novo; o download continua de onde parou.")


def kitten_needed_files(config: dict, language: str) -> list[str]:
    """The files the Kitten model needs for one language."""
    entry = config["languages"][language]
    model = (entry.get("model_files") or {}).get("int8") or entry["model_file"]
    return [config.get("vocab", "vocab.json"), model, entry["voices"]]


def kitten_config() -> dict:
    path = kitten_dir() / "config.json"
    config = read_json(path, None)
    if not isinstance(config, dict) or "languages" not in config:
        if path.exists():
            path.unlink(missing_ok=True)
        raise UserError("a configuração do modelo de voz está faltando ou inválida",
                        "Rode /explica-audio setup de novo.")
    return config


def model_files_ready(engine: str, language: str) -> bool:
    if engine == "falso":
        return True
    if engine == "kokoro":
        return all((kokoro_dir() / name).is_file() for name in KOKORO_FILES.values())
    try:
        files = kitten_needed_files(kitten_config(), language)
    except (UserError, KeyError):
        return False
    return all((kitten_dir() / name).is_file() for name in files)


def download_models(engine: str, language: str) -> int:
    """Download what one engine needs for one language. Returns the bytes downloaded."""
    if engine == "kokoro":
        return sum(fetch(KOKORO_BASE + name, kokoro_dir() / name) for name in KOKORO_FILES.values())
    config_path = kitten_dir() / "config.json"
    if read_json(config_path, None) is None:
        config_path.unlink(missing_ok=True)       # a broken copy would block the download
    downloaded = fetch(hf_url("config.json"), config_path)
    for name in kitten_needed_files(kitten_config(), language):
        downloaded += fetch(hf_url(name), kitten_dir() / name)
    return downloaded


def engine_files(engine: str) -> dict:
    if engine == "kokoro":
        return {"modelo": str(kokoro_dir() / KOKORO_FILES["modelo"]), "vozes": str(kokoro_dir() / KOKORO_FILES["vozes"])}
    return {"pasta": str(kitten_dir())}


# ---- the voice engine environment -----------------------------------------------------------

def uv_binary() -> str | None:
    return os.environ.get("UV") or shutil.which("uv")


def engine_env_ready() -> bool:
    return venv_python().exists() and read_json(venv_dir() / ".explica-audio-ok", None) == ENGINE_SPEC


def run_quiet(command: list[str], what: str, timeout: int = 900) -> None:
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, **NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as error:
        raise UserError(f"falhou ao {what}: {error}", "Rode /explica-audio setup de novo.") from error
    if result.returncode != 0:
        tail = (result.stderr or result.stdout).strip().splitlines()[-6:]
        raise UserError(f"falhou ao {what}", " ".join(tail) or "Rode /explica-audio setup de novo.")


def site_packages() -> Path | None:
    found = sorted(venv_dir().glob("Lib/site-packages")) + sorted(venv_dir().glob("lib/python3*/site-packages"))
    return found[0] if found else None


def prune_engine_env() -> int:
    """Delete what the voice never loads: test suites, onnxruntime's offline tools and the
    espeak-ng dictionaries of languages the skill doesn't speak. Returns bytes freed."""
    if os.environ.get("EXPLICA_AUDIO_SEM_PODA") == "1":
        return 0
    packages = site_packages()
    if not packages:
        return 0
    doomed = [packages / "onnxruntime" / name for name in ("transformers", "quantization", "tools")]
    for package in ("numpy", "onnxruntime", "joblib"):
        if (packages / package).is_dir():
            doomed += [d for d in (packages / package).rglob("tests") if d.is_dir()]
    data = packages / "espeakng_loader" / "espeak-ng-data"
    if data.is_dir():
        doomed += [f for f in data.glob("*_dict") if f.name[:-5] not in ESPEAK_KEEP]
    freed = 0
    for path in doomed:
        try:
            if path.is_dir():
                freed += sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
                shutil.rmtree(path)
            elif path.is_file():
                freed += path.stat().st_size
                path.unlink()
        except OSError:
            pass
    return freed


def ensure_engine_env() -> dict:
    """Create the private venv with the engine libraries. Returns the time each step took."""
    if engine_env_ready():
        return {}
    uv = uv_binary()
    if not uv:
        raise UserError("o uv não foi encontrado", UV_HINT)
    set_status(fase="instalando as bibliotecas da voz")
    started = time.time()
    if venv_dir().exists():   # an older version or a broken venv: start clean (uv's cache keeps it fast)
        shutil.rmtree(venv_dir(), ignore_errors=True)
    venv = str(venv_dir())
    try:
        run_quiet([uv, "venv", venv, "--python", ENGINE_PYTHON, "--quiet"], "criar o ambiente de voz")
    except UserError:
        # No Python 3.10-3.13 found and none could be downloaded: try the one running this script.
        if not (3, 10) <= sys.version_info[:2] <= (3, 13):
            raise
        shutil.rmtree(venv_dir(), ignore_errors=True)
        run_quiet([uv, "venv", venv, "--python", sys.executable, "--quiet"], "criar o ambiente de voz")
    created = time.time()
    python = str(venv_python())
    run_quiet([uv, "pip", "install", "--python", python, "--quiet", *ENGINE_DEPS], "instalar o motor de voz")
    run_quiet([uv, "pip", "install", "--python", python, "--quiet", "--no-deps", *ENGINE_NODEPS],
              "instalar o motor de voz")
    prune_engine_env()
    write_json(venv_dir() / ".explica-audio-ok", ENGINE_SPEC)
    return {"ambiente_s": round(created - started, 1), "bibliotecas_s": round(time.time() - created, 1)}


class InstallLock:
    """One install at a time, across processes: the background one (plugin hook) and the
    one the skill starts. The holder touches the file while it works; a file nobody has
    touched for LOCK_STALE_S seconds belongs to a process that died."""

    def __init__(self):
        self.path = home() / "instalando.lock"
        self._stop = threading.Event()
        self._thread = None

    def busy(self) -> bool:
        try:
            return time.time() - self.path.stat().st_mtime < LOCK_STALE_S
        except OSError:
            return False

    def acquire(self) -> bool:
        home().mkdir(parents=True, exist_ok=True)
        if self.path.exists() and not self.busy():
            try:
                self.path.unlink()
            except OSError:
                pass
        try:
            handle = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        with os.fdopen(handle, "w") as out:
            out.write(str(os.getpid()))
        self._thread = threading.Thread(target=self._heartbeat, daemon=True)
        self._thread.start()
        return True

    def _heartbeat(self) -> None:
        while not self._stop.wait(15):
            try:
                os.utime(self.path)
            except OSError:
                return

    def release(self) -> None:
        self._stop.set()
        try:
            self.path.unlink()
        except OSError:
            pass


def install_busy() -> bool:
    return InstallLock().busy()


def ensure_ready(engine: str, language: str, wait_s: int = 900) -> dict:
    """Make sure the libraries and the model files are in place, installing what is missing.
    If another process is installing, wait for it. Returns timings and sizes."""
    if engine == "falso" or (engine_env_ready() and model_files_ready(engine, language)):
        return {}
    lock = InstallLock()
    waited_since = time.time()
    while not lock.acquire():
        if engine_env_ready() and model_files_ready(engine, language):
            return {"esperou_s": round(time.time() - waited_since, 1)}
        if time.time() - waited_since > wait_s:
            raise UserError("a instalação da voz em segundo plano está demorando demais",
                            "Espere mais um pouco e rode /explica-audio setup.")
        time.sleep(2)
    try:
        if engine_env_ready() and model_files_ready(engine, language):
            return {"esperou_s": round(time.time() - waited_since, 1)}   # another process just finished
        return install(engine, language)
    except UserError as error:
        set_status(fase="erro", erro=str(error), dica=error.dica)
        raise
    finally:
        lock.release()


def install(engine: str, language: str) -> dict:
    """Libraries and model at the same time: the model downloads while uv installs."""
    started = time.time()
    report: dict = {}
    failures: list[BaseException] = []

    def get_models() -> None:
        began = time.time()
        try:
            report["baixado_mb"] = round(max(download_models(engine, language), 0) / 1e6, 1)
        except BaseException as error:   # noqa: BLE001 - re-raised in the caller's thread
            failures.append(error)
        report["modelo_s"] = round(time.time() - began, 1)

    worker = threading.Thread(target=get_models, daemon=True)
    worker.start()
    try:
        report.update(ensure_engine_env())
    finally:
        worker.join()
    if failures:
        raise failures[0]
    report["total_s"] = round(time.time() - started, 1)
    set_status(fase="pronto", **report)
    return report


def disk_usage_mb() -> float:
    total = 0
    for folder in (venv_dir(), models_dir()):
        for root, _, files in os.walk(folder):
            for name in files:
                path = os.path.join(root, name)
                try:
                    if not os.path.islink(path):   # the venv's python links to an interpreter elsewhere
                        total += os.path.getsize(path)
                except OSError:
                    pass
    return round(total / 1e6, 1)


def call_engine(request: dict, timeout: int = 900) -> dict:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "TOKENIZERS_PARALLELISM": "false"}
    try:
        result = subprocess.run([str(venv_python()), str(ENGINE_SCRIPT)], input=json.dumps(request).encode(),
                                capture_output=True, timeout=timeout, env=env, **NO_WINDOW)
    except subprocess.TimeoutExpired as error:
        raise UserError("o motor de voz demorou demais", "Peça uma parte menor do código.") from error
    except OSError as error:
        raise UserError(f"o motor de voz não abriu: {error}", "Rode /explica-audio setup.") from error
    stdout = result.stdout.decode("utf-8", "replace").strip().splitlines()
    try:
        answer = json.loads(stdout[-1])
    except (IndexError, ValueError):
        tail = result.stderr.decode("utf-8", "replace").strip().splitlines()[-6:]
        raise UserError("o motor de voz falhou", " ".join(tail) or "Rode /explica-audio setup.") from None
    if not answer.get("ok"):
        raise UserError(answer.get("erro") or "o motor de voz falhou", answer.get("dica") or "")
    return answer


def resolve_voice(config: dict, language: str) -> tuple[str, str | None]:
    """-> (engine, voice). No voice means the engine's default one."""
    return os.environ.get("EXPLICA_AUDIO_MOTOR") or ENGINES[language], config["vozes"].get(language)


def synthesize(segments: list[dict], target: Path, language: str, config: dict) -> dict:
    engine, voice = resolve_voice(config, language)
    if engine == "falso":
        write_fake_speech(target, segments, float(config["velocidade"]))
        return {"motor": "falso", "voz": "tom de teste"}
    ensure_ready(engine, language)
    return call_engine({"acao": "sintetizar", "motor": engine, "segmentos": segments, "idioma": language,
                        "voz": voice, "velocidade": config["velocidade"], "saida": str(target),
                        **engine_files(engine)})


def cleanup_cache() -> int:
    limit = time.time() - AUDIO_DAYS * 86400
    removed = 0
    if not audio_dir().exists():
        return 0
    for path in sorted(audio_dir().rglob("*"), reverse=True):
        try:
            if path.is_file() and path.stat().st_mtime < limit:
                path.unlink()
                removed += 1
            elif path.is_dir() and not any(path.iterdir()):
                path.rmdir()
        except OSError:
            pass
    return removed


# ---- commands --------------------------------------------------------------------------

def language_of(value) -> str:
    """English when asked for, Portuguese for everything else."""
    return "en" if str(value or "").lower().startswith("en") else "pt"


def next_parts(items) -> list[dict]:
    """The parts of the code the user can click to hear next."""
    parts = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and str(item.get("rotulo") or "").strip() and str(item.get("alvo") or "").strip():
            parts.append({key: re.sub(r"\s+", " ", str(item.get(key) or "")).strip()[:size]
                          for key, size in (("rotulo", 40), ("resumo", 120), ("alvo", 300))})
    return parts[:3]


def parse_loose_json(raw: str) -> dict:
    raw = raw.lstrip("\ufeff").strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end < start:
        raise UserError("a narração não chegou como JSON", "Envie o JSON do narrador pela entrada padrão.")
    try:
        data = json.loads(raw[start:end + 1])
    except ValueError as error:
        raise UserError(f"JSON da narração inválido: {error}", "Confira aspas e vírgulas no JSON.") from error
    if not isinstance(data, dict):
        raise UserError("a narração precisa ser um objeto JSON")
    return data


def write_transcript(path: Path, title: str, duration: float, engine: dict, markers: list,
                     transcript: str) -> None:
    lines = [f"# {title}", "",
             f"Duração: {format_duration(duration)} · Motor: {engine.get('motor')} · Voz: {engine.get('voz')}"
             f" · {datetime.now():%d/%m/%Y %H:%M}", ""]
    if markers:
        lines += ["## Roteiro", ""]
        lines += [f"- `{m['arquivo']}:{m['linha']}` — {m['nota']}" + ("" if m["valido"] else f" (⚠ {m['motivo']})")
                  for m in markers]
        lines.append("")
    lines += ["## Transcrição", "", transcript, ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def deliver(audio: Path, title: str, duration: float, play: bool, language: str = "pt",
            force_speakers: bool = False) -> dict:
    write_sidecar(audio, title, duration, language)
    mode, reason = delivery_mode()
    if force_speakers:
        mode, reason = "tocar", "pedido"
    playing = False
    if mode in ("tocar", "ambos") and play:
        playing = start_playback(audio, duration)
        if not playing and mode == "tocar":
            mode, reason = "card", "sem player de áudio nesta máquina"
    if mode in ("card", "ambos"):
        ensure_mp3(audio)
    return {"audio": str(audio), "legenda": f"{title} · {format_duration(duration)}",
            "duracao": format_duration(duration), "duracao_s": round(duration, 1), "modo": mode,
            "motivo_modo": reason, "tocando": playing,
            "alto_falante": not is_remote() and player_command(audio) is not None}


def ensure_mp3(audio: Path) -> None:
    """The player in the chat reads the whole audio in one message, so give it a small file.
    Best effort: without it the player uses the WAV."""
    if audio.with_suffix(".mp3").is_file() or not engine_env_ready():
        return
    try:
        call_engine({"acao": "mp3", "audio": str(audio)}, timeout=120)
    except UserError:
        pass


def cmd_narrar(args) -> dict:
    config = load_config()
    data = parse_loose_json(sys.stdin.buffer.read().decode("utf-8", "replace"))
    title = re.sub(r"\s+", " ", str(data.get("titulo") or "Explicação")).strip()[:60]
    language = language_of(data.get("idioma"))
    narration = str(data.get("narracao") or "").strip()
    if len(narration.split()) < 5:
        raise UserError("a narração está vazia ou curta demais", "O narrador precisa devolver o campo 'narracao'.")
    cleanup_cache()
    spoken, secrets = speech_text(narration, language)
    transcript, _ = redact_secrets(strip_markup(narration), language)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    audio = audio_dir() / f"{stamp}-{slugify(title)}.wav"
    engine = synthesize(speech_segments(spoken, config["velocidade"]), audio, language, config)
    duration = wav_duration(audio)
    markers = validate_markers(data.get("roteiro") or [], repo_root())
    transcript_path = audio.with_suffix(".md")
    write_transcript(transcript_path, title, duration, engine, markers, transcript)
    result = deliver(audio, title, duration, play=not args.sem_tocar, language=language)
    state = load_state()
    state["ultimo"] = {"audio": str(audio), "titulo": title, "duracao_s": duration, "idioma": language,
                       "transcricao": str(transcript_path)}
    save_state(state)
    warnings = []
    if secrets:
        warnings.append(f"{secrets} valor(es) parecido(s) com segredo foram omitidos da fala.")
    invalid = sum(1 for m in markers if not m["valido"])
    if invalid:
        warnings.append(f"{invalid} marco(s) do roteiro não batem com o código e não devem ser mostrados.")
    return {"ok": True, **result, "titulo": title, "idioma": language, "motor": engine.get("motor"),
            "voz": engine.get("voz"), "transcricao": str(transcript_path), "roteiro": markers,
            "partes": next_parts(data.get("partes")), "avisos": warnings}


def cmd_repetir(args) -> dict:
    last = load_state().get("ultimo")
    if not last or not Path(last["audio"]).exists():
        raise UserError("ainda não há explicação para repetir", "Peça uma com /explica-audio <o que explicar>.")
    audio = Path(last["audio"])
    result = deliver(audio, last.get("titulo") or "Explicação", wav_duration(audio), play=True,
                     language=last.get("idioma") or "pt", force_speakers=args.tocar)
    return {"ok": True, **result, "transcricao": last.get("transcricao")}


def cmd_parar(args) -> dict:
    return {"ok": True, "parado": stop_playback()}


def cmd_setup(args) -> dict | None:
    config, language = load_config(), language_of(args.idioma)
    engine, _ = resolve_voice(config, language)
    started = time.time()
    try:
        report = ensure_ready(engine, language)
        segments = speech_segments(speech_text(HELLO_TEXT[language], language)[0], config["velocidade"])
        if args.fundo:
            # Background install (plugin hook): check that the voice really speaks, keep nothing.
            with tempfile.TemporaryDirectory() as scratch:
                synthesize(segments, Path(scratch) / "teste.wav", language, config)
            set_status(fase="pronto", **report, verificado_s=round(time.time() - started, 1))
            return None
        audio = audio_dir() / f"{datetime.now():%Y%m%d-%H%M%S}-teste-de-voz.wav"
        used = synthesize(segments, audio, language, config)
    except Exception as error:   # noqa: BLE001 - in the background, the error goes to `info`
        if args.fundo:
            set_status(fase="erro", erro=str(error), dica=getattr(error, "dica", "") or "Rode /explica-audio setup.")
            return None
        raise
    result = deliver(audio, "Teste de voz da Explica Áudio", wav_duration(audio), play=not args.sem_audio,
                     language=language)
    return {"ok": True, **result, "voz": used.get("voz"), "idioma": language, "player": player_status(),
            "instalacao": report or "já estava instalada", "espaco_mb": disk_usage_mb(), "pasta": str(home())}


# ---- the in-chat player: registered in Claude Code only when the user agrees -----------------

def inside_plugin() -> bool:
    """The plugin brings the player itself."""
    return (SCRIPTS_DIR.parents[2] / ".claude-plugin" / "plugin.json").is_file()


def claude_command() -> list[str] | None:
    found = os.environ.get("CLAUDE_CODE_EXECPATH") or shutil.which("claude")
    return [found] if found and Path(found).is_file() else None


def registered_player() -> dict | None:
    """The player's entry in the user's Claude Code settings. Only read here; `claude mcp` writes it."""
    folder = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home())
    entry = (read_json(folder / ".claude.json", {}).get("mcpServers") or {}).get(PLAYER_NAME)
    return entry if isinstance(entry, dict) else None


def player_works(entry: dict | None) -> bool:
    scripts = [Path(str(a)) for a in (entry or {}).get("args") or [] if str(a).endswith("player_mcp.py")]
    return bool(scripts) and scripts[-1].is_file()


def player_status() -> dict:
    line = ["mcp", "add", "--scope", "user", PLAYER_NAME, "--", uv_binary() or "uv", "run", "--quiet", "--script",
            str(PLAYER_SCRIPT)]
    if inside_plugin():
        return {"situacao": "plugin"}
    if player_works(registered_player()):
        return {"situacao": "registrado"}
    shown = subprocess.list2cmdline(["claude", *line]) if sys.platform == "win32" else shlex.join(["claude", *line])
    return {"situacao": "falta registrar", "nome": PLAYER_NAME, "comando": shown, "argumentos": line}


def cmd_player(args) -> dict:
    status = player_status()
    line = status.pop("argumentos", None)
    if not args.registrar or not line:
        return {"ok": True, **status, "abrir_nova_sessao": False}
    claude = claude_command()
    by_hand = f"Rode você mesmo no terminal: {status['comando']}"
    if not claude:
        raise UserError("não achei o comando do Claude Code", by_hand)
    steps = [line]
    if registered_player():                       # an old entry that points to a file that is gone
        steps.insert(0, ["mcp", "remove", "--scope", "user", PLAYER_NAME])
    for step in steps:
        try:
            result = subprocess.run([*claude, *step], capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=60, stdin=subprocess.DEVNULL, **NO_WINDOW)
        except (OSError, subprocess.SubprocessError) as error:
            raise UserError(f"não consegui registrar o player: {error}", by_hand) from error
        if result.returncode != 0:
            tail = (result.stderr or result.stdout).strip().splitlines()[-1:]
            raise UserError("não consegui registrar o player: " + " ".join(tail), by_hand)
    return {"ok": True, **{k: v for k, v in player_status().items() if k != "argumentos"}, "abrir_nova_sessao": True}


def cmd_preparar(args) -> None:
    """Plugin SessionStart hook: start the install in the background and return at once.
    Prints nothing (hook output would land in the model's context) and never fails."""
    try:
        if os.environ.get("EXPLICA_AUDIO_SEM_PREPARO") == "1":
            return None
        engine, _ = resolve_voice(load_config(), "pt")
        if engine == "falso" or not uv_binary():
            return None
        if install_busy() or (engine_env_ready() and model_files_ready(engine, "pt")):
            return None
        home().mkdir(parents=True, exist_ok=True)
        set_status(fase="começando a instalação em segundo plano")
        spawn_detached([sys.executable, str(Path(__file__).resolve()), "setup", "--sem-audio", "--fundo"],
                       log=home() / "instalacao.log")
    except Exception:   # noqa: BLE001 - a hook must never get in the way of the session
        pass
    return None


def cmd_vozes(args) -> dict:
    if args.nome:
        return choose_voice(args.nome)
    config, language = load_config(), language_of(args.idioma)
    engine, _ = resolve_voice(config, language)
    folder = audio_dir() / f"vozes-{language}-{datetime.now():%Y%m%d-%H%M%S}"
    folder.mkdir(parents=True, exist_ok=True)
    segments = speech_segments(speech_text(SAMPLE_TEXT[language], language)[0], config["velocidade"])
    if engine == "falso":
        samples = []
        for name in ("teste-a", "teste-b"):
            target = folder / f"{name}.wav"
            write_fake_speech(target, segments, float(config["velocidade"]))
            samples.append({"id": name, "nome": name, "descricao": "", "arquivo": str(target)})
    else:
        ensure_ready(engine, language)
        samples = call_engine({"acao": "vozes", "motor": engine, "segmentos": segments, "idioma": language,
                               "velocidade": config["velocidade"], "pasta_saida": str(folder), "limite": 8,
                               "rotulo": VOICE_LABEL[language], **engine_files(engine)})["amostras"]
    samples = [{"ordem": index, **sample} for index, sample in enumerate(samples, 1)]
    joined = concat_wavs([Path(s["arquivo"]) for s in samples], folder / "todas.wav", gap_s=1.0)
    if joined is None:
        raise UserError("não consegui gerar as amostras de voz", "Rode /explica-audio setup.")
    result = deliver(joined, "Vozes da Explica Áudio", wav_duration(joined), play=not args.sem_audio, language=language)
    return {"ok": True, **result, "idioma": language, "amostras": samples,
            "como_escolher": "/explica-audio vozes <nome>  (ou padrão, para voltar)"}


def choose_voice(name: str) -> dict:
    config, wanted = load_config(), name.strip()
    if wanted.lower() in ("padrao", "padrão"):
        config["vozes"] = {}
        save_config(config)
        return {"ok": True, "voz": "padrão", "idioma": "pt"}
    if re.fullmatch(r"[ab][fm]_[a-z]+", wanted.lower()):
        language, chosen = "en", wanted.lower()
    else:
        known = [v["name"] for v in (read_json(kitten_dir() / "config.json", {}).get("voices") or {}).get("pt", [])]
        chosen = next((v for v in known if v.lower() == wanted.lower()), None)
        if not chosen:
            raise UserError(f"não conheço a voz {wanted!r}",
                            f"Vozes: {', '.join(known)}." if known else "Rode /explica-audio setup primeiro.")
        language = "pt"
    config["vozes"][language] = chosen
    save_config(config)
    return {"ok": True, "voz": chosen, "idioma": language}


def cmd_velocidade(args) -> dict:
    config = load_config()
    if args.valor:
        hint = f"Use um número entre 0.5 e 2. O padrão é {DEFAULTS['velocidade']}."
        try:
            speed = float(args.valor.replace(",", ".").rstrip("xX"))
        except ValueError:
            raise UserError("velocidade inválida", hint) from None
        if not 0.5 <= speed <= 2.0:
            raise UserError("velocidade fora do intervalo", hint)
        config["velocidade"] = round(speed, 2)
        save_config(config)
    return {"ok": True, "velocidade": config["velocidade"], "padrao": DEFAULTS["velocidade"]}


def cmd_info(args) -> dict:
    config, language = load_config(), language_of(args.idioma)
    engine, voice = resolve_voice(config, language)
    mode, reason = delivery_mode()
    ready = engine == "falso" or (engine_env_ready() and model_files_ready(engine, language))
    installing = not ready and install_busy()
    status = read_json(status_path(), {})
    info = {"ok": True, "versao": VERSION, "pronto": ready, "instalando": installing,
            "voz": voice or "padrão", "idioma": language, "velocidade": config["velocidade"], "modo": mode, "motivo_modo": reason, "uv": bool(uv_binary()),
            "alto_falante": not is_remote() and player_command(Path("teste.wav")) is not None,
            "pasta": str(home())}
    if installing:
        info["progresso"] = {k: status.get(k) for k in ("fase", "arquivo", "feito_mb", "total_mb") if status.get(k)}
    elif not ready and status.get("fase") == "erro":
        info["ultimo_erro"] = {"erro": status.get("erro"), "dica": status.get("dica")}
    return info


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="explica_audio", description="Explica Áudio")
    sub = parser.add_subparsers(dest="comando", required=True)
    sub.add_parser("info").add_argument("--idioma")
    setup = sub.add_parser("setup")
    setup.add_argument("--sem-audio", action="store_true")
    setup.add_argument("--fundo", action="store_true", help=argparse.SUPPRESS)
    setup.add_argument("--idioma")
    sub.add_parser("player").add_argument("--registrar", action="store_true")
    sub.add_parser("preparar")
    narrar = sub.add_parser("narrar")
    narrar.add_argument("--sem-tocar", action="store_true")
    sub.add_parser("parar")
    repetir = sub.add_parser("repetir")
    repetir.add_argument("--tocar", action="store_true")
    vozes = sub.add_parser("vozes")
    vozes.add_argument("nome", nargs="?")
    vozes.add_argument("--idioma")
    vozes.add_argument("--sem-audio", action="store_true")
    sub.add_parser("velocidade").add_argument("valor", nargs="?")
    return parser


COMMANDS = {"info": cmd_info, "setup": cmd_setup, "preparar": cmd_preparar, "narrar": cmd_narrar,
            "parar": cmd_parar, "repetir": cmd_repetir, "vozes": cmd_vozes, "velocidade": cmd_velocidade,
            "player": cmd_player}


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        result, code = COMMANDS[args.comando](args), 0
    except UserError as error:
        result, code = {"ok": False, "erro": str(error), "dica": error.dica}, 1
    except Exception as error:  # noqa: BLE001 - the caller always gets JSON
        result, code = {"ok": False, "erro": f"{type(error).__name__}: {error}",
                        "dica": "Isso parece um bug. Abra uma issue com esta mensagem."}, 1
    if result is not None:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    return code


if __name__ == "__main__":
    sys.exit(main())
