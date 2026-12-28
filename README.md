<a href="https://cauandrade123.github.io/explica-audio/en.html"><img src="assets/banner-en.png" alt="Explica Áudio: your code, explained out loud in one minute. A skill for Claude Code." width="100%"></a>

# Explica Áudio

**[▶ Hear an example](https://cauandrade123.github.io/explica-audio/en.html)** · [Install](#install) · [Leia em português](README.pt-BR.md)

[![CI](https://github.com/cauandrade123/explica-audio/actions/workflows/ci.yml/badge.svg)](https://github.com/cauandrade123/explica-audio/actions/workflows/ci.yml) [![MIT license](https://img.shields.io/badge/license-MIT-2238d6)](LICENSE)

**Your code, explained out loud, in one minute.** Type `/explica-audio the login flow` in Claude Code and a natural voice walks you through it, in a player right inside the chat: what it is, the path the data takes and what to be careful with. Want more on one part? Just click it.

Here the skill explains its own code:

https://github.com/user-attachments/assets/857358a5-4b6a-46c1-93f6-411f7e65f617

🇧🇷 **Em português**, com a voz brasileira ([leia o resto em português](README.pt-BR.md)):

https://github.com/user-attachments/assets/c005c00e-f79f-4959-b47d-7b5a39aa4912

- **Understand code you didn't write**: what the AI just generated, a teammate's feature, a repo you just joined.
- **A natural voice that runs on your machine**: no API key and no cloud speech service; it works offline after the first run.
- **One minute at a time**: the main idea first, then you click the parts you want to go deeper on.
- **Light on context**: a subagent reads the code, and your conversation only gets a short summary.
- **Made for Brazilian Portuguese**, and it says the English jargon right in the middle of it. English works too.

## Install

You need [uv](https://docs.astral.sh/uv/), which runs the skill (and downloads Python, if you don't have it), and one of these computers:

- Windows or Linux, with a processor from 2013 or later (with AVX2)
- A Mac with Apple silicon and macOS 13 or later

If you don't have uv yet:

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

`setup` downloads the voice once (about 830 MB) and asks whether it may register the player in your Claude Code. The player is a small local server whose only job is to show the audio in the chat. It appears from the next session on. Everything lives in `~/.explica-audio`, with no PyTorch and no graphics card.

<details>
<summary>Other ways to install</summary>

- **Claude Code plugin**: `/plugin marketplace add cauandrade123/explica-audio`, then `/plugin install explica-audio@explica-audio`. It brings the player and downloads the voice in the background, about 830 MB, the first time a session starts (the `EXPLICA_AUDIO_SEM_PREPARO=1` variable turns that off). The command may show up as `/explica-audio:explica-audio`. Some versions of the app are reported not to show players that come from plugins; if that happens to you, use skills.sh.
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
| `/explica-audio vozes` | Plays a sample of each voice. Choose with `/explica-audio vozes Savannah`. |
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
3. `explica_audio.py` strips code, URLs and anything that looks like a secret, and hands the text to the voice, which runs on your CPU.
4. Every marker is checked against your files, and markers that don't match are dropped.
5. The voice speaks the whole text in one go, so the intonation comes out natural, and the sound is put together while it is still speaking, so you wait less. The model itself tells which word it is reading, and the program checks that it is still the same voice: a take that skips a stretch, gets stuck or changes voice halfway is redone on its own. Long pauses are shortened.
6. You get the in-chat player or the speakers, with the markers on screen.

## Privacy and safety

- The voice runs **locally**. No text is sent to a speech service.
- Claude reads your code the same way it always does in Claude Code.
- The narrator never opens `.env` files, keys or anything git ignores, and never says secret values. The script also redacts anything that looks like a credential before speaking.
- Audio and transcripts stay in `~/.explica-audio/audios` and are deleted after 7 days.

## The voice

It is [ZONOS3-Mini](https://huggingface.co/Zyphra/ZONOS3-Mini), by Zyphra, running on your CPU. We picked it by ear, comparing several local voices in Portuguese, because it was the one that sounded most like a person talking. That is why the first run is big: about 830 MB. After that, 1 minute of audio is ready in about 12 seconds (measured on a Ryzen 7 5700G, without the graphics card).

There are two voices per language: Thiago and Leonor in Portuguese, Wyatt and Savannah in English. The defaults are Thiago and Wyatt. All of them are AI-generated; if you publish one of the recordings, say so.

What makes the voice speak is `explica-voz`, a small program written for this project, with nothing else to install. Its source is in [`motor/`](motor), and the skill checks the fingerprint (SHA-256) of everything it downloads before using it.

The voice already says most dev jargon right, even in Portuguese. The few terms it gets wrong are in `skills/explica-audio/scripts/lexico_pt_br.json`; add your own in `~/.explica-audio/lexico.json`.

## Troubleshooting

- **The voice won't download**: it comes from huggingface.co and github.com, and some company networks block those sites. You can point `HF_ENDPOINT` and `EXPLICA_AUDIO_ESPELHO` at mirrors. If the connection drops, the next `setup` resumes the download.
- **Your antivirus doesn't like `explica-voz`**: it is new and has no paid signature, so some antivirus programs are wary of it. Allow the file, or build your own with the instructions in [`motor/`](motor).
- **The player doesn't show up**: open a new session after `setup` and check in `/mcp` that the `explica-audio-player` server is connected (with the plugin, it is called `player`). Its log is `~/.explica-audio/player-mcp.log`.
- **How did the background install go?**: `~/.explica-audio/instalacao.json` has the phase, the timings and the last error.
- **No sound on Linux**: install a player such as `pulseaudio-utils`, `pipewire` or `alsa-utils` (`paplay`, `pw-play` or `aplay`).
- **A word sounds wrong in Portuguese**: write how it should sound in `~/.explica-audio/lexico.json`, for example `{"nginx": "êndjin éks"}`.
- **Start over**: delete `~/.explica-audio/programa` and `~/.explica-audio/modelos` and run `/explica-audio setup`.
- **Uninstall**: run `claude mcp remove --scope user explica-audio-player` and delete `~/.explica-audio` and the skill folder.

## Roadmap

- Start talking while the rest is still being generated (streaming)
- Pause and resume on the speakers
- More languages

## Contributing

```bash
uv run python -m unittest discover -s tests -v
```

The tests use a fake voice engine, so they need no model, network or speakers. The player tests open the player page in headless Chrome when Playwright is installed. CI runs them on Linux and Windows at every change. Once a week it runs them on a Mac too, installs the skill on the three systems and speaks with the real voice. To work on the voice program, see [`motor/`](motor).

## License

MIT. The voice and its libraries keep their own licenses; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

An independent project, not affiliated with Anthropic. Claude and Claude Code are trademarks of Anthropic.
