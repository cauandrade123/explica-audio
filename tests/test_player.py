"""Tests for the in-chat player (player_mcp.py + player.html).

The MCP tests use only the standard library. The browser tests play the host's part of
MCP Apps in headless Chrome: they load the view in a sandboxed iframe with the default
security policy of the spec, answer ui/initialize, send the tool result and pass the
view's resources/read calls to the real server. They are skipped without Playwright and
Chrome (pip install playwright; Chrome or `playwright install chromium`).

    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "explica-audio" / "scripts"
SERVER = SCRIPTS / "player_mcp.py"
SPEC_CSP = ("default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; media-src 'self' data:; connect-src 'none'")


def write_wav(path: Path, seconds: float, rate: int = 24000) -> None:
    import math
    import struct
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(b"".join(struct.pack("<h", int(3000 * math.sin(2 * math.pi * 330 * i / rate)))
                                 for i in range(int(seconds * rate))))


class McpClient:
    def __init__(self, home: str):
        env = {**os.environ, "EXPLICA_AUDIO_HOME": home}
        self.process = subprocess.Popen([sys.executable, str(SERVER)], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, env=env)
        self.lock = threading.Lock()
        self.next_id = 1000

    def raw(self, message: dict) -> dict | None:
        with self.lock:
            self.process.stdin.write((json.dumps(message) + "\n").encode())
            self.process.stdin.flush()
            if "id" not in message:
                return None
            return json.loads(self.process.stdout.readline())

    def call(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        return self.raw({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params or {}})

    def close(self) -> None:
        self.process.stdin.close()
        self.process.wait(timeout=10)
        self.process.stdout.close()


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.audio = Path(self.tmp.name) / "audios" / "20260101-120000-fluxo-de-login.wav"
        write_wav(self.audio, 2.5)
        self.audio.with_suffix(".json").write_text(json.dumps({"titulo": "Fluxo de login",
                                                               "legenda": "Fluxo de login · 0:03"}), encoding="utf-8")
        self.client = McpClient(self.tmp.name)

    def tearDown(self):
        self.client.close()
        self.tmp.cleanup()

    def initialize(self, ui: bool = True) -> dict:
        capabilities = {"extensions": {"io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}}} \
            if ui else {}
        answer = self.client.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": capabilities,
                                                 "clientInfo": {"name": "teste", "version": "1"}})
        self.client.raw({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return answer

    def test_handshake_and_tool_points_to_the_player(self):
        answer = self.initialize()
        self.assertEqual(answer["result"]["protocolVersion"], "2025-06-18")
        tools = self.client.call("tools/list")["result"]["tools"]
        self.assertEqual(tools[0]["name"], "tocar_explicacao")
        self.assertEqual(tools[0]["_meta"]["ui"]["resourceUri"], "ui://explica-audio/player.html")
        page = self.client.call("resources/read", {"uri": "ui://explica-audio/player.html"})["result"]["contents"][0]
        self.assertEqual(page["mimeType"], "text/html;profile=mcp-app")
        self.assertIn("ui/initialize", page["text"])
        self.assertIn("ui://explica-audio/player.html",
                      [r["uri"] for r in self.client.call("resources/list")["result"]["resources"]])

    def open_audio(self, audio: str) -> dict:
        return self.client.call("tools/call", {"name": "tocar_explicacao", "arguments": {"audio": audio}})["result"]

    def test_audio_resource_is_declared_by_a_tool_and_follows_the_last_call(self):
        self.initialize()
        declared = {t["_meta"]["ui"]["resourceUri"] for t in self.client.call("tools/list")["result"]["tools"]}
        self.assertEqual(declared, {"ui://explica-audio/player.html", "ui://explica-audio/audio-atual"})
        self.assertIn("error", self.client.call("resources/read", {"uri": "ui://explica-audio/audio-atual"}))
        result = self.open_audio(str(self.audio))
        self.assertFalse(result["isError"])
        info = result["structuredContent"]
        self.assertEqual((info["id"], info["legenda"]), ("20260101-120000-fluxo-de-login", "Fluxo de login · 0:03"))
        content = self.client.call("resources/read", {"uri": "ui://explica-audio/audio-atual"})["result"]["contents"][0]
        self.assertEqual(content["_meta"]["explica-audio"]["id"], info["id"])
        self.assertEqual((content["mimeType"], base64.b64decode(content["blob"])), ("audio/wav", self.audio.read_bytes()))

    def test_page_carries_the_audio_too(self):
        self.initialize()
        read = lambda: self.client.call("resources/read", {"uri": "ui://explica-audio/player.html"})["result"]["contents"]
        self.assertNotIn("explica-audio", read()[0]["_meta"])
        self.open_audio(str(self.audio))
        contents = read()
        self.assertEqual(len(contents), 1)
        self.assertEqual(base64.b64decode(contents[0]["_meta"]["explica-audio"]["dados"]), self.audio.read_bytes())

    def test_the_small_mp3_is_used_when_there_is_one(self):
        self.initialize()
        self.audio.with_suffix(".mp3").write_bytes(b"ID3 pequeno")
        self.assertEqual(self.open_audio(str(self.audio))["structuredContent"]["bytes"], 11)
        content = self.client.call("resources/read", {"uri": "ui://explica-audio/audio-atual"})["result"]["contents"][0]
        self.assertEqual((content["mimeType"], base64.b64decode(content["blob"])), ("audio/mpeg", b"ID3 pequeno"))

    def test_player_only_tool_reads_parts_that_join_as_base64(self):
        self.initialize()
        tools = {t["name"]: t for t in self.client.call("tools/list")["result"]["tools"]}
        self.assertEqual(tools["ler_trecho_audio"]["_meta"]["ui"]["visibility"], ["app"])
        texts, index, total = [], 0, 1
        while index < total:
            part = self.client.call("tools/call", {"name": "ler_trecho_audio", "arguments": {
                "audio": self.audio.name, "parte": index}})["result"]["structuredContent"]
            texts.append(part["dados"])
            total, index = part["partes"], index + 1
        self.assertGreater(total, 1)
        self.assertLess(max(map(len, texts)), 150_000)
        self.assertEqual(base64.b64decode("".join(texts)), self.audio.read_bytes())

    def test_hosts_without_apps_dont_see_the_internal_tool(self):
        self.initialize(ui=False)
        names = [t["name"] for t in self.client.call("tools/list")["result"]["tools"]]
        self.assertEqual(names, ["tocar_explicacao"])

    def test_only_audio_folder_files(self):
        self.initialize()
        outside = Path(self.tmp.name) / "segredo.wav"
        write_wav(outside, 0.5)
        for path in (str(outside), "../segredo.wav", str(self.audio.with_suffix(".json")), "/etc/passwd"):
            result = self.client.call("tools/call", {"name": "tocar_explicacao", "arguments": {"audio": path}})
            self.assertTrue(result["result"]["isError"], path)
            part = self.client.call("tools/call", {"name": "ler_trecho_audio", "arguments": {"audio": path, "parte": 0}})
            self.assertTrue(part["result"]["isError"], path)
        self.assertIn("error", self.client.call("resources/read", {"uri": "ui://explica-audio/audio-atual"}))

    def test_hosts_without_mcp_apps_get_a_fallback_hint(self):
        self.initialize(ui=False)
        result = self.client.call("tools/call", {"name": "tocar_explicacao",
                                                 "arguments": {"audio": str(self.audio)}})["result"]
        self.assertIn("repetir --tocar", result["content"][0]["text"])

    def test_unknown_methods_and_bad_json(self):
        self.assertEqual(self.client.call("nada/disso")["error"]["code"], -32601)
        self.client.process.stdin.write(b"{isto nao e json\n")
        self.client.process.stdin.flush()
        self.assertEqual(json.loads(self.client.process.stdout.readline())["error"]["code"], -32700)


def browser_available() -> str | None:
    import importlib.util
    if importlib.util.find_spec("playwright") is None:
        return None
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    return "bundled"


HOST_PAGE = """<!DOCTYPE html><html><body>
<iframe id="view" sandbox="allow-scripts" style="width:420px;height:160px;border:0"></iframe>
<script>
const frame = document.getElementById('view');
window.__log = [];
function toView(message) { frame.contentWindow.postMessage(message, '*'); }
window.addEventListener('message', async (event) => {
  if (event.source !== frame.contentWindow) return;
  const m = event.data; window.__log.push(m.method || ('resposta ' + m.id));
  if (m.method === 'ui/initialize') {
    toView({jsonrpc: '2.0', id: m.id, result: {protocolVersion: '2026-01-26', hostInfo: {name: 'teste', version: '1'},
      hostCapabilities: {serverResources: {}}, hostContext: {theme: 'dark',
        styles: {variables: {'--color-text-primary': '#fafafa'}}}}});
  } else if (m.method === 'ui/notifications/initialized') {
    toView({jsonrpc: '2.0', method: 'ui/notifications/tool-input', params: {arguments: window.__args}});
    toView({jsonrpc: '2.0', method: 'ui/notifications/tool-result', params: window.__result});
  } else if (m.method === 'resources/read' && window.__declared && !window.__declared.includes(m.params.uri)) {
    toView({jsonrpc: '2.0', id: m.id, error: {code: -32603, message: 'Resource unavailable: read_failed'}});
  } else if (m.method === 'resources/read' && window.__blockResources) {
    toView({jsonrpc: '2.0', id: m.id, error: {code: -32603, message: 'Resource unavailable: read_failed'}});
  } else if (m.method === 'tools/call' && window.__blockTools) {
    toView({jsonrpc: '2.0', id: m.id, error: {code: -32601, message: 'IPC not available for MCP tool call'}});
  } else if (m.method === 'resources/read' || m.method === 'tools/call') {
    toView(JSON.parse(await window.mcpRequest(JSON.stringify(m))));
  } else if (m.method === 'ui/notifications/size-changed') {
    window.__size = m.params;
  }
});
window.startView = (html, args, result) => { window.__args = args; window.__result = result; frame.srcdoc = html; };
</script></body></html>"""


@unittest.skipUnless(browser_available(), "Playwright e Chrome não estão instalados")
class ViewTest(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright
        self.tmp = tempfile.TemporaryDirectory()
        self.audio = Path(self.tmp.name) / "audios" / "teste.wav"
        write_wav(self.audio, 12.0)     # 576 KB: two parts
        self.client = McpClient(self.tmp.name)
        self.client.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {
            "extensions": {"io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}}}})
        self.playwright = sync_playwright().start()
        executable = browser_available()
        options = {"args": ["--autoplay-policy=no-user-gesture-required"]}
        if executable != "bundled":
            options["executable_path"] = executable
        self.browser = self.playwright.chromium.launch(**options)
        self.page = self.browser.new_page()
        self.page.expose_function("mcpRequest", lambda text: json.dumps(self.client.raw(json.loads(text))))
        # The host page needs a real origin: Chrome refuses sandboxed frames inside about:blank.
        site = Path(self.tmp.name) / "site"
        site.mkdir()
        (site / "host.html").write_text(HOST_PAGE, encoding="utf-8")
        import functools
        import http.server

        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(site)))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.page.goto(f"http://127.0.0.1:{self.httpd.server_address[1]}/host.html")

    def tearDown(self):
        self.browser.close()
        self.playwright.stop()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.client.close()
        self.tmp.cleanup()

    def open_player(self, csp: str, extra: dict | None = None, block: str = "") -> object:
        if block:
            self.page.evaluate(f"window.__block{block} = true")
        html = self.client.call("resources/read", {"uri": "ui://explica-audio/player.html"})["result"]["contents"][0]["text"]
        html = html.replace("<head>", f'<head><meta http-equiv="Content-Security-Policy" content="{csp}">', 1)
        arguments = {"audio": str(self.audio), **(extra or {})}
        result = self.client.call("tools/call", {"name": "tocar_explicacao", "arguments": arguments})["result"]
        self.page.evaluate("([h, a, r]) => window.startView(h, a, r)", [html, arguments, result])
        deadline = time.time() + 20
        while time.time() < deadline:
            frames = [f for f in self.page.frames if f != self.page.main_frame]
            if frames:
                try:
                    state = frames[0].evaluate("document.documentElement.dataset.estado || ''")
                except Exception:   # the frame is still loading its srcdoc
                    state = ""
                if state:
                    return frames[0]
            time.sleep(0.2)
        self.fail(f"o player não ficou pronto; mensagens: {self.page.evaluate('window.__log')}")

    def test_plays_with_the_spec_default_policy(self):
        view = self.open_player(SPEC_CSP)
        self.assertEqual(view.evaluate("document.documentElement.dataset.estado"), "pronto")
        self.assertEqual(view.evaluate("document.documentElement.dataset.motor"), "html")
        self.assertIn("/ 0:12", view.evaluate("document.getElementById('time').textContent"))
        self.assertFalse(view.evaluate("document.getElementById('play').disabled"))
        self.assertFalse(view.evaluate("document.getElementById('speed').hidden"))
        time.sleep(1.2)
        self.assertNotEqual(view.evaluate("document.getElementById('time').textContent")[:4], "0:00",
                            "o áudio deveria estar tocando sozinho")
        self.assertIsNotNone(self.page.evaluate("window.__size"))

    def test_no_autoplay_when_the_speakers_already_play(self):
        view = self.open_player(SPEC_CSP, extra={"tocar_sozinho": False})
        time.sleep(1.0)
        self.assertEqual(view.evaluate("document.getElementById('time').textContent")[:4], "0:00")
        self.assertEqual(view.evaluate("document.getElementById('status').textContent"), "Pronto para tocar.")

    def path_used(self, view) -> str:
        self.assertEqual(view.evaluate("document.documentElement.dataset.estado"), "pronto",
                         view.evaluate("document.getElementById('status').textContent"))
        return view.evaluate("document.documentElement.dataset.caminho")

    def test_plays_under_the_rules_of_the_code_tab(self):
        """Reads only of URIs that a tool declares, and no tools/call (claude-code#106708)."""
        declared = [t["_meta"]["ui"]["resourceUri"] for t in self.client.call("tools/list")["result"]["tools"]]
        self.page.evaluate("(uris) => { window.__declared = uris; }", declared)
        self.assertEqual(self.path_used(self.open_player(SPEC_CSP, block="Tools")), "áudio")

    def test_plays_when_the_host_only_knows_the_page(self):
        """A host with an old tool list (it can be cached) allows only the page's own URI."""
        self.page.evaluate("window.__declared = ['ui://explica-audio/player.html']")
        self.assertEqual(self.path_used(self.open_player(SPEC_CSP, block="Tools")), "página")

    def test_plays_through_the_tool_when_the_host_refuses_resource_reads(self):
        self.assertEqual(self.path_used(self.open_player(SPEC_CSP, block="Resources")), "ferramenta")

    def test_says_what_to_do_when_every_path_is_refused(self):
        self.page.evaluate("window.__declared = []")
        view = self.open_player(SPEC_CSP, block="Tools")
        self.assertEqual(view.evaluate("document.documentElement.dataset.estado"), "erro")
        self.assertIn("repetir --tocar", view.evaluate("document.getElementById('status').textContent"))

    def test_falls_back_to_web_audio_when_data_media_is_blocked(self):
        view = self.open_player(SPEC_CSP.replace("media-src 'self' data:", "media-src 'none'"))
        self.assertEqual(view.evaluate("document.documentElement.dataset.estado"), "pronto")
        self.assertEqual(view.evaluate("document.documentElement.dataset.motor"), "webaudio")
        self.assertTrue(view.evaluate("document.getElementById('speed').hidden"))
        view.click("#play") if view.evaluate("document.getElementById('play').getAttribute('aria-label')") == "Tocar" \
            else None
        time.sleep(1.2)
        self.assertNotEqual(view.evaluate("document.getElementById('time').textContent")[:4], "0:00")


if __name__ == "__main__":
    unittest.main()
