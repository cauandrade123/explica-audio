"""Tests for explica_audio.py. Standard library only; the voice engine is replaced by
the "falso" engine (a quiet tone), so they run anywhere, without models or speakers.

    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "explica-audio" / "scripts" / "explica_audio.py"

spec = importlib.util.spec_from_file_location("explica_audio", SCRIPT)
ea = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ea)


class TempHome(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"EXPLICA_AUDIO_HOME": self.tmp.name,
                                                "EXPLICA_AUDIO_MOTOR": "falso",
                                                "EXPLICA_AUDIO_SEM_TOCAR": "1"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()


class SecretsTest(unittest.TestCase):
    def test_credentials_are_redacted(self):
        text = ("chave AKIAABCDEFGHIJKLMNOP, token sk-ant-abc123def456ghi789jkl, "
                "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U "
                "e senha=hunter42 no banco postgres://admin:s3nh4@db:5432/app")
        cleaned, count = ea.redact_secrets(text, "pt")
        for leaked in ("AKIAABCDEFGHIJKLMNOP", "sk-ant", "eyJhbGci", "hunter42", "s3nh4"):
            self.assertNotIn(leaked, cleaned)
        self.assertGreaterEqual(count, 5)
        self.assertIn("um valor secreto", cleaned)

    def test_prose_and_paths_are_kept(self):
        text = "O token: ele é validado em src/components/authentication/LoginForm2Component.tsx."
        cleaned, count = ea.redact_secrets(text, "pt")
        self.assertEqual(count, 0)
        self.assertEqual(cleaned, text)


class SpeechTextTest(TempHome):
    def test_markup_is_removed(self):
        text = "## Título\n- **Cuidado**: veja https://x.com/a. Use `getUser` e o bloco:\n```js\nfoo()\n```"
        self.assertEqual(ea.strip_markup(text), "Título\nCuidado: veja um link. Use getUser e o bloco:")

    def test_lexicon_respells_dev_jargon(self):
        spoken, _ = ea.speech_text("O middleware valida o token no front-end com Node.js.", "pt")
        self.assertIn("mídouer", spoken)
        self.assertIn("tôquen", spoken)
        self.assertIn("frontênd", spoken)
        self.assertIn("nôudi djêiéss", spoken)

    def test_lexicon_keeps_longer_words(self):
        lexicon = ea.load_lexicon()
        self.assertEqual(ea.apply_lexicon("o tokenizer e o tokens_cache", lexicon), "o tokenizer e o tokens_cache")

    def test_lexicon_only_for_portuguese(self):
        spoken, _ = ea.speech_text("The middleware checks the token.", "en")
        self.assertIn("middleware", spoken)


class MarkersTest(unittest.TestCase):
    def test_markers_are_checked_against_the_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "src").mkdir()
            (root / "src" / "auth.ts").write_text("a\nb\nc\n", encoding="utf-8")
            markers = ea.validate_markers([
                {"arquivo": "src/auth.ts", "linha": 2, "nota": "ok"},
                {"arquivo": "src/auth.ts", "linha": "3-5", "nota": "faixa"},
                {"arquivo": "src/auth.ts", "linha": 9, "nota": "depois do fim"},
                {"arquivo": "src/nada.ts", "linha": 1, "nota": "inventado"},
                {"arquivo": "../fora.ts", "linha": 1, "nota": "fora"},
                {"arquivo": "src/auth.ts", "linha": None, "nota": "sem linha"},
            ], root)
        self.assertEqual([m["valido"] for m in markers], [True, True, False, False, False, False])
        self.assertEqual(markers[2]["motivo"], "o arquivo só tem 3 linhas")
        self.assertEqual(markers[3]["motivo"], "arquivo não existe")
        self.assertEqual(markers[4]["motivo"], "fora do repositório")


class ModeTest(TempHome):
    def mode(self, entrypoint, can_play=True, **extra):
        env = {"CLAUDE_CODE_ENTRYPOINT": entrypoint, **extra}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(ea, "player_command", return_value=["x"] if can_play else None):
            os.environ.pop("CLAUDE_CODE_REMOTE", None)
            return ea.delivery_mode()[0]

    def test_modes(self):
        self.assertEqual(self.mode("claude-desktop"), "card")
        self.assertEqual(self.mode("remote_cowork"), "card")
        self.assertEqual(self.mode("cli"), "tocar")
        self.assertEqual(self.mode("claude-vscode"), "tocar")
        self.assertEqual(self.mode("cli", can_play=False), "card")
        self.assertEqual(self.mode("algo-novo"), "ambos")
        self.assertEqual(self.mode("cli", EXPLICA_AUDIO_MODO="card"), "card")


class PlayerTest(unittest.TestCase):
    def test_native_players(self):
        with mock.patch.object(ea.sys, "platform", "darwin"), \
                mock.patch.object(ea.shutil, "which", return_value="/usr/bin/afplay"):
            self.assertEqual(ea.player_command(Path("a.wav"))[0], "afplay")
        with mock.patch.object(ea.sys, "platform", "win32"), \
                mock.patch.object(ea.shutil, "which", return_value="powershell"):
            command = ea.player_command(Path("C:/x/it's.wav"))
            self.assertIn("Media.SoundPlayer", command[-1])
            self.assertIn("it''s.wav", command[-1])
        with mock.patch.object(ea.sys, "platform", "linux"), \
                mock.patch.object(ea.shutil, "which", side_effect=lambda c: c == "aplay" and "/usr/bin/aplay"):
            self.assertEqual(ea.player_command(Path("a.wav"))[:2], ["aplay", "-q"])

    def test_stale_pid_is_never_killed(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"EXPLICA_AUDIO_HOME": tmp}):
            ea.save_state({"pid": os.getpid(), "inicio": time.time() - 3600, "duracao_s": 5})
            self.assertFalse(ea.stop_playback())
            self.assertIsNone(ea.load_state()["pid"])


class SettingsTest(TempHome):
    def test_defaults(self):
        self.assertEqual(ea.load_config(), {"velocidade": 1.0, "voz": "F2"})
        self.assertIn(ea.DEFAULT_VOICE, ea.VOICES)

    def test_settings_that_make_no_sense_are_ignored(self):
        ea.write_json(ea.home() / "config.json", {"motor": "kokoro", "velocidade": 1.1, "voz": "Beatriz",
                                                  "vozes": {"pt": "Beatriz"}})
        self.assertEqual(ea.load_config(), {"velocidade": 1.1, "voz": "F2"})

    def test_only_portuguese_and_english(self):
        self.assertEqual([ea.language_of(x) for x in ("pt-BR", "en-US", "EN", None, "fr", "es")],
                         ["pt", "en", "en", "pt", "pt", "pt"])


class WavTest(TempHome):
    def test_concat_and_duration(self):
        a, b = Path(self.tmp.name) / "a.wav", Path(self.tmp.name) / "b.wav"
        ea.write_tone(a, 1.0)
        ea.write_tone(b, 2.0)
        joined = ea.concat_wavs([a, b], Path(self.tmp.name) / "ab.wav", gap_s=0.5)
        self.assertAlmostEqual(ea.wav_duration(joined), 3.5, places=2)
        self.assertEqual(ea.format_duration(125.4), "2:05")

    def test_old_audio_is_cleaned(self):
        ea.audio_dir().mkdir(parents=True)
        old, new = ea.audio_dir() / "velho.wav", ea.audio_dir() / "novo.wav"
        old.write_bytes(b"x")
        new.write_bytes(b"x")
        past = time.time() - 10 * 86400
        os.utime(old, (past, past))
        self.assertEqual(ea.cleanup_cache(), 1)
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())


class CommandsTest(TempHome):
    def run_cli(self, *args, stdin=""):
        result = subprocess.run([sys.executable, str(SCRIPT), *args], input=stdin.encode(),
                                capture_output=True, env=os.environ.copy(), cwd=self.repo)
        return json.loads(result.stdout.decode("utf-8")), result.returncode

    def setUp(self):
        super().setUp()
        self.repo = Path(self.tmp.name) / "repo"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "src" / "auth.ts").write_text("x\n" * 40, encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=False)

    def test_narrar_end_to_end(self):
        narration = {
            "titulo": "Fluxo de login", "idioma": "pt-BR",
            "narracao": "O fluxo de login troca e-mail e senha por um token. Primeiro a rota recebe o pedido.",
            "roteiro": [{"arquivo": "src/auth.ts", "linha": 12, "nota": "rota de login"},
                        {"arquivo": "src/auth.ts", "linha": 400, "nota": "inventado"}],
            "partes": [{"rotulo": "Validação do token", "resumo": "Como ele confere o token", "alvo": "src/auth.ts, a validação"},
                       {"rotulo": "", "alvo": "sem nome"}, "lixo",
                       {"rotulo": "Rotas", "alvo": "as rotas"}, {"rotulo": "Banco", "alvo": "o banco"},
                       {"rotulo": "Uma a mais", "alvo": "não cabe"}],
        }
        out, code = self.run_cli("narrar", stdin="```json\n" + json.dumps(narration) + "\n```")
        self.assertEqual(code, 0, out)
        self.assertTrue(Path(out["audio"]).exists())
        transcript = Path(out["transcricao"]).read_text(encoding="utf-8")
        self.assertIn("O fluxo de login troca e-mail e senha", transcript)
        self.assertIn("Voz: F2 (gerada por IA)", transcript)
        self.assertEqual((out["idioma"], out["voz"]), ("pt", "F2"))
        self.assertEqual(out["legenda"].split(" · ")[0], "Fluxo de login")
        self.assertEqual([m["valido"] for m in out["roteiro"]], [True, False])
        self.assertEqual(len(out["avisos"]), 1)
        self.assertEqual([p["rotulo"] for p in out["partes"]], ["Validação do token", "Rotas", "Banco"])
        self.assertEqual(out["partes"][0]["alvo"], "src/auth.ts, a validação")
        self.assertNotIn("quiz", out)
        again, code = self.run_cli("repetir")
        self.assertEqual(code, 0)
        self.assertEqual(again["audio"], out["audio"])

    def test_errors_come_back_as_json(self):
        out, code = self.run_cli("narrar", stdin="isto não é JSON")
        self.assertEqual(code, 1)
        self.assertFalse(out["ok"])
        self.assertTrue(out["dica"])
        out, code = self.run_cli("repetir")
        self.assertEqual(code, 1)

    def test_velocidade(self):
        out, _ = self.run_cli("velocidade")
        self.assertEqual(out["velocidade"], 1.0)
        out, code = self.run_cli("velocidade", "1,3x")
        self.assertEqual((code, out["velocidade"]), (0, 1.3))
        self.assertEqual(self.run_cli("velocidade")[0]["velocidade"], 1.3)
        for wrong in ("3", "rápido"):
            out, code = self.run_cli("velocidade", wrong)
            self.assertEqual(code, 1)
            self.assertIn("0.7", out["dica"])

    def test_vozes_plays_the_samples(self):
        out, code = self.run_cli("vozes", "--sem-audio")
        self.assertEqual(code, 0, out)
        self.assertEqual([s["nome"] for s in out["amostras"]], list(ea.VOICES))
        self.assertEqual([s["ordem"] for s in out["amostras"]], list(range(1, 11)))
        self.assertTrue(Path(out["audio"]).with_suffix(".json").exists())

    def test_vozes_with_a_name_chooses_it(self):
        out, code = self.run_cli("vozes", "m3")
        self.assertEqual((code, out["voz"]), (0, "M3"))
        self.assertEqual(ea.load_config()["voz"], "M3")
        self.assertEqual(self.run_cli("info")[0]["voz"], "M3")
        out, code = self.run_cli("vozes", "Fulana")
        self.assertEqual(code, 1)
        self.assertIn("F2", out["dica"])
        self.assertEqual(self.run_cli("vozes", "padrão")[0]["voz"], ea.DEFAULT_VOICE)

    def test_setup_speaks_and_reports_the_player(self):
        out, code = self.run_cli("setup", "--sem-audio")
        self.assertEqual(code, 0, out)
        self.assertTrue(Path(out["audio"]).exists())
        self.assertIn(out["player"]["situacao"], ("plugin", "registrado", "falta registrar"))

    def test_sidecar_for_the_player(self):
        narration = {"titulo": "Cache", "narracao": "O cache guarda as respostas por cinco minutos. Depois expira."}
        out, code = self.run_cli("narrar", stdin=json.dumps(narration))
        self.assertEqual(code, 0, out)
        sidecar = json.loads(Path(out["audio"]).with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(sidecar["legenda"], out["legenda"])
        self.assertIn("alto_falante", out)

    def test_preparar_prints_nothing_and_returns_at_once(self):
        started = time.time()
        result = subprocess.run([sys.executable, str(SCRIPT), "preparar"], capture_output=True,
                                env=os.environ.copy(), cwd=self.repo)
        self.assertEqual((result.returncode, result.stdout), (0, b""))
        self.assertLess(time.time() - started, 10)

    def test_info_reports_installation_state(self):
        out, _ = self.run_cli("info")
        self.assertTrue(out["pronto"])
        self.assertFalse(out["instalando"])
        self.assertEqual(out["versao"], ea.VERSION)


class PacingTest(unittest.TestCase):
    def test_paragraphs_are_spoken_whole(self):
        text = ("O login troca senha por token. Pronto. Tudo começa na rota.\n\n"
                "Por que isso importa? Porque a senha é comparada com o hash.\nCuidado com a expiração.")
        segments = ea.speech_segments(text, 1.0)
        self.assertEqual([s["texto"] for s in segments], [
            "O login troca senha por token. Pronto. Tudo começa na rota.",
            "Por que isso importa? Porque a senha é comparada com o hash.", "Cuidado com a expiração."])
        self.assertEqual([s["pausa"] for s in segments], [ea.PAUSE_PARAGRAPH, ea.PAUSE_PARAGRAPH, 0.0])

    def test_a_long_paragraph_is_split_between_sentences_into_similar_parts(self):
        sentences = [f"Esta é a frase número {n}, que tem um tamanho parecido com o das outras." for n in range(9)]
        segments = ea.speech_segments(" ".join(sentences) + "\nFim.", 1.0)
        parts, last = [s["texto"] for s in segments[:-1]], segments[-1]
        self.assertEqual(" ".join(parts), " ".join(sentences))
        self.assertGreater(len(parts), 1)
        self.assertLessEqual(max(map(len, parts)), ea.PART_CHARS)
        self.assertGreater(min(map(len, parts)), max(map(len, parts)) / 2)
        self.assertTrue(all(p.endswith(".") for p in parts))
        self.assertEqual([s["pausa"] for s in segments],
                         [ea.PAUSE_SENTENCE] * (len(parts) - 1) + [ea.PAUSE_PARAGRAPH, 0.0])
        self.assertEqual(last["texto"], "Fim.")

    def test_one_endless_sentence_stays_whole(self):
        endless = "uma palavra depois da outra " * 40 + "e acabou."
        self.assertEqual([s["texto"] for s in ea.speech_segments(endless, 1.0)], [endless])

    def test_slower_speech_gets_longer_pauses(self):
        fast, slow = (ea.speech_segments("Uma parte aqui.\nOutra parte ali.", v)[0]["pausa"] for v in (1.0, 0.85))
        self.assertGreater(slow, fast)

    def test_fake_speech_includes_the_pauses(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a.wav"
            ea.write_fake_speech(target, [{"texto": "um dois três quatro cinco", "pausa": 1.0},
                                          {"texto": "seis sete oito nove dez", "pausa": 0}], 1.0)
            self.assertAlmostEqual(ea.wav_duration(target), 2 + 1 + 2, places=2)


FAKE_CLAUDE = '''
import json, os, sys
from pathlib import Path
target = Path(os.environ["CLAUDE_CONFIG_DIR"]) / ".claude.json"
data = json.loads(target.read_text()) if target.exists() else {}
servers = data.setdefault("mcpServers", {})
args = sys.argv[1:]
name = "explica-audio-player"
assert args[:4] in (["mcp", "add", "--scope", "user"], ["mcp", "remove", "--scope", "user"]), args
if args[1] == "remove":
    del servers[name]
else:
    assert name not in servers, "already exists"
    assert args[4:6] == [name, "--"], args
    servers[name] = {"type": "stdio", "command": args[6], "args": args[7:]}
target.write_text(json.dumps(data))
'''


class RegisterPlayerTest(TempHome):
    """The skill registers the player in Claude Code, but only when `player --registrar` runs."""

    def setUp(self):
        super().setUp()
        folder = Path(self.tmp.name) / "claude"
        folder.mkdir()
        self.config = folder / ".claude.json"
        script = folder / "claude.py"
        script.write_text(FAKE_CLAUDE, encoding="utf-8")
        os.environ["CLAUDE_CONFIG_DIR"] = str(folder)
        patches = [mock.patch.object(ea, "claude_command", return_value=[sys.executable, str(script)]),
                   mock.patch.object(ea, "uv_binary", return_value="/bin/uv"),
                   mock.patch.object(ea, "inside_plugin", return_value=False)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def player(self, register=False):
        return ea.cmd_player(mock.Mock(registrar=register))

    def test_looking_changes_nothing(self):
        out = self.player()
        self.assertEqual(out["situacao"], "falta registrar")
        self.assertIn("claude mcp add", out["comando"])
        self.assertFalse(self.config.exists())

    def test_registers_once(self):
        self.assertEqual(self.player(register=True)["situacao"], "registrado")
        entry = json.loads(self.config.read_text())["mcpServers"]["explica-audio-player"]
        self.assertEqual(entry["command"], "/bin/uv")
        self.assertEqual(Path(entry["args"][-1]), SCRIPT.with_name("player_mcp.py"))
        out = self.player(register=True)
        self.assertEqual((out["situacao"], out["abrir_nova_sessao"]), ("registrado", False))

    def test_a_registration_that_points_nowhere_is_replaced(self):
        self.config.write_text(json.dumps({"outra": 1, "mcpServers": {
            "explica-audio-player": {"command": "uv", "args": ["run", "/sumiu/player_mcp.py"]}}}))
        self.assertEqual(self.player()["situacao"], "falta registrar")
        self.assertEqual(self.player(register=True)["situacao"], "registrado")
        self.assertEqual(json.loads(self.config.read_text())["outra"], 1)

    def test_the_plugin_already_brings_the_player(self):
        with mock.patch.object(ea, "inside_plugin", return_value=True):
            self.assertEqual(self.player(register=True)["situacao"], "plugin")
        self.assertFalse(self.config.exists())

    def test_without_the_claude_command_it_hands_over_the_line(self):
        with mock.patch.object(ea, "claude_command", return_value=None):
            with self.assertRaises(ea.UserError) as caught:
                self.player(register=True)
        self.assertIn("claude mcp add", caught.exception.dica)


class PackagingTest(unittest.TestCase):
    def test_every_file_has_the_same_version(self):
        plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        found = {plugin["version"], market["metadata"]["version"], market["plugins"][0]["version"], ea.VERSION}
        for name in ("player_mcp.py", "player.html"):
            text = SCRIPT.with_name(name).read_text(encoding="utf-8")
            self.assertIn(f'"{ea.VERSION}"', text, name)
        self.assertEqual(found, {"0.4.1"})

    def test_docs_do_not_mention_what_was_removed(self):
        files = [ROOT / "README.md", ROOT / "README.pt-BR.md", ROOT / "THIRD_PARTY_NOTICES.md", ROOT / "hooks" / "hooks.json",
                 *(ROOT / "skills" / "explica-audio").rglob("*.md"), SCRIPT, SCRIPT.with_name("motor_tts.py")]
        for path in files:
            text = path.read_text(encoding="utf-8")
            for gone in ("--quiz", "--curto", "--completo", "/explica-audio config", "--todos", "kitten",
                         "kokoro", "espeak", "beatriz", "130 mb"):
                self.assertFalse(gone in text.lower(), f"{gone} ainda aparece em {path.name}")


class FakeHub:
    """A local HTTP server that looks like a Hugging Face repo, with Range support."""

    def __init__(self, files: dict[str, bytes], fail_once: set | None = None):
        import http.server
        self.files, self.fail_once, self.requests = files, set(fail_once or ()), []
        hub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                prefix = f"/{ea.MODEL_REPO}/resolve/{ea.MODEL_REVISION}/"
                name = self.path[len(prefix):] if self.path.startswith(prefix) else None
                hub.requests.append((name, self.headers.get("Range")))
                if name not in hub.files:
                    self.send_error(404)
                    return
                data = hub.files[name]
                start = 0
                if self.headers.get("Range"):
                    start = int(self.headers["Range"].split("=")[1].rstrip("-"))
                    self.send_response(206)
                else:
                    self.send_response(200)
                body = data[start:]
                if name in hub.fail_once:          # cut the first answer in half
                    hub.fail_once.discard(name)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body[: len(body) // 2])
                    self.wfile.flush()
                    self.connection.close()
                    return
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        import threading
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class DownloadTest(TempHome):
    def setUp(self):
        super().setUp()
        self.files = {"onnx/voz.onnx": os.urandom(300_000), "onnx/tts.json": b"{}", "voice_styles/F2.json": b"f" * 900}
        patch = mock.patch.object(ea, "MODEL_FILES", {name: len(data) for name, data in self.files.items()})
        patch.start()
        self.addCleanup(patch.stop)

    def hub(self, **options) -> FakeHub:
        hub = FakeHub(self.files, **options)
        self.addCleanup(hub.close)
        os.environ["HF_ENDPOINT"] = hub.url
        self.addCleanup(os.environ.pop, "HF_ENDPOINT", None)
        return hub

    def test_everything_comes_once(self):
        hub = self.hub()
        self.assertFalse(ea.model_ready())
        self.assertEqual(ea.download_model(), sum(map(len, self.files.values())))
        self.assertEqual(sorted(name for name, _ in hub.requests), sorted(self.files))
        for name, data in self.files.items():
            self.assertEqual((ea.model_dir() / name).read_bytes(), data)
        self.assertTrue(ea.model_ready())
        hub.requests.clear()
        self.assertEqual(ea.download_model(), 0)
        self.assertEqual(hub.requests, [])

    def test_a_damaged_file_is_downloaded_again(self):
        self.hub()
        ea.download_model()
        (ea.model_dir() / "onnx/voz.onnx").write_bytes(b"pela metade")
        self.assertFalse(ea.model_ready())
        ea.download_model()
        self.assertTrue(ea.model_ready())

    def test_an_interrupted_download_resumes(self):
        hub = self.hub(fail_once={"onnx/voz.onnx"})
        with mock.patch.object(ea.time, "sleep"):
            ea.download_model()
        self.assertEqual((ea.model_dir() / "onnx/voz.onnx").read_bytes(), self.files["onnx/voz.onnx"])
        ranges = [r for name, r in hub.requests if name == "onnx/voz.onnx"]
        self.assertEqual(ranges[0], None)
        self.assertTrue(ranges[1].startswith("bytes="))
        self.assertFalse((ea.model_dir() / "onnx/voz.onnx.part").exists())

    def test_a_file_with_another_size_is_refused(self):
        ea.MODEL_FILES["onnx/tts.json"] = 99
        self.hub()
        with mock.patch.object(ea.time, "sleep"), self.assertRaises(ea.UserError):
            ea.download_model()
        self.assertFalse((ea.model_dir() / "onnx/tts.json").exists())

    def test_missing_file_is_a_clear_error(self):
        del self.files["voice_styles/F2.json"]
        self.hub()
        with self.assertRaises(ea.UserError) as caught:
            ea.download_model()
        self.assertIn("HTTP 404", str(caught.exception))
        self.assertIn("HF_ENDPOINT", caught.exception.dica)

    def test_the_real_list_has_every_voice_and_a_fixed_version(self):
        mock.patch.stopall()
        spec.loader.exec_module(ea)
        self.assertEqual(sorted(Path(n).stem for n in ea.MODEL_FILES if n.startswith("voice_styles/")), sorted(ea.VOICES))
        self.assertRegex(ea.MODEL_REVISION, r"^[0-9a-f]{40}$")
        self.assertAlmostEqual(sum(ea.MODEL_FILES.values()) / 1e6, 401, delta=1)


class InstallTest(TempHome):
    def test_lock_is_exclusive_and_goes_stale(self):
        first, second = ea.InstallLock(), ea.InstallLock()
        self.assertTrue(first.acquire())
        self.assertFalse(second.acquire())
        self.assertTrue(ea.install_busy())
        first._stop.set()
        past = time.time() - ea.LOCK_STALE_S - 5
        os.utime(first.path, (past, past))
        self.assertFalse(ea.install_busy())
        self.assertTrue(second.acquire())          # a dead holder doesn't block forever
        second.release()
        self.assertFalse(second.path.exists())

    def test_prune_removes_only_what_is_never_loaded(self):
        packages = ea.venv_dir() / "lib" / "python3.12" / "site-packages"
        keep = [packages / "numpy" / "core.py", packages / "onnxruntime" / "capi" / "lib.so"]
        drop = [packages / "numpy" / "tests" / "t.py", packages / "numpy" / "linalg" / "tests" / "t.py",
                packages / "onnxruntime" / "transformers" / "x.py", packages / "onnxruntime" / "tools" / "x.py"]
        for path in keep + drop:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x" * 100)
        self.assertGreaterEqual(ea.prune_engine_env(), 400)
        self.assertTrue(all(p.exists() for p in keep))
        self.assertFalse(any(p.exists() for p in drop))


if __name__ == "__main__":
    unittest.main()
