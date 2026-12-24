"""Tests for explica_audio.py. Standard library only; the voice engine is replaced by
the "falso" engine (a quiet tone), so they run anywhere, without models or speakers.

    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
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
        self.assertEqual(ea.strip_markup(text), "Título\n\nCuidado: veja um link. Use getUser e o bloco:")

    def spoken(self, text, language="pt"):
        return ea.speech_text(text, language)[0]

    def test_only_the_terms_the_voice_gets_wrong_are_respelled(self):
        self.assertEqual(self.spoken("O middleware valida o token no backend."), "O middleware valida o token no backend.")
        spoken = self.spoken("A rota lê o MySQL e devolve um JSON.")
        self.assertNotIn("MySQL", spoken)
        self.assertNotIn("JSON", spoken)

    def test_the_users_own_words_win(self):
        ea.write_json(ea.home() / "lexico.json", {"nginx": "êndjin éks", "JSON": "djêison"})
        self.assertEqual(self.spoken("O nginx devolve um JSON."), "O êndjin éks devolve um djêison.")
        self.assertEqual(self.spoken("O nginx-proxy e o meu_nginx2."), "O nginx-proxy e o meu nginx2.")

    def test_a_broken_list_is_ignored(self):
        for content in (["nginx"], {"nginx": 3, "api": None}):
            ea.write_json(ea.home() / "lexico.json", content)
            self.assertEqual(self.spoken("O nginx chama a api."), "O nginx chama a api.")

    def test_the_list_is_only_for_portuguese(self):
        self.assertEqual(self.spoken("It returns JSON from MySQL.", "en"), "It returns JSON from MySQL.")

    def test_numbers_and_names_the_voice_stumbles_on(self):
        for written, spoken in (("Abre das 9h às 18h.", "Abre das 9 horas às 18 horas."),
                                ("Roda às 9h30.", "Roda às 9 horas e 30."),
                                ("Roda às 9:30 e às 10:00.", "Roda às 9 e 30 e às 10 horas."),
                                ("Devolve -1 quando falha.", "Devolve menos 1 quando falha."),
                                ("A versão 2.1 de 2024-12 tem 80% e custa R$ 49,90.", "A versão 2.1 de 2024-12 tem 80% e custa R$ 49,90."),
                                ("O getUserById chama validateToken.", "O get User By Id chama validate Token."),
                                ("O JavaScript do Next.js no GitHub.", "O JavaScript do Next jota esse no GitHub.")):
            self.assertEqual(self.spoken(written), spoken)
        self.assertEqual(self.spoken("It returns -1 in getUserById at 9:30.", "en"), "It returns minus 1 in get User By Id at 9:30.")

    def test_paragraphs_stay_apart(self):
        self.assertEqual(self.spoken("Um.\n\n\nDois.\nTrês."), "Um.\n\nDois.\n\nTrês.")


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
        # Whoever runs the tests may have these set in their own shell.
        clean = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CODE_REMOTE", "EXPLICA_AUDIO_MODO")}
        env = {**clean, "CLAUDE_CODE_ENTRYPOINT": entrypoint, **extra}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(ea, "player_command", return_value=["x"] if can_play else None):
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
        self.assertEqual(ea.load_config(), {"velocidade": 1.0, "vozes": {"pt": "thiago", "en": "wyatt"}})

    def test_settings_that_make_no_sense_are_ignored(self):
        for stored in ({"voz": "F2", "motor": "outro"}, {"vozes": "leonor", "velocidade": "rápida"},
                       {"vozes": {"pt": "savannah", "en": "Fulana"}, "velocidade": 9}):
            ea.write_json(ea.home() / "config.json", stored)
            self.assertEqual(ea.load_config(), {"velocidade": 1.0, "vozes": {"pt": "thiago", "en": "wyatt"}})
        ea.write_json(ea.home() / "config.json", {"vozes": {"pt": "leonor"}, "velocidade": 1.1})
        self.assertEqual(ea.load_config(), {"velocidade": 1.1, "vozes": {"pt": "leonor", "en": "wyatt"}})

    def test_only_portuguese_and_english(self):
        self.assertEqual([ea.language_of(x) for x in ("pt-BR", "en-US", "EN", None, "fr", "es")],
                         ["pt", "en", "en", "pt", "pt", "pt"])


class VoicesTest(unittest.TestCase):
    def test_every_voice_is_complete(self):
        self.assertEqual({v["idioma"] for v in ea.VOICES.values()}, {"pt", "en"})
        for name, voice in ea.VOICES.items():
            self.assertRegex(name, r"^[a-z]+$")
            self.assertIn(voice["genero"], ("masculina", "feminina"))
            self.assertEqual(len(base64.b64decode(voice["timbre"])), 192 * 4, name)
            self.assertTrue(all(isinstance(dose, (int, float)) for dose in voice["controles"].values()))
            low, high = (70, 150) if voice["genero"] == "masculina" else (150, 350)
            self.assertTrue(low <= voice["tom"] <= high, name)        # Hz: how the program knows it is still the same voice
        for language, name in ea.DEFAULT_VOICES.items():
            self.assertEqual(ea.VOICES[name]["idioma"], language)


class WavTest(TempHome):
    def test_duration(self):
        audio = Path(self.tmp.name) / "a.wav"
        ea.write_tone(audio, 1.5)
        self.assertAlmostEqual(ea.wav_duration(audio), 1.5, places=2)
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
        self.assertIn("Voz: Thiago (gerada por IA)", transcript)
        self.assertEqual((out["idioma"], out["voz"]), ("pt", "Thiago"))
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

    def test_vozes_plays_the_samples_of_one_language(self):
        out, code = self.run_cli("vozes", "--sem-audio")
        self.assertEqual(code, 0, out)
        self.assertEqual([(s["ordem"], s["nome"], s["descricao"]) for s in out["amostras"]],
                         [(1, "Thiago", "masculina"), (2, "Leonor", "feminina")])
        self.assertEqual((out["voz_atual"], out["idioma"]), ("Thiago", "pt"))
        self.assertTrue(Path(out["audio"]).with_suffix(".json").exists())
        out, code = self.run_cli("vozes", "--sem-audio", "--idioma", "en")
        self.assertEqual(([s["nome"] for s in out["amostras"]], out["voz_atual"]), (["Wyatt", "Savannah"], "Wyatt"))

    def test_vozes_with_a_name_chooses_it_for_its_language(self):
        out, code = self.run_cli("vozes", "LEONOR")
        self.assertEqual((code, out["voz"], out["idioma"]), (0, "Leonor", "pt"))
        self.run_cli("vozes", "savannah")
        self.assertEqual(ea.load_config()["vozes"], {"pt": "leonor", "en": "savannah"})
        self.assertEqual(self.run_cli("info")[0]["vozes"], {"pt": "Leonor", "en": "Savannah"})
        out, code = self.run_cli("vozes", "Fulana")
        self.assertEqual(code, 1)
        self.assertIn("Thiago", out["dica"])
        self.assertEqual(self.run_cli("vozes", "padrão")[1], 0)
        self.assertEqual(ea.load_config()["vozes"], ea.DEFAULT_VOICES)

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


class PiecesTest(unittest.TestCase):
    def test_a_normal_explanation_is_spoken_in_one_go(self):
        text = "Olha só como funciona.\n\n" + "O pedido chega na rota e passa pelo middleware. " * 20
        self.assertLess(len(text), ea.PIECE_CHARS)
        self.assertEqual(ea.speech_pieces(text), [text.strip()])

    def test_a_very_long_one_is_divided_between_sentences_into_similar_pieces(self):
        paragraph = " ".join(f"Esta é a frase número {n}, que tem um tamanho parecido com o das outras." for n in range(8))
        text = "\n\n".join([paragraph] * 7)
        pieces = ea.speech_pieces(text)
        self.assertEqual(" ".join(" ".join(pieces).split()), " ".join(text.split()))
        self.assertGreater(len(pieces), 1)
        self.assertLessEqual(max(map(len, pieces)), ea.PIECE_CHARS)
        self.assertGreater(min(map(len, pieces)), max(map(len, pieces)) / 2)
        self.assertTrue(all(p.endswith(".") for p in pieces))
        self.assertTrue(any("\n\n" in p for p in pieces))

    def test_one_endless_sentence_stays_whole(self):
        endless = "uma palavra depois da outra " * 80 + "e acabou."
        self.assertEqual(ea.speech_pieces(endless), [endless])


FAKE_PROGRAM = '''
import json, os, sys, wave
from pathlib import Path
request = json.loads(sys.stdin.buffer.read())
Path("pedido.json").write_text(json.dumps(request), encoding="utf-8")
print("conversa do motor", file=sys.stderr)
mood = os.environ.get("HUMOR")
if mood == "quebrado":
    sys.exit(3)
if mood == "recusa":
    print(json.dumps({"ok": False, "erro": "a voz não abriu"}))
    sys.exit(1)
with wave.open(request["saida"] + ".wav", "wb") as out:
    out.setnchannels(1); out.setsampwidth(2); out.setframerate(44100)
    out.writeframes(bytes(2 * 44100 * 3))
Path(request["saida"] + ".mp3").write_bytes(b"mp3")
print(json.dumps({"ok": True, "duracao_s": 3.0, "tentativas": 1, "completa": mood != "tropeca", "mp3": True}))
'''


class ProgramTest(TempHome):
    """What the skill asks from explica-voz, and what it does with the answer."""

    def setUp(self):
        super().setUp()
        del os.environ["EXPLICA_AUDIO_MOTOR"]
        os.environ["EXPLICA_AUDIO_MODO"] = "card"
        self.addCleanup(os.environ.pop, "HUMOR", None)
        script = Path(self.tmp.name) / "programa.py"
        script.write_text(FAKE_PROGRAM, encoding="utf-8")
        for patch in (mock.patch.object(ea, "program_command", return_value=[sys.executable, str(script)]),
                      mock.patch.object(ea, "voice_ready", return_value=True)):
            patch.start()
            self.addCleanup(patch.stop)

    def narrate(self, **extra):
        data = {"titulo": "Fluxo de login", "narracao": "O login troca a senha por um token.\n\nDepois ele salva a sessão no banco."}
        stdin = mock.Mock(buffer=io.BytesIO(json.dumps({**data, **extra}).encode()))
        with mock.patch.object(ea.sys, "stdin", stdin):
            return ea.cmd_narrar(mock.Mock(sem_tocar=True))

    def request(self):
        return json.loads((ea.home() / "pedido.json").read_text(encoding="utf-8"))

    def test_the_whole_text_goes_with_the_voice_and_relative_paths(self):
        out = self.narrate()
        request = self.request()
        self.assertEqual(request["modelo"], "modelos/zonos3")
        self.assertRegex(request["saida"], r"^audios/[a-z0-9-]+$")
        self.assertEqual(request["velocidade"], 1.0)
        (line,) = request["falas"]
        self.assertEqual(line["texto"], "O login troca a senha por um token.\n\nDepois ele salva a sessão no banco.")
        thiago = ea.VOICES["thiago"]
        self.assertEqual((line["idioma"], line["voz"], line["tom"], line["controles"]),
                         ("pt", thiago["timbre"], thiago["tom"], thiago["controles"]))
        self.assertTrue(Path(out["audio"]).with_suffix(".mp3").is_file())
        self.assertEqual((out["voz"], out["avisos"], out["duracao"]), ("Thiago", [], "0:03"))

    def test_english_uses_the_english_voice_and_the_chosen_speed(self):
        ea.save_config({**ea.load_config(), "velocidade": 1.2})
        out = self.narrate(idioma="en-US", narracao="The login route checks the token first.")
        request = self.request()
        self.assertEqual((request["falas"][0]["idioma"], request["velocidade"], out["voz"]), ("en", 1.2, "Wyatt"))

    def test_a_stumble_becomes_a_warning(self):
        os.environ["HUMOR"] = "tropeca"
        (warning,) = self.narrate()["avisos"]
        self.assertIn("transcrição", warning)

    def test_problems_come_back_as_a_clear_error(self):
        os.environ["HUMOR"] = "recusa"
        with self.assertRaises(ea.UserError) as caught:
            self.narrate()
        self.assertEqual(str(caught.exception), "a voz não abriu")
        os.environ["HUMOR"] = "quebrado"
        with self.assertRaises(ea.UserError) as caught:
            self.narrate()
        self.assertIn("conversa do motor", caught.exception.dica)

    def test_the_samples_of_the_voices_are_one_recording(self):
        out = ea.cmd_vozes(mock.Mock(nome=None, idioma=None, sem_audio=True))
        texts = [line["texto"] for line in self.request()["falas"]]
        self.assertEqual(len(texts), 2)
        self.assertIn("Eu sou o Thiago.", texts[0])
        self.assertIn("Eu sou a Leonor.", texts[1])
        self.assertTrue(Path(out["audio"]).is_file())

    def test_the_background_check_leaves_nothing_behind(self):
        ea.cmd_setup(mock.Mock(idioma=None, fundo=True, sem_audio=True))
        self.assertEqual(ea.read_json(ea.status_path(), {})["fase"], "pronto")
        self.assertEqual([p.name for p in ea.audio_dir().rglob("*") if p.is_file()], [])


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
        self.assertEqual(found, {"0.6.0"})

    def test_the_program_has_the_version_the_script_asks_for(self):
        source = (ROOT / "motor" / "explica-voz.cpp").read_text(encoding="utf-8")
        self.assertIn(f'VERSION = "{ea.PROGRAM_VERSION}"', source)
        self.assertTrue(ea.RELEASE_URL.endswith(f"/voz-{ea.PROGRAM_VERSION}"))

    def test_docs_do_not_mention_what_was_removed(self):
        files = [ROOT / "README.md", ROOT / "README.pt-BR.md", ROOT / "THIRD_PARTY_NOTICES.md", ROOT / "hooks" / "hooks.json",
                 ROOT / ".github" / "workflows" / "ci.yml", ROOT / ".claude-plugin" / "plugin.json",
                 *(ROOT / "skills" / "explica-audio").rglob("*.md"), SCRIPT]
        for path in files:
            text = path.read_text(encoding="utf-8")
            for gone in ("--quiz", "--curto", "--completo", "/explica-audio config", "--todos", "kitten", "kokoro", "espeak",
                         "beatriz", "130 mb", "430 mb", "supertonic", "onnx", "lameenc", "venv", "numpy", "motor_tts", "pypi", "vozes m3"):
                self.assertFalse(gone in text.lower(), f"{gone} ainda aparece em {path.name}")


class FakeSite:
    """A local HTTP server that stands for Hugging Face and for the project's releases, with Range support."""

    def __init__(self, files: dict[str, bytes], fail_once: set | None = None):
        import http.server
        self.files, self.fail_once, self.requests = files, set(fail_once or ()), []
        site = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                folder, _, name = self.path.rpartition("/")
                known = {f"/{ea.HUB_REPO}/resolve/{ea.HUB_REVISION}/gguf": "hub", "/release": "release"}
                name = f"{known.get(folder)}/{name}"
                site.requests.append((name, self.headers.get("Range")))
                if name not in site.files:
                    self.send_error(404)
                    return
                data = site.files[name]
                start = 0
                if self.headers.get("Range"):
                    start = int(self.headers["Range"].split("=")[1].rstrip("-"))
                    self.send_response(206)
                else:
                    self.send_response(200)
                body = data[start:]
                if name in site.fail_once:          # cut the first answer in half
                    site.fail_once.discard(name)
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
        del os.environ["EXPLICA_AUDIO_MOTOR"]
        self.files = {"release/explica-voz-aqui": b"programa" * 50, "hub/voz.gguf": os.urandom(300_000),
                      "release/som.gguf": os.urandom(9_000), "hub/ajuste.gguf": b"f" * 900}
        listed = {name: (len(data), hashlib.sha256(data).hexdigest()) for name, data in self.files.items()}
        program = listed.pop("release/explica-voz-aqui")
        for patch in (mock.patch.object(ea, "MODEL_FILES", {name.split("/")[1]: (name.split("/")[0], *rest)
                                                            for name, rest in listed.items()}),
                      mock.patch.object(ea, "PROGRAMS", {(sys.platform, ea.processor()): ("explica-voz-aqui", *program)}),
                      mock.patch.object(ea.time, "sleep")):
            patch.start()
            self.addCleanup(patch.stop)

    def site(self, **options) -> FakeSite:
        site = FakeSite(self.files, **options)
        self.addCleanup(site.close)
        for name, value in (("HF_ENDPOINT", site.url), ("EXPLICA_AUDIO_ESPELHO", site.url + "/release")):
            os.environ[name] = value
            self.addCleanup(os.environ.pop, name, None)
        return site

    def test_everything_comes_once(self):
        site = self.site()
        self.assertFalse(ea.voice_ready())
        report = ea.ensure_ready()
        self.assertEqual(report["baixado_mb"], round(sum(map(len, self.files.values())) / 1e6, 1))
        self.assertEqual(sorted(name for name, _ in site.requests), sorted(self.files))
        self.assertEqual((ea.model_dir() / "voz.gguf").read_bytes(), self.files["hub/voz.gguf"])
        self.assertEqual(ea.program_path().read_bytes(), self.files["release/explica-voz-aqui"])
        if sys.platform != "win32":
            self.assertTrue(os.access(ea.program_path(), os.X_OK))
        self.assertTrue(ea.voice_ready())
        site.requests.clear()
        self.assertEqual(ea.ensure_ready(), {})
        self.assertEqual(site.requests, [])

    def test_a_damaged_file_is_downloaded_again(self):
        site = self.site()
        ea.ensure_ready()
        (ea.model_dir() / "voz.gguf").write_bytes(b"pela metade")
        self.assertFalse(ea.voice_ready())
        site.requests.clear()
        ea.ensure_ready()
        self.assertEqual([name for name, _ in site.requests], ["hub/voz.gguf"])
        self.assertTrue(ea.voice_ready())

    def test_an_interrupted_download_resumes(self):
        site = self.site(fail_once={"hub/voz.gguf"})
        ea.ensure_ready()
        self.assertEqual((ea.model_dir() / "voz.gguf").read_bytes(), self.files["hub/voz.gguf"])
        ranges = [r for name, r in site.requests if name == "hub/voz.gguf"]
        self.assertEqual(ranges[0], None)
        self.assertTrue(ranges[1].startswith("bytes="))
        self.assertFalse((ea.model_dir() / "voz.gguf.part").exists())

    def test_a_file_that_is_not_the_expected_one_is_refused(self):
        for changed in (b"f" * 899, b"g" * 900):              # another size, then the same size with other contents
            self.files["hub/ajuste.gguf"] = changed
            self.site()
            with self.assertRaises(ea.UserError):
                ea.ensure_ready()
            self.assertFalse((ea.model_dir() / "ajuste.gguf").exists())
        self.assertFalse((ea.model_dir() / "ajuste.gguf.part").exists())

    def test_missing_file_is_a_clear_error(self):
        del self.files["hub/ajuste.gguf"]
        self.site()
        with self.assertRaises(ea.UserError) as caught:
            ea.ensure_ready()
        self.assertIn("HTTP 404", str(caught.exception))
        self.assertIn("HF_ENDPOINT", caught.exception.dica)
        self.assertEqual(ea.read_json(ea.status_path(), {})["fase"], "erro")

    def test_a_computer_without_a_program_gets_a_way_out(self):
        self.site()
        with mock.patch.object(ea, "PROGRAMS", {}):
            self.assertFalse(ea.voice_ready())
            with self.assertRaises(ea.UserError) as caught:
                ea.ensure_ready()
            self.assertIn("EXPLICA_AUDIO_PROGRAMA", caught.exception.dica)
            own = Path(self.tmp.name) / "meu-explica-voz"
            own.write_bytes(b"x")
            with mock.patch.dict(os.environ, {"EXPLICA_AUDIO_PROGRAMA": str(own)}):
                ea.ensure_ready()
                self.assertTrue(ea.voice_ready())
                self.assertEqual(ea.program_command(), [str(own)])


class RealListTest(unittest.TestCase):
    def test_what_is_downloaded_is_fixed(self):
        self.assertRegex(ea.HUB_REVISION, r"^[0-9a-f]{40}$")
        self.assertEqual(set(ea.PROGRAMS), {("win32", "x64"), ("linux", "x64"), ("darwin", "arm64")})
        for name, size, digest in [*ea.PROGRAMS.values(), *((n, s, d) for n, (_, s, d) in ea.MODEL_FILES.items())]:
            self.assertRegex(digest, r"^[0-9a-f]{64}$", name)
            self.assertGreater(size, 100_000, name)
        self.assertAlmostEqual(sum(size for _, size, _ in ea.MODEL_FILES.values()) / 1e6, 829, delta=1)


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


if __name__ == "__main__":
    unittest.main()
