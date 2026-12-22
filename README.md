# Explica Áudio 🎧

**Your code, explained out loud, in one minute.** Type `/explica-audio the login flow` in Claude Code and a natural voice walks you through it, in a player right inside the chat: what it is, the path the data takes and what to be careful with. Want more on one part? Just click it.

[Leia em português 🇧🇷](README.pt-BR.md)

> 🎬 60-second demo: coming soon.

- **Understand code you didn't write**: what the AI just generated, a teammate's feature, a repo you just joined.
- **A natural voice that runs on your machine**: no API key and no cloud speech service; it works offline after the first run.
- **One minute at a time**: the main idea first, then you click the parts you want to go deeper on.
- **Light on context**: a subagent reads the code, and your conversation only gets a short summary.
- **Made for Brazilian Portuguese**, with a pronunciation list for dev jargon. English works too.

## Install

You need [uv](https://docs.astral.sh/uv/), which installs the voice engine for you (and Python, if you don't have 3.10 to 3.13):

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Then install the skill and set up the voice:

```bash
npx skills add cauandrade123/explica-audio
```

```text
/explica-audio setup
```

`setup` downloads the voice once (about 430 MB) and asks whether it may register the player in your Claude Code. The player is a small local server whose only job is to show the audio in the chat. It appears from the next session on. Everything lives in `~/.explica-audio`, with no PyTorch.

<details>
<summary>Other ways to install</summary>

- **Claude Code plugin**: `/plugin marketplace add cauandrade123/explica-audio`, then `/plugin install explica-audio@explica-audio`. It brings the player and downloads the voice in the background, about 430 MB, the first time a session starts (the `EXPLICA_AUDIO_SEM_PREPARO=1` variable turns that off). The command may show up as `/explica-audio:explica-audio`. Some versions of the app are reported not to show players that come from plugins; if that happens to you, use skills.sh.
- **By hand**: copy `skills/explica-audio` into `~/.claude/skills/` and run `/explica-audio setup`.

</details>

## Use

```text
/explica-audio the checkout flow
/explica-audio src/services/payment.ts
/explica-audio changes
/explica-audio fluxo de login             (Portuguese narration)
```

| Command | What it does |
| --- | --- |
| `/explica-audio <what>` | Explains a feature or flow, a file or function, or your latest changes, in about one minute. Then it offers 2 or 3 parts to go deeper on. |
| `/explica-audio parar` | Stops the audio on the speakers. |
| `/explica-audio repetir` | Shows the last explanation again. |
| `/explica-audio vozes` | Plays a sample of the ten voices. Choose with `/explica-audio vozes M3`. |
| `/explica-audio velocidade 0.9` | Changes how fast it speaks (0.7 to 2; the default is 1). |
| `/explica-audio setup` | Installs or repairs the voice and the player. |

## Where you hear it

| Where Claude Code runs | What you get |
| --- | --- |
| Code tab of the Claude desktop app, with the player registered | A player in the chat itself: play, pause, a time bar and speed. The app may ask once for permission to show it. |
| Desktop app or web, without the player | A card with the audio file |
| Terminal, VS Code, JetBrains | The audio plays on your speakers (`parar` and `repetir` control it) |

Detection is automatic. To set it by hand, use the `EXPLICA_AUDIO_MODO` environment variable: `card` (player), `tocar` (speakers) or `ambos` (both).

## How it works

1. You run `/explica-audio <target>`.
2. A Sonnet subagent reads only the code it needs and writes a one-minute narration for the ear: what it is, the path the data takes and the main pitfall. It also returns `file:line` markers and the parts you can go deeper on.
3. `explica_audio.py` strips code, URLs and anything that looks like a secret, fixes how dev jargon is pronounced and runs the voice model on your CPU.
4. Every marker is checked against your files, and markers that don't match are dropped.
5. The voice speaks several sentences at a time, so the intonation comes out natural, and several parts at once, so you wait less. The pauses that it would drag out are shortened.
6. You get the in-chat player or the speakers, with the markers on screen.

## Privacy and safety

- The voice runs **locally**. No text is sent to a speech service.
- Claude reads your code the same way it always does in Claude Code.
- The narrator never opens `.env` files, keys or anything git ignores, and never says secret values. The script also redacts anything that looks like a credential before speaking.
- Audio and transcripts stay in `~/.explica-audio/audios` and are deleted after 7 days.

## The voice

It is [Supertonic 3](https://huggingface.co/Supertone/supertonic-3), by Supertone, running on your CPU. We picked it by ear, in blind tests in Portuguese against smaller local voices, because it sounded the most natural. That is why the first run is big: 400 MB for the voice and about 30 MB of libraries. If you have no Python 3.10 to 3.13, uv downloads one too (~25 MB). Installed, it takes about 490 MB on Windows.

There are ten voices, `F1` to `F5` (women) and `M1` to `M5` (men), and all of them speak Portuguese and English. The default is `F2`.

The voice has its own license, [OpenRAIL-M](https://huggingface.co/Supertone/supertonic-3/blob/main/LICENSE). It is free to use, also at work, but not to deceive, impersonate or harm anyone. If you publish one of the recordings, say that the voice is AI-generated.

The jargon pronunciation list lives in `skills/explica-audio/scripts/lexico_pt_br.json`; add your own words in `~/.explica-audio/lexico.json`.

## Troubleshooting

- **The voice won't download**: it comes from huggingface.co, and some company networks block that site. You can point `HF_ENDPOINT` at a Hugging Face mirror. If the connection drops, the next `setup` resumes the download.
- **The player doesn't show up**: open a new session after `setup` and check in `/mcp` that the `explica-audio-player` server is connected (with the plugin, it is called `player`). Its log is `~/.explica-audio/player-mcp.log`.
- **How did the background install go?**: `~/.explica-audio/instalacao.json` has the phase, the timings and the last error.
- **No sound on Linux**: install a player such as `pulseaudio-utils`, `pipewire` or `alsa-utils` (`paplay`, `pw-play` or `aplay`).
- **A word sounds wrong in Portuguese**: write how it should sound in `~/.explica-audio/lexico.json`, for example `{"nginx": "êndjin éks"}`.
- **Start over**: delete `~/.explica-audio/venv` and run `/explica-audio setup`.
- **Uninstall**: run `claude mcp remove --scope user explica-audio-player` and delete `~/.explica-audio` and the skill folder.

## Roadmap

- Start talking while the rest is still being generated (streaming)
- Pause and resume on the speakers
- More languages

## Contributing

```bash
uv run --with numpy python -m unittest discover -s tests -v
```

The tests use a fake voice engine, so they need no model, network or speakers. The player tests open the player page in headless Chrome when Playwright is installed. CI runs them on Linux, macOS and Windows, plus a smoke test with the real voice.

## License

MIT. The voice and the libraries keep their own licenses; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
