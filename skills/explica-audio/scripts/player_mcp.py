#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Explica Áudio player: a small MCP server (stdio) that shows an explanation's audio as a
player inside the chat, as an MCP App. Standard library only.

  tool      tocar_explicacao(audio)     the host shows ui://explica-audio/player.html next to the call
  resource  ui://explica-audio/player.html   the page, with the audio of the last call in its _meta
  resource  ui://explica-audio/audio-atual   the audio of the last tocar_explicacao call, in base64
  tool      ler_trecho_audio            the same audio in parts, for the page only

Why three ways to the same bytes: the Code tab of the Claude desktop app passes on a page's
resources/read only for URIs that a tool declares in _meta.ui.resourceUri, and drops its
tools/call for servers added with `claude mcp add` (anthropics/claude-code#106708). Other
hosts do the opposite. The page tries them in order and keeps the first that answers.

Only audio files inside ~/.explica-audio/audios (or $EXPLICA_AUDIO_HOME/audios) can be read.
The .mp3 next to a .wav is used when there is one: it is about eight times smaller.
The plugin's .mcp.json starts it with: uv run --script player_mcp.py
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time
import wave
from pathlib import Path

VERSION = "0.5.1"
PLAYER_URI = "ui://explica-audio/player.html"
PLAYER_HTML = Path(__file__).resolve().parent / "player.html"
APP_MIME = "text/html;profile=mcp-app"
AUDIO_URI = "ui://explica-audio/audio-atual"
UI_EXTENSION = "io.modelcontextprotocol/ui"
# Parts for ler_trecho_audio: under the ~150,000 characters that Claude keeps inline in a tool
# result, and a multiple of 3, so the base64 texts of all parts join into one.
CHUNK_BYTES = 3 * 32 * 1024
MIME = {".mp3": "audio/mpeg", ".wav": "audio/wav"}
KNOWN_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

TOOL = {
    "name": "tocar_explicacao",
    "title": "Tocar explicação em áudio",
    "description": ("Shows an Explica Áudio recording as an audio player in the chat. Use it only when the "
                    "/explica-audio skill says so, with the `audio` path its script returned."),
    "inputSchema": {
        "type": "object",
        "properties": {"audio": {"type": "string",
                                 "description": "Path of the .wav that explica_audio.py returned."},
                       "tocar_sozinho": {"type": "boolean", "default": True,
                                         "description": "Start playing at once. False when the speakers are already playing it."}},
        "required": ["audio"],
        "additionalProperties": False,
    },
    "annotations": {"title": "Tocar explicação", "readOnlyHint": True, "openWorldHint": False},
    "_meta": {"ui": {"resourceUri": PLAYER_URI}, "ui/resourceUri": PLAYER_URI},
}
# Called only by the player page (visibility "app"). It also declares AUDIO_URI, which is what
# lets the page read that resource in the Code tab. Listed only to hosts that show MCP Apps.
CHUNK_TOOL = {
    "name": "ler_trecho_audio",
    "title": "Ler trecho de áudio (uso interno do player)",
    "description": "Internal to the Explica Áudio player page. Never call it yourself.",
    "inputSchema": {"type": "object",
                    "properties": {"audio": {"type": "string"}, "parte": {"type": "integer", "minimum": 0}},
                    "required": ["audio", "parte"], "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "openWorldHint": False},
    "_meta": {"ui": {"resourceUri": AUDIO_URI, "visibility": ["app"]}},
}


class ToolError(Exception):
    pass


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def data_home() -> Path:
    return Path(os.environ.get("EXPLICA_AUDIO_HOME") or Path.home() / ".explica-audio")


def audio_dir() -> Path:
    return data_home() / "audios"


def log(message: str) -> None:
    """A short log for debugging the player; it never holds file contents."""
    try:
        path = data_home() / "player-mcp.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 200_000:
            path.unlink()
        with open(path, "a", encoding="utf-8") as out:
            out.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError:
        pass


def resolve_audio(raw: str) -> Path:
    """A path or a bare file name, accepted only for a .wav inside the audio folder."""
    base = audio_dir().resolve()
    candidate = Path(str(raw or "").strip()).expanduser()
    if not candidate.is_absolute():
        candidate = base / candidate
    try:
        candidate = candidate.resolve()
    except OSError as error:
        raise ToolError(f"caminho inválido: {error}") from error
    if candidate.suffix.lower() not in MIME or not candidate.is_relative_to(base):
        raise ToolError("só dá para tocar os áudios da pasta ~/.explica-audio/audios")
    if not candidate.is_file():
        raise ToolError("o áudio não existe mais (o cache apaga áudios antigos); peça a explicação de novo")
    return candidate


def audio_id(path: Path) -> str:
    """A short id, relative to the audio folder and with "/", the same for the .wav and the .mp3."""
    return path.with_suffix("").relative_to(audio_dir().resolve()).as_posix()


def playable(path: Path) -> Path:
    small = path.with_suffix(".mp3")
    return small if small.is_file() and small.stat().st_size > 0 else path


def read_whole(path: Path) -> dict:
    target = playable(path)
    return {"id": audio_id(path), "mime": MIME[target.suffix.lower()],
            "dados": base64.b64encode(target.read_bytes()).decode("ascii")}


def read_part(path: Path, index: int) -> dict:
    target = playable(path)
    size = target.stat().st_size
    parts = max(1, -(-size // CHUNK_BYTES))
    if not 0 <= index < parts:
        raise ToolError(f"o áudio só tem {parts} partes")
    with open(target, "rb") as handle:
        handle.seek(index * CHUNK_BYTES)
        chunk = handle.read(CHUNK_BYTES)
    return {"id": audio_id(path), "mime": MIME[target.suffix.lower()], "parte": index, "partes": parts,
            "dados": base64.b64encode(chunk).decode("ascii")}


def describe(path: Path) -> dict:
    try:
        sidecar = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sidecar = {}
    duration = float(sidecar.get("duracao_s") or 0)
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as audio:
                duration = audio.getnframes() / float(audio.getframerate())
        except (OSError, wave.Error, EOFError) as error:
            raise ToolError(f"não é um WAV válido: {error}") from error
    total = int(round(duration))
    title = sidecar.get("titulo") or path.stem
    return {"audio": str(path), "id": audio_id(path), "titulo": title,
            "legenda": sidecar.get("legenda") or f"{title} · {total // 60}:{total % 60:02d}",
            "duracao_s": round(duration, 2), "bytes": playable(path).stat().st_size}


class Server:
    def __init__(self):
        self.client_has_ui = False
        self.current: Path | None = None      # the audio of the last tocar_explicacao call

    # ---- lifecycle --------------------------------------------------------------------------
    def initialize(self, params: dict) -> dict:
        capabilities = params.get("capabilities") or {}
        extensions = capabilities.get("extensions") or {}
        experimental = capabilities.get("experimental") or {}
        self.client_has_ui = UI_EXTENSION in extensions or UI_EXTENSION in experimental
        client = params.get("clientInfo") or {}
        log(f"initialize client={client.get('name')} {client.get('version')} ui={self.client_has_ui} "
            f"protocol={params.get('protocolVersion')}")
        requested = params.get("protocolVersion")
        return {
            "protocolVersion": requested if requested in KNOWN_VERSIONS else KNOWN_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}, "resources": {"listChanged": False},
                             "extensions": {UI_EXTENSION: {}}},
            "serverInfo": {"name": "explica-audio-player", "title": "Explica Áudio", "version": VERSION},
            "instructions": "Audio player for the /explica-audio skill. Call tocar_explicacao only when the skill says so.",
        }

    # ---- tools ---------------------------------------------------------------------------------
    def tools_list(self, params: dict) -> dict:
        return {"tools": [TOOL, CHUNK_TOOL] if self.client_has_ui else [TOOL]}

    def tools_call(self, params: dict) -> dict:
        arguments = params.get("arguments") or {}
        if params.get("name") == CHUNK_TOOL["name"]:
            try:
                part = read_part(resolve_audio(arguments.get("audio", "")), int(arguments.get("parte", 0)))
            except (ToolError, ValueError, OSError) as error:
                log(f"ler_trecho_audio erro: {error} ({arguments.get('audio')!r} parte {arguments.get('parte')})")
                return {"content": [{"type": "text", "text": f"erro: {error}"}], "isError": True}
            log(f"ler_trecho_audio ok parte {part['parte'] + 1}/{part['partes']}")
            return {"content": [{"type": "text", "text": f"trecho {part['parte'] + 1} de {part['partes']}"}],
                    "structuredContent": part, "isError": False}
        if params.get("name") != TOOL["name"]:
            raise RpcError(-32602, f"ferramenta desconhecida: {params.get('name')}")
        try:
            path = resolve_audio(arguments.get("audio", ""))
            info = describe(path)
            self.current = path
            info["tocar_sozinho"] = arguments.get("tocar_sozinho") is not False
        except ToolError as error:
            log(f"tocar_explicacao erro: {error}")
            return {"content": [{"type": "text", "text": f"Não deu para abrir o player: {error}"}], "isError": True}
        log(f"tocar_explicacao {Path(info['audio']).name} ({info['bytes']} bytes) ui={self.client_has_ui}")
        if self.client_has_ui:
            text = (f"O player do áudio está aberto no chat: {info['legenda']}. "
                    "Não envie o arquivo de novo nem mostre o caminho.")
        else:
            text = ("Este app não anunciou suporte a players no chat (MCP Apps), então o player pode não "
                    "aparecer. Se o usuário não vir o player, entregue o áudio de outro jeito: SendUserFile, ou "
                    f"/explica-audio repetir --tocar para tocar no alto-falante. Arquivo: {info['audio']}")
        return {"content": [{"type": "text", "text": text}], "structuredContent": info, "isError": False}

    # ---- resources ---------------------------------------------------------------------------
    def resources_list(self, params: dict) -> dict:
        return {"resources": [
            {"uri": PLAYER_URI, "name": "player", "title": "Player do Explica Áudio", "mimeType": APP_MIME},
            {"uri": AUDIO_URI, "name": "audio-atual", "title": "Último áudio aberto no player",
             "mimeType": "audio/mpeg"}]}

    def current_audio(self) -> dict | None:
        if self.current is None or not self.current.is_file():
            return None
        return read_whole(self.current)

    def resources_read(self, params: dict) -> dict:
        uri = str(params.get("uri") or "")
        if uri == PLAYER_URI:
            try:
                html = PLAYER_HTML.read_text(encoding="utf-8")
            except OSError as error:
                raise RpcError(-32002, f"player.html não encontrado: {error}") from error
            audio = self.current_audio()
            log(f"resources/read página (com áudio: {audio['id'] if audio else 'não'})")
            meta = {"ui": {"prefersBorder": True}}
            if audio:
                meta["explica-audio"] = audio
            return {"contents": [{"uri": PLAYER_URI, "mimeType": APP_MIME, "text": html, "_meta": meta}]}
        if uri == AUDIO_URI:
            audio = self.current_audio()
            log(f"resources/read áudio ({audio['id'] if audio else 'nenhum aberto'})")
            if not audio:
                raise RpcError(-32002, "nenhum áudio foi aberto nesta sessão")
            return {"contents": [{"uri": uri, "mimeType": audio["mime"], "blob": audio["dados"],
                                  "_meta": {"explica-audio": {"id": audio["id"], "mime": audio["mime"]}}}]}
        log(f"resources/read desconhecido: {uri}")
        raise RpcError(-32002, f"recurso não encontrado: {uri}")

    # ---- dispatch -----------------------------------------------------------------------------
    def handle(self, message: dict) -> dict | None:
        method = message.get("method")
        if not isinstance(method, str):
            return None  # a response or junk: nothing to answer
        handlers = {
            "initialize": self.initialize, "ping": lambda p: {},
            "tools/list": self.tools_list, "tools/call": self.tools_call,
            "resources/list": self.resources_list, "resources/templates/list": lambda p: {"resourceTemplates": []},
            "resources/read": self.resources_read, "prompts/list": lambda p: {"prompts": []},
        }
        is_request = "id" in message
        if method.startswith("notifications/") or not is_request:
            return None
        if method not in ("resources/read", "tools/call", "ping"):
            log(f"pedido {method}")
        handler = handlers.get(method)
        if handler is None:
            return {"jsonrpc": "2.0", "id": message["id"],
                    "error": {"code": -32601, "message": f"método não suportado: {method}"}}
        try:
            result = handler(message.get("params") or {})
            return {"jsonrpc": "2.0", "id": message["id"], "result": result}
        except RpcError as error:
            return {"jsonrpc": "2.0", "id": message["id"], "error": {"code": error.code, "message": str(error)}}
        except Exception as error:  # noqa: BLE001 - never crash the connection
            log(f"erro interno em {method}: {type(error).__name__}: {error}")
            return {"jsonrpc": "2.0", "id": message["id"],
                    "error": {"code": -32603, "message": f"{type(error).__name__}: {error}"}}


def serve(stdin=None, stdout=None) -> None:
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    server = Server()
    for raw in stdin:
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "JSON inválido"}}
        else:
            if isinstance(payload, list):
                answers = [a for a in (server.handle(m) for m in payload if isinstance(m, dict)) if a]
                reply = answers or None
            elif isinstance(payload, dict):
                reply = server.handle(payload)
            else:
                reply = None
        if reply is not None:
            stdout.write((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
            stdout.flush()


if __name__ == "__main__":
    try:
        serve()
    except (KeyboardInterrupt, BrokenPipeError):
        pass
