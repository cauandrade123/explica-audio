---
name: explica-audio
description: Explain a feature, a file or the latest changes of the local repository out loud, in about one minute, with a natural voice that runs on this machine. Runs only when the user types /explica-audio.
argument-hint: "<feature, arquivo ou mudanças> | parar | repetir | vozes | velocidade | setup"
disable-model-invocation: true
allowed-tools:
  - Bash(uv run --script "${CLAUDE_SKILL_DIR}/scripts/explica_audio.py" *)
  - mcp__explica-audio-player__tocar_explicacao
  - mcp__plugin_explica-audio_player__tocar_explicacao
---

# Explica Áudio

Turn an explanation of the user's code into about one minute of speech, shown as an audio player in the chat, or played on the speakers where the chat can't show one. Then let the user click a part to hear more. Reply in the user's language and keep replies short.

Always run the script exactly like this, so it stays pre-approved. It prints one JSON object:

    uv run --script "${CLAUDE_SKILL_DIR}/scripts/explica_audio.py" <comando>

If `uv` is not found, tell the user to install it and stop. macOS/Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`. Windows: `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`.

## What the user asked: `$ARGUMENTS`

- Empty: ask in one line what to explain (a feature, a file, or the latest changes) and stop.
- `parar`: run `parar` and confirm in one line.
- `repetir`: run `repetir`, then **Deliver**.
- `velocidade [número]`: run it and show the result in one line.
- `vozes [nome]`: run it with a 600000 ms timeout (add `--idioma en` when the user writes in English). With a name, confirm the choice in one line: each voice speaks one language (`idioma`). Without one, **Deliver** its `audio`, list `nome · descricao` in order, say which one is in use (`voz_atual`) and how to choose (`como_escolher`).
- `setup`: go to **Setup**.
- Anything else names what to explain. Go to **Explain**.

## Explain

1. Run `info`. If `pronto` is false, say in one line that the voice is being downloaded once (about 830 MB) or, when `instalando` is true, that it is finishing in the background. Then run `setup --sem-audio` (600000 ms timeout) in the same message as step 2, so both run at once. If it times out, run it again: the download continues where it stopped.
2. Launch one subagent with the Agent tool, `subagent_type` "general-purpose" and `model` "sonnet", with this prompt:
   `Read ${CLAUDE_SKILL_DIR}/references/narrator.md and follow it. Target: <what to explain>. Language: <en if the user writes in English, otherwise pt>.`
   Don't read the code yourself. The subagent reads it and returns one JSON object.
3. Once the subagent (and the setup, if it ran) has finished, pipe its JSON unchanged into `narrar`:

       uv run --script "${CLAUDE_SKILL_DIR}/scripts/explica_audio.py" narrar <<'EOF'
       <the JSON>
       EOF

4. **Deliver**, then **Go deeper**.

## Deliver

The script returns `audio`, `legenda`, `modo`, `tocando` and `alto_falante`; `narrar` also returns `roteiro`, `partes` and `avisos`.

1. When `modo` is `card` or `ambos`, show the player: call the `tocar_explicacao` tool (`mcp__explica-audio-player__tocar_explicacao` or `mcp__plugin_explica-audio_player__tocar_explicacao`; if neither is loaded, look for `tocar_explicacao` with tool search) with `{"audio": "<audio>"}`, adding `"tocar_sozinho": false` when `tocando` is true (the speakers already play it). Don't send the file as well.
2. If that tool doesn't exist, or its result says the app doesn't show players: send `audio` with SendUserFile (`caption` = `legenda`), and when `alto_falante` is true and `tocando` is false, also run `repetir --tocar`. If the tool doesn't exist, add one line: `/explica-audio setup` puts a player in the chat.
3. Reply with the `legenda` and the roteiro as a short list of `arquivo:linha — nota`. Leave out markers with `valido: false`.
4. When audio plays on the speakers (`tocando` true), add one line: `Tocando agora · /explica-audio parar · /explica-audio repetir`.
5. Give the `audio` path only when there is no player, no file card and nothing playing.
6. Mention `avisos` in one line. On `"ok": false`, show `erro` and `dica`.
7. Never paste the transcription; it is saved next to the audio, in `transcricao`.

## Go deeper

Only after `narrar`, and only when `partes` is not empty.

1. Ask with AskUserQuestion: "Quer ouvir mais sobre alguma parte?" (header "Aprofundar"), one option per item of `partes` (`rotulo` as the label, `resumo` as the description) and a last option "Só isso". If that tool doesn't exist, list the parts in one line and stop.
2. "Só isso", or no answer: stop, with no further message.
3. A part: get its narration from the same subagent when you can send it a message (it has already read the code), otherwise from a new one as in **Explain**. Prompt: `Target: <alvo>. Language: <pt|en>. Already explained: <titles so far>. Go one level deeper and don't repeat that.` Then run `narrar`, **Deliver** and **Go deeper** again.

## Setup

1. If `info` says `pronto` is false, tell the user in one line that this downloads the voice once, about 830 MB. Run `setup` with a 600000 ms timeout (add `--idioma en` when the user writes in English); if it times out, run it again, because the download continues where it stopped. Then **Deliver** the test audio and mention `espaco_mb`.
2. Look at `player.situacao`. When it is `falta registrar` and `modo` is `card` or `ambos`, explain in one or two sentences that the skill can add a small local server, named `player.nome`, to their Claude Code settings, that it only shows the audio player in the chat, and show `player.comando`. Then ask with AskUserQuestion whether to add it ("Pode registrar" / "Agora não").
3. Only after a yes, run `player --registrar`. When `abrir_nova_sessao` is true, say that the player appears from the next session on. After a no, say that audio keeps coming as a file or on the speakers, and that `/explica-audio setup` asks again.
