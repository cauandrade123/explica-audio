#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Explica Áudio: turns an explanation of your code into natural speech.

This script uses only the Python standard library. The voice is a separate program, explica-voz (its
source is in motor/), that runs on the CPU. The first time, this script downloads the program and the
voice model to ~/.explica-audio; after that nothing leaves the machine.

Every command prints one JSON object on stdout, except `preparar` and
`setup --fundo`, which print nothing:

  info                         state: ready, installing, delivery mode, voices
  setup [--sem-audio]          download the voice, then say hello
  player [--registrar]         is the in-chat player registered in Claude Code? With
                               --registrar, register it (only after the user said yes)
  preparar                     start the download in the background and return at once
                               (the plugin's SessionStart hook runs it)
  narrar [--sem-tocar]         read the narration JSON on stdin, synthesize, play or hand over
  parar                        stop what is playing on the speakers
  repetir [--tocar]            hand over (or play) the last explanation again
  vozes [nome]                 a sample of each voice, all in one audio; with a name, choose it
  velocidade [numero]          show or change how fast it speaks

Environment: EXPLICA_AUDIO_HOME (data folder), EXPLICA_AUDIO_MODO (card|tocar|ambos),
EXPLICA_AUDIO_MOTOR=falso (a quiet tone instead of speech, for tests),
EXPLICA_AUDIO_SEM_TOCAR=1, EXPLICA_AUDIO_SEM_PREPARO=1 (no background download),
EXPLICA_AUDIO_PROGRAMA (your own build of explica-voz), HF_ENDPOINT (a Hugging Face mirror),
EXPLICA_AUDIO_ESPELHO (a mirror of the files that come from GitHub).
"""
from __future__ import annotations

import argparse
import array
import hashlib
import http.client
import json
import math
import os
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import wave
from datetime import datetime
from pathlib import Path

VERSION = "0.6.0"
SCRIPTS_DIR = Path(__file__).resolve().parent
LEXICON_FILE = SCRIPTS_DIR / "lexico_pt_br.json"

# What is downloaded, at fixed versions: (file name, size, SHA-256).
# The model is ZONOS3-Mini, from Hugging Face. The part of it that makes the sound comes from this project's
# releases, in a smaller format, together with the program that runs everything.
HUB_REPO = "Zyphra/ZONOS3-Mini"
HUB_REVISION = "8843977b1f3340c2bd8d7082692809ad5189e33c"
PROGRAM_VERSION = "1.1.0"
REPOSITORY = "https://github.com/cauandrade123/explica-audio"
RELEASE_URL = f"{REPOSITORY}/releases/download/voz-{PROGRAM_VERSION}"
PROGRAMS = {
    ("win32", "x64"): ("explica-voz-windows-x64.exe", 4439040,
                       "a91a6428f1c5c2e8e1a791b97746f964a878e72acd57731ea319150403123008"),
    ("linux", "x64"): ("explica-voz-linux-x64", 5706768,
                       "6c2ecd6716af629e2a3d732b44d3e9b919e0a42f78f218edf1c12e54ea2a997d"),
    ("darwin", "arm64"): ("explica-voz-macos-arm64", 2597496,
                          "10f2e274c69baefb6dd8db79f4c08245e2a7f35a5d56d0717794cabe43782835"),
}
MODEL_FILES = {     # name: (where it comes from, size, SHA-256)
    "steer.gguf": ("hub", 204960, "6e8e3f86e89a09801ce083b9286f43263ec696acfaff72e25aca537aa9efa90c"),
    "zac-q6k.gguf": ("release", 165316448, "c11c1b45550301d3e1bbdb15eb1ca5b4ee642ca050349346d2aa88c72635c409"),
    "backbone-ptq.gguf": ("hub", 663150624, "66fceb6d73a8c30bde80249e4112bb308380ab7f3384fa11c8e4048115e4ceec"),
}

# Each voice speaks one language: {name: {idioma, genero, tom, controles, timbre}}. The "tom" is its usual pitch,
# in Hz: the program speaks again when the voice turns into another one halfway through.
VOICES = json.loads((SCRIPTS_DIR / "vozes.json").read_text(encoding="utf-8"))
DEFAULT_VOICES = {"pt": "thiago", "en": "wyatt"}      # Thiago won our listening tests in Portuguese
DEFAULT_SPEED, SLOWEST, FASTEST = 1.0, 0.7, 2.0
SEED = 1                                         # the same text always sounds the same
AUDIO_DAYS = 7                                   # older recordings are deleted
PIECE_CHARS = 1500                               # about a minute and a half: more than this is spoken in pieces
PAUSE_PIECES, PAUSE_SAMPLES = 0.45, 0.8          # seconds of silence between them
PLAYER_NAME = "explica-audio-player"
PLAYER_SCRIPT = SCRIPTS_DIR / "player_mcp.py"

SAMPLE_TEXT = {
    "pt": "Oi! Eu sou {} {}. Esta rota recebe o login, confere o token e salva a sessão no banco.",
    "en": "Hi! I'm {1}. This route takes the login, checks the token and saves the session.",
}
HELLO_TEXT = {
    "pt": "Oi! A Explica Áudio está pronta. Quando quiser, é só pedir uma explicação do seu código.",
    "en": "Hi! Explica Audio is ready. Whenever you want, just ask me to explain your code.",
}
SECRET_WORDS = {"pt": "um valor secreto", "en": "a secret value"}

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


def model_dir() -> Path:
    return home() / "modelos" / "zonos3"


def program_path() -> Path:
    own = os.environ.get("EXPLICA_AUDIO_PROGRAMA")
    return Path(own) if own else home() / "programa" / f"explica-voz-{PROGRAM_VERSION}{'.exe' if sys.platform == 'win32' else ''}"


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
    """Speed, and one voice per language. Whatever makes no sense goes back to the default."""
    stored = read_json(home() / "config.json", {})
    speed, chosen = stored.get("velocidade"), stored.get("vozes")
    if not isinstance(speed, (int, float)) or not SLOWEST <= speed <= FASTEST:
        speed = DEFAULT_SPEED
    voices = dict(DEFAULT_VOICES)
    for language, name in (chosen if isinstance(chosen, dict) else {}).items():
        if language in voices and VOICES.get(name, {}).get("idioma") == language:
            voices[language] = name
    return {"velocidade": speed, "vozes": voices}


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


def write_fake_speech(path: Path, texts: list[str], speed: float, silence: float, rate: int = 24000) -> None:
    """One tone per text, about as long as real speech."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        for index, text in enumerate(texts):
            if index:
                out.writeframes(b"\0\0" * int(silence * rate))
            out.writeframes(tone(max(0.4, len(text.split()) / 2.5 / speed), rate))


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
    text = re.sub(r"\s*\n\s*", "\n\n", text)
    return text.strip()


def split_names(text: str) -> str:
    """getUserById -> get User By Id, the way someone would say it."""
    return re.sub(r"\b[a-z][a-z0-9]*[A-Z]\w*", lambda m: re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", m.group()), text)


def load_lexicon() -> dict[str, str]:
    """The few terms the voice gets wrong, plus the user's own list, which wins."""
    lexicon = {}
    for source in (LEXICON_FILE, home() / "lexico.json"):
        entries = read_json(source, {})
        for term, spoken in entries.items() if isinstance(entries, dict) else ():
            if isinstance(spoken, str) and not term.startswith("_"):
                lexicon[split_names(term).lower()] = spoken
    return lexicon


def apply_lexicon(text: str, lexicon: dict[str, str]) -> str:
    if not lexicon:
        return text
    terms = sorted(lexicon, key=len, reverse=True)
    pattern = re.compile(r"(?<![\w-])(" + "|".join(re.escape(t) for t in terms) + r")(?![\w-])", re.I)
    return pattern.sub(lambda m: lexicon[m.group(0).lower()], text)


def say_hours(match: re.Match) -> str:
    hours, minutes = match.group(1), match.group(2) or match.group(3)
    word = "hora" if hours in ("1", "01") else "horas"
    if minutes in (None, "00"):
        return f"{hours} {word}"
    return f"{hours} {word} e {minutes}" if "h" in match.group() else f"{hours} e {minutes}"


def speech_text(text: str, language: str) -> tuple[str, int]:
    """What the voice reads: no markup, no secrets, and the few things it stumbles on written out.
    Returns (text, how many secrets were left out)."""
    spoken, secrets = redact_secrets(strip_markup(text), language)
    spoken = split_names(spoken)
    spoken = re.sub(r"(?<![\w.,)\]-])-(?=\d)", "minus " if language == "en" else "menos ", spoken)
    if language == "pt":
        spoken = apply_lexicon(spoken, load_lexicon())
        spoken = re.sub(r"\b(\w+)\.js\b", r"\1 jota esse", spoken)
        spoken = re.sub(r"(?<![\w:])(\d{1,2})(?:h(\d{2})?|:([0-5]\d))(?![\w:])", say_hours, spoken)
    return spoken, secrets


def speech_pieces(text: str) -> list[str]:
    """The whole text in one piece, so the intonation runs across paragraphs. Only a very long one is
    divided, between sentences, into pieces of a similar size."""
    sentences = re.findall(r"\S.*?(?:[.!?…](?=\s)|$)\s*", text.strip(), re.S)
    total = max(1, len(text.strip()))
    for count in range(-(-total // PIECE_CHARS), len(sentences) + 1):
        pieces, position = [""] * count, 0
        for sentence in sentences:
            middle = position + len(sentence) / 2
            pieces[min(count - 1, int(middle * count / total))] += sentence
            position += len(sentence)
        pieces = [piece.strip() for piece in pieces if piece.strip()]
        if max(map(len, pieces)) <= PIECE_CHARS:
            return pieces
    return [sentence.strip() for sentence in sentences]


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

def processor() -> str:
    name = platform.machine().lower()
    return {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64"}.get(name, name)


def needed_files() -> list[tuple[str, Path, int, str]]:
    """Everything the voice needs: (address, where it goes, size, SHA-256), small files first."""
    hub = f"{(os.environ.get('HF_ENDPOINT') or 'https://huggingface.co').rstrip('/')}/{HUB_REPO}/resolve/{HUB_REVISION}/gguf"
    release = (os.environ.get("EXPLICA_AUDIO_ESPELHO") or RELEASE_URL).rstrip("/")
    files = []
    if not os.environ.get("EXPLICA_AUDIO_PROGRAMA"):
        build = PROGRAMS.get((sys.platform, processor()))
        if not build:
            raise UserError(f"ainda não há um programa de voz pronto para este computador ({sys.platform}, {processor()})",
                            f"Dá para compilar o seu com {REPOSITORY}/tree/main/motor e apontar a variável "
                            "EXPLICA_AUDIO_PROGRAMA para ele.")
        name, size, digest = build
        files.append((f"{release}/{name}", program_path(), size, digest))
    for name, (source, size, digest) in MODEL_FILES.items():
        files.append((f"{hub if source == 'hub' else release}/{name}", model_dir() / name, size, digest))
    return files


def has_size(path: Path, size: int) -> bool:
    try:
        return path.stat().st_size == size
    except OSError:
        return False


def digest_of(path: Path) -> str:
    total = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1 << 22):
            total.update(chunk)
    return total.hexdigest()


def fetch(url: str, target: Path, size: int, digest: str, progress=lambda done: None, attempts: int = 3) -> int:
    """Download a known file once, atomically, resuming a partial one. Returns the bytes downloaded."""
    if has_size(target, size):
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
                done = have if resumed else 0
                last = 0.0
                with open(partial, "ab" if resumed else "wb") as out:
                    while chunk := response.read(1 << 20):
                        out.write(chunk)
                        done += len(chunk)
                        downloaded += len(chunk)
                        if time.time() - last > 2:
                            progress(done)
                            last = time.time()
            if done < size:                # cut short: the next attempt goes on from here
                raise OSError(f"vieram {done} bytes de {size}")
            if done > size or digest_of(partial) != digest:
                partial.unlink()           # not the file we expected: the next attempt starts over
                raise OSError("o conteúdo não é o esperado")
            if sys.platform != "win32":
                partial.chmod(0o755 if target == program_path() else 0o644)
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
    return (f"Verifique a internet ou se a rede bloqueia {host}. Dá para usar um espelho com as variáveis HF_ENDPOINT "
            "(Hugging Face) e EXPLICA_AUDIO_ESPELHO (GitHub). Depois rode /explica-audio setup de novo; o download "
            "continua de onde parou.")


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


def fake_voice() -> bool:
    """The tests use a quiet tone instead of speech."""
    return os.environ.get("EXPLICA_AUDIO_MOTOR") == "falso"


def voice_ready() -> bool:
    if fake_voice():
        return True
    try:
        return all(has_size(path, size) for _, path, size, _ in needed_files()) and program_path().is_file()
    except UserError:
        return False


def ensure_ready(wait_s: int = 900) -> dict:
    """Make sure the voice is in place, downloading what is missing. If another process is
    already doing it, wait for it. Returns timings and sizes."""
    if voice_ready():
        return {}
    lock = InstallLock()
    waited_since = time.time()
    while not lock.acquire():
        if voice_ready():
            return {"esperou_s": round(time.time() - waited_since, 1)}
        if time.time() - waited_since > wait_s:
            raise UserError("a instalação da voz em segundo plano está demorando demais",
                            "Espere mais um pouco e rode /explica-audio setup.")
        time.sleep(2)
    try:
        if voice_ready():
            return {"esperou_s": round(time.time() - waited_since, 1)}   # another process just finished
        return install()
    except UserError as error:
        set_status(fase="erro", erro=str(error), dica=error.dica)
        raise
    finally:
        lock.release()


def install() -> dict:
    started, files = time.time(), needed_files()
    total, before, downloaded = sum(size for _, _, size, _ in files), 0, 0
    for url, target, size, digest in files:
        def progress(done: int, before: int = before) -> None:
            set_status(fase="baixando a voz", feito_mb=round((before + done) / 1e6), total_mb=round(total / 1e6))
        progress(0)
        downloaded += fetch(url, target, size, digest, progress)
        before += size
    if not program_path().is_file():
        raise UserError(f"não achei o programa de voz em {program_path()}", "Confira a variável EXPLICA_AUDIO_PROGRAMA.")
    report = {"baixado_mb": round(downloaded / 1e6, 1), "total_s": round(time.time() - started, 1)}
    set_status(fase="pronto", **report)
    return report


def disk_usage_mb() -> float:
    total = 0
    for folder in (home() / "programa", home() / "modelos"):
        for path in folder.rglob("*"):
            try:
                total += path.stat().st_size if path.is_file() else 0
            except OSError:
                pass
    return round(total / 1e6, 1)


def program_command() -> list[str]:
    return [str(program_path())]


def call_program(request: dict, timeout: int = 900) -> dict:
    """Run explica-voz once. It works from the data folder, so the paths in the request stay short and plain."""
    try:
        result = subprocess.run(program_command(), input=json.dumps(request).encode(), capture_output=True, timeout=timeout,
                                cwd=home(), **NO_WINDOW)
    except subprocess.TimeoutExpired as error:
        raise UserError("a voz demorou demais", "Peça uma parte menor do código.") from error
    except OSError as error:
        raise UserError(f"o programa de voz não abriu: {error}",
                        f"Veja se o antivírus bloqueou {program_path()} e rode /explica-audio setup.") from error
    try:
        answer = json.loads(result.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
    except (IndexError, ValueError):
        tail = result.stderr.decode("utf-8", "replace").strip().splitlines()[-4:]
        raise UserError(f"o programa de voz parou no meio (código {result.returncode})",
                        " ".join(tail) or "Rode /explica-audio setup.") from None
    if not answer.get("ok"):
        raise UserError(answer.get("erro") or "a voz falhou", "Rode /explica-audio setup.")
    return answer


def speak(lines: list[tuple[str, str]], target: Path, speed: float, silence: float = PAUSE_PIECES) -> bool:
    """Speak each (voice, text) into one .wav, with an .mp3 next to it. False when the voice stumbled somewhere."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if fake_voice():
        write_fake_speech(target, [text for _, text in lines], speed, silence)
        return True
    ensure_ready()
    voices = [(VOICES[name], text) for name, text in lines]
    answer = call_program({
        "modelo": model_dir().relative_to(home()).as_posix(), "saida": target.with_suffix("").relative_to(home()).as_posix(),
        "velocidade": speed, "silencio": silence,
        "falas": [{"texto": text, "idioma": voice["idioma"], "voz": voice["timbre"], "tom": voice["tom"],
                   "controles": voice["controles"], "semente": SEED} for voice, text in voices]})
    return bool(answer.get("completa", True))


def say(text: str, target: Path, language: str, config: dict) -> tuple[str, bool]:
    """Speak a text in the voice of its language. Returns (name of the voice, whether it read everything)."""
    voice = config["vozes"][language]
    return voice.capitalize(), speak([(voice, piece) for piece in speech_pieces(text)], target, config["velocidade"])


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


def write_transcript(path: Path, title: str, duration: float, voice: str, markers: list, transcript: str) -> None:
    lines = [f"# {title}", "",
             f"Duração: {format_duration(duration)} · Voz: {voice} (gerada por IA) · {datetime.now():%d/%m/%Y %H:%M}", ""]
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
    return {"audio": str(audio), "legenda": f"{title} · {format_duration(duration)}",
            "duracao": format_duration(duration), "duracao_s": round(duration, 1), "modo": mode,
            "motivo_modo": reason, "tocando": playing,
            "alto_falante": not is_remote() and player_command(audio) is not None}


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
    voice, complete = say(spoken, audio, language, config)
    duration = wav_duration(audio)
    markers = validate_markers(data.get("roteiro") or [], repo_root())
    transcript_path = audio.with_suffix(".md")
    write_transcript(transcript_path, title, duration, voice, markers, transcript)
    result = deliver(audio, title, duration, play=not args.sem_tocar, language=language)
    state = load_state()
    state["ultimo"] = {"audio": str(audio), "titulo": title, "duracao_s": duration, "idioma": language,
                       "transcricao": str(transcript_path)}
    save_state(state)
    warnings = []
    if not complete:
        warnings.append("A voz tropeçou em algum trecho. O texto certo está na transcrição.")
    if secrets:
        warnings.append(f"{secrets} valor(es) parecido(s) com segredo foram omitidos da fala.")
    invalid = sum(1 for m in markers if not m["valido"])
    if invalid:
        warnings.append(f"{invalid} marco(s) do roteiro não batem com o código e não devem ser mostrados.")
    return {"ok": True, **result, "titulo": title, "idioma": language, "voz": voice,
            "transcricao": str(transcript_path), "roteiro": markers, "partes": next_parts(data.get("partes")),
            "avisos": warnings}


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
    started = time.time()
    audio = audio_dir() / f"{datetime.now():%Y%m%d-%H%M%S}-teste-de-voz.wav"
    try:
        report = ensure_ready()
        voice, _ = say(HELLO_TEXT[language], audio, language, config)
        if args.fundo:       # in the background: check that the voice really speaks, and keep nothing
            for path in (audio, audio.with_suffix(".mp3")):
                path.unlink(missing_ok=True)
            set_status(fase="pronto", **report, verificado_s=round(time.time() - started, 1))
            return None
    except Exception as error:   # noqa: BLE001 - in the background, the error goes to `info`
        if args.fundo:
            set_status(fase="erro", erro=str(error), dica=getattr(error, "dica", "") or "Rode /explica-audio setup.")
            return None
        raise
    result = deliver(audio, "Teste de voz da Explica Áudio", wav_duration(audio), play=not args.sem_audio,
                     language=language)
    return {"ok": True, **result, "voz": voice, "idioma": language, "player": player_status(),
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


def uv_binary() -> str | None:
    return os.environ.get("UV") or shutil.which("uv")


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
        if install_busy() or voice_ready():
            return None
        needed_files()                 # nothing to do in the background when there is no program for this computer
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
    names = [name for name, voice in VOICES.items() if voice["idioma"] == language]
    lines = [(name, SAMPLE_TEXT[language].format("a" if VOICES[name]["genero"] == "feminina" else "o", name.capitalize()))
             for name in names]
    audio = audio_dir() / f"{datetime.now():%Y%m%d-%H%M%S}-vozes-{language}.wav"
    speak(lines, audio, config["velocidade"], PAUSE_SAMPLES)
    result = deliver(audio, "Vozes da Explica Áudio", wav_duration(audio), play=not args.sem_audio, language=language)
    return {"ok": True, **result, "idioma": language, "voz_atual": config["vozes"][language].capitalize(),
            "amostras": [{"ordem": n, "nome": name.capitalize(), "descricao": VOICES[name]["genero"]}
                         for n, name in enumerate(names, 1)],
            "como_escolher": "/explica-audio vozes <nome>  (ou padrão, para voltar)"}


def choose_voice(name: str) -> dict:
    """Each voice speaks one language, so choosing one doesn't change the other language."""
    wanted = unicodedata.normalize("NFKD", name.strip().lower()).encode("ascii", "ignore").decode()
    config = load_config()
    if wanted == "padrao":
        save_config({**config, "vozes": DEFAULT_VOICES})
        return {"ok": True, "vozes": {language: voice.capitalize() for language, voice in DEFAULT_VOICES.items()}}
    if wanted not in VOICES:
        known = ", ".join(f"{voice.capitalize()} ({data['idioma']})" for voice, data in VOICES.items())
        raise UserError(f"não conheço a voz {name.strip()!r}", f"Vozes: {known}.")
    language = VOICES[wanted]["idioma"]
    save_config({**config, "vozes": {**config["vozes"], language: wanted}})
    return {"ok": True, "voz": wanted.capitalize(), "idioma": language}


def cmd_velocidade(args) -> dict:
    config = load_config()
    if args.valor:
        hint = f"Use um número entre {SLOWEST} e {FASTEST}. O padrão é {DEFAULT_SPEED}."
        try:
            speed = float(args.valor.replace(",", ".").rstrip("xX"))
        except ValueError:
            raise UserError("velocidade inválida", hint) from None
        if not SLOWEST <= speed <= FASTEST:
            raise UserError("velocidade fora do intervalo", hint)
        config["velocidade"] = round(speed, 2)
        save_config(config)
    return {"ok": True, "velocidade": config["velocidade"], "padrao": DEFAULT_SPEED}


def cmd_info(args) -> dict:
    config = load_config()
    mode, reason = delivery_mode()
    ready = voice_ready()
    installing = not ready and install_busy()
    status = read_json(status_path(), {})
    info = {"ok": True, "versao": VERSION, "pronto": ready, "instalando": installing,
            "vozes": {language: name.capitalize() for language, name in config["vozes"].items()},
            "velocidade": config["velocidade"], "modo": mode, "motivo_modo": reason,
            "alto_falante": not is_remote() and player_command(Path("teste.wav")) is not None,
            "pasta": str(home())}
    if installing:
        info["progresso"] = {k: status.get(k) for k in ("fase", "feito_mb", "total_mb") if status.get(k)}
    elif not ready and status.get("fase") == "erro":
        info["ultimo_erro"] = {"erro": status.get("erro"), "dica": status.get("dica")}
    return info


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="explica_audio", description="Explica Áudio")
    sub = parser.add_subparsers(dest="comando", required=True)
    sub.add_parser("info")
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
