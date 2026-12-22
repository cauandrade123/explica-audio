# Explica Áudio 🎧

**Seu código explicado em voz alta, em 1 minuto.** Digite `/explica-audio fluxo de login` no Claude Code e uma voz natural te conduz pelo código, num player dentro da própria conversa: o que é, o caminho que os dados fazem e onde tomar cuidado. Quer saber mais de uma parte? É só clicar nela.

[Read in English 🇺🇸](README.md)

> 🎬 Demo de 60 segundos: em breve.

- **Entenda código que você não escreveu**: o que a IA acabou de gerar, a feature de um colega, o repositório onde você acabou de chegar.
- **Voz natural rodando na sua máquina**: sem chave de API e sem serviço de voz na nuvem. Depois da primeira vez, funciona offline.
- **Um minuto por vez**: primeiro a ideia principal, depois você clica nas partes que quer aprofundar.
- **Leve no contexto**: um subagente lê o código, e a sua conversa recebe só um resumo curto.
- **Feita para o português do Brasil**, com uma lista de pronúncia para o jargão de dev. Em inglês também funciona.

## Instalação

Você precisa do [uv](https://docs.astral.sh/uv/), que instala o motor de voz para você (e o Python, se você não tiver um entre 3.10 e 3.13):

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Depois instale a skill e prepare a voz:

```bash
npx skills add cauandrade123/explica-audio
```

```text
/explica-audio setup
```

O `setup` baixa a voz uma única vez (uns 430 MB) e pergunta se pode registrar o player no seu Claude Code. O player é um servidor local pequeno que só serve para mostrar o áudio na conversa. Ele aparece a partir da próxima sessão. Tudo fica em `~/.explica-audio`, sem PyTorch.

<details>
<summary>Outros jeitos de instalar</summary>

- **Plugin do Claude Code**: `/plugin marketplace add cauandrade123/explica-audio` e depois `/plugin install explica-audio@explica-audio`. Já traz o player e baixa a voz em segundo plano, uns 430 MB, na primeira sessão que você abrir (a variável `EXPLICA_AUDIO_SEM_PREPARO=1` desliga isso). O comando pode aparecer como `/explica-audio:explica-audio`. Há relatos de versões do app que não mostram players de plugins; se acontecer com você, use o skills.sh.
- **Na mão**: copie `skills/explica-audio` para `~/.claude/skills/` e rode `/explica-audio setup`.

</details>

## Como usar

```text
/explica-audio fluxo de login
/explica-audio src/services/pagamento.ts
/explica-audio mudanças
/explica-audio the checkout flow          (narração em inglês)
```

| Comando | O que faz |
| --- | --- |
| `/explica-audio <o quê>` | Explica uma feature ou fluxo, um arquivo ou função, ou as suas mudanças mais recentes, em cerca de 1 minuto. Depois oferece 2 ou 3 partes para aprofundar. |
| `/explica-audio parar` | Para o áudio nos alto-falantes. |
| `/explica-audio repetir` | Mostra a última explicação de novo. |
| `/explica-audio vozes` | Toca uma amostra das dez vozes. Escolha com `/explica-audio vozes M3`. |
| `/explica-audio velocidade 0.9` | Muda a velocidade da fala (0.7 a 2; o padrão é 1). |
| `/explica-audio setup` | Instala ou conserta a voz e o player. |

## Onde você ouve

| Onde o Claude Code roda | O que aparece |
| --- | --- |
| Aba Code do app desktop do Claude, com o player registrado | Um player na própria conversa: play, pausa, barra de tempo e velocidade. Na primeira vez o app pode pedir permissão para mostrar o player. |
| App desktop ou web, sem o player | Um card com o arquivo de áudio |
| Terminal, VS Code, JetBrains | O áudio toca nos alto-falantes (`parar` e `repetir` controlam) |

A detecção é automática. Para mudar na mão, use a variável de ambiente `EXPLICA_AUDIO_MODO`: `card` (player), `tocar` (alto-falantes) ou `ambos`.

## Como funciona

1. Você roda `/explica-audio <alvo>`.
2. Um subagente Sonnet lê só o código necessário e escreve uma narração de 1 minuto para ser ouvida: o que é, o caminho dos dados e o cuidado principal. Junto vêm os marcos `arquivo:linha` e as partes que dá para aprofundar.
3. O `explica_audio.py` tira código, links e qualquer coisa parecida com segredo, ajusta a pronúncia do jargão e roda o modelo de voz na sua CPU.
4. Cada marco é conferido nos seus arquivos, e os que não batem são descartados.
5. A voz fala várias frases de uma vez, para a entonação sair natural, e várias partes ao mesmo tempo, para você esperar menos. As pausas que ela esticaria são encurtadas.
6. Você recebe o player na conversa ou o som nos alto-falantes, com os marcos na tela.

## Privacidade e segurança

- A voz roda **localmente**. Nenhum texto vai para um serviço de voz.
- O Claude lê o seu código do mesmo jeito que sempre lê no Claude Code.
- O narrador nunca abre `.env`, chaves ou arquivos ignorados pelo git, e nunca fala valores secretos. O script ainda apaga da fala qualquer coisa com cara de credencial.
- Áudios e transcrições ficam em `~/.explica-audio/audios` e são apagados depois de 7 dias.

## A voz

É o [Supertonic 3](https://huggingface.co/Supertone/supertonic-3), da Supertone, rodando na sua CPU. Escolhemos de ouvido, em testes às cegas em português contra vozes locais menores, porque foi a que soou mais natural. É por isso que a primeira vez é pesada: 400 MB da voz e uns 30 MB de bibliotecas. Se você não tiver um Python entre 3.10 e 3.13, o uv baixa um também (~25 MB). Instalado, ocupa uns 490 MB no Windows.

São dez vozes, `F1` a `F5` (femininas) e `M1` a `M5` (masculinas), e todas falam português e inglês. A padrão é a `F2`.

A voz tem licença própria, a [OpenRAIL-M](https://huggingface.co/Supertone/supertonic-3/blob/main/LICENSE). O uso é livre, inclusive no trabalho, mas não para enganar, se passar por alguém ou prejudicar pessoas. Se você publicar um dos áudios, avise que a voz é gerada por IA.

A lista de pronúncia do jargão fica em `skills/explica-audio/scripts/lexico_pt_br.json`; adicione palavras suas em `~/.explica-audio/lexico.json`.

## Problemas comuns

- **A voz não baixa**: ela vem do huggingface.co, e algumas redes de empresa bloqueiam esse site. Dá para usar um espelho do Hugging Face com a variável `HF_ENDPOINT`. Se a conexão cair, o próximo `setup` continua o download de onde parou.
- **O player não aparece**: abra uma sessão nova depois do `setup` e confira em `/mcp` se o servidor `explica-audio-player` está conectado (no plugin, o nome é `player`). O log fica em `~/.explica-audio/player-mcp.log`.
- **Ver como foi a instalação em segundo plano**: `~/.explica-audio/instalacao.json` mostra a fase, os tempos e o último erro.
- **Sem som no Linux**: instale um player como `pulseaudio-utils`, `pipewire` ou `alsa-utils` (`paplay`, `pw-play` ou `aplay`).
- **Uma palavra sai errada**: escreva como ela deve soar em `~/.explica-audio/lexico.json`, por exemplo `{"nginx": "êndjin éks"}`.
- **Começar do zero**: apague `~/.explica-audio/venv` e rode `/explica-audio setup`.
- **Desinstalar**: rode `claude mcp remove --scope user explica-audio-player` e apague `~/.explica-audio` e a pasta da skill.

## Próximos passos

- Começar a falar enquanto o resto ainda está sendo gerado (streaming)
- Pausar e retomar nos alto-falantes
- Outros idiomas

## Como contribuir

```bash
uv run --with numpy python -m unittest discover -s tests -v
```

Os testes usam um motor de voz falso, então não precisam de modelo, internet nem alto-falante. Os testes do player abrem a página do player no Chrome sem janela, quando o Playwright está instalado. O CI roda os testes no Linux, macOS e Windows, mais um teste rápido com a voz de verdade.

## Licença

MIT. A voz e as bibliotecas mantêm as próprias licenças; veja [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Feito no Brasil por [Cauã](https://github.com/cauandrade123).
