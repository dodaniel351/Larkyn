# Larkyn

A privacy-first, system-wide **voice-to-writing** assistant for Windows 11. Hold a
hotkey, talk, let go: Larkyn writes down what you said with Whisper, cleans it up with
a local language model (**`gemma4:e2b-it-qat`** via Ollama), and pastes it into the app
you're in. It takes out the filler words and fixes the grammar, or gives you your exact
words if you prefer.

Everything runs on your machine, without telemetry or analytics. Your words only leave it
if you choose a [cloud AI](#cloud-ai-optional) for the cleanup.

![The voice line under a note, and the panel by the clock](docs/screenshot.png)

## Features

- **Works in every app.** Outlook, Teams, Word, VS Code, browsers: anywhere you can
  type. Hold the hotkey while you talk, or press it once to start and again to stop.
  Two keys such as Ctrl+Alt are enough.
- **Shows where the words will go.** A line along the bottom of the window moves with
  your voice. The tag beside it shows the time and the writing style. Esc cancels.
- **Lets you change your mind.** After pasting, the tag offers "Undo" and "Use my exact
  words" until you type on.
- **Keeps your words safe.** If the AI is off, too slow, or answers you instead of
  cleaning up, you get your exact words, and every dictation is saved before it is
  pasted. If you switch to another app meanwhile, the text is copied and not typed
  into the wrong window.
- **Writing styles that match the app.** An email in Outlook or Gmail, a chat message in
  Teams or Slack, general text everywhere else. Or choose one yourself: Technical,
  Meeting Notes, Executive Summary, Clinical, IT Operations, or a style of your own.
- **A cloud AI you already pay for, if you like.** ChatGPT, Claude, Gemini or Grok can do
  the cleanup instead of the AI on your PC.
- **Your own words.** Names, products and abbreviations are spelled your way, also when
  Whisper mishears them.
- **Spoken commands.** "New paragraph", "new line", "bullet point", "heading …",
  "scratch that".
- **A panel by the clock.** Click the tray icon for your last dictations (paste again,
  copy, exact words), the writing style and the microphone. Everything else is one click
  further: all dictations with full-text search, words, styles and settings.
- **Fast.** On a GeForce RTX 5080, a 17-second dictation is cleaned up and pasted about
  0.7 seconds after you let go, or 0.3 seconds for your exact words. The AI model stays
  in memory while Larkyn runs, so the first dictation after a break is just as quick.
  Without an NVIDIA card everything still works, but slower.

## Install (end users)

First-time setup takes about 10 minutes, most of it downloads. Larkyn needs one
companion program — **Ollama** — which runs the AI model locally on your PC. (You can skip
steps 1 and 2 if you only want your exact words, or a [cloud AI](#cloud-ai-optional), which
isn't private.)

**Step 1 — Install Ollama.** Download it from
[ollama.com/download](https://ollama.com/download) (Download for Windows) and run
`OllamaSetup.exe`. It runs quietly in the background afterwards — nothing to configure.

**Step 2 — Download the AI model** (one time, ~4.3 GB). Open PowerShell
(Windows key → type `powershell` → Enter) and run:

```powershell
ollama pull gemma4:e2b-it-qat
```

Confirm with `ollama list` — you should see `gemma4:e2b-it-qat` listed.

**Step 3 — Install Larkyn.**
**[⬇ Download the latest installer from Releases](https://github.com/dodaniel351/Larkyn/releases/latest)**
(`LarkynSetup.exe`, ~1.3 GB — bundles the full runtime and CUDA libraries so it
works offline). Run it and follow the wizard — no admin rights needed. If Windows
SmartScreen warns (the installer isn't code-signed yet), click **More info → Run anyway**.

**Step 4 — Dictate.** Launch Larkyn from the Start menu. Its icon sits by the clock,
perhaps behind the **^** arrow. The first start downloads the speech model (~1.6 GB, one
time). Then click into any text box, **hold `Ctrl+Alt+Space`, talk, let go**, and the text
appears at your cursor.

Click the icon and choose **Words and settings** to pick another hotkey. The window that
opens also has the page **AI cleanup**, where **Test it** checks the AI.

## Who cleans up

The **AI cleanup** page (also in the menu of the tray icon) has one choice to make, and then
shows only what belongs to it. A line below the choice always says what is in use.

- **On this PC:** private and fastest. It needs Ollama and the model from the steps above.
- **In the cloud:** an AI you already pay for. You connect it once, and from then on it cleans
  up what you dictate.
- **Off:** you get your exact words. That's the same as the writing style "My exact words".

Under **More options** you can choose something else for single writing styles, for example
your exact words for chat messages.

## Cloud AI (optional)

A cloud AI often writes better than the one on your PC, but takes a second or two longer.

> ⚠️ **A cloud AI isn't private.** With the AI on your PC, nothing you dictate leaves it. A
> cloud AI gets the text of your dictations and your list of words. The company can store them
> and, depending on the company and your account, may use them to train its AI. Don't use it
> for anything confidential.

How you connect it depends on what each company allows:

| AI | What you need | How it's used |
|---|---|---|
| **ChatGPT** | Plus or Pro | You sign in with ChatGPT, and it counts towards your plan. OpenAI [offers this](https://developers.openai.com/siwc/token-sharing-open-source) for open-source apps that run on your own PC. |
| **Grok** | A paid Grok plan and [Grok Build](https://docs.grok.com/build/overview) 2 or later | It counts towards your plan. xAI's own program does the work, which xAI offers for use in other apps. |
| **Claude** | An API key | Anthropic [doesn't let other apps](https://code.claude.com/docs/en/legal-and-compliance) use a Claude plan directly. But Max, Ultra and Team include [API credits](https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers) every month, and those work here. |
| **Gemini** | An API key | Google lets [only a few apps](https://aistudio.google.com/docs/google-ai-plan-in-other-apps) use a Gemini plan directly. But Google AI Pro and Ultra include [API credits](https://aistudio.google.com/learn/claim-google-ai-plan-credits-in-ai-studio) every month, and those work here. |

- **What is sent:** the text of a dictation, your list of words, and the instructions for the
  writing style. Never the recording, and nothing at all for the styles you keep on your PC
  under **More options**.
- **Not for patient details.** None of these plans comes with an agreement that covers them
  (a BAA), so Clinical Documentation always stays on your PC. Keep patient details out of
  the styles that use a cloud AI.
- **If it can't help**, because you're offline or have used up your plan, you get your exact
  words, and the tag offers your PC's AI instead.
- **API keys are billed by use** once the credits are gone. A Gemini key without credits or
  billing is free, but then Google may read what you send and use it to improve its products.
- **Sign-ins and keys** are encrypted for your Windows account, in
  `%APPDATA%\Larkyn\accounts.dat`. Grok Build keeps its own in `%APPDATA%\Larkyn\grok`.
  Signing out on the AI cleanup page deletes them.

## Run from source (developers)

```powershell
git clone https://github.com/dodaniel351/Larkyn.git
cd Larkyn
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -r requirements-gpu.txt   # NVIDIA GPUs
.\.venv\Scripts\python.exe run.py        # or double-click run-larkyn.bat
```

Requires Python 3.10+ on Windows 11.

> ⚠️ Use the venv interpreter explicitly. A bare `python run.py` with another
> Python first on PATH will fail with `ModuleNotFoundError: No module named 'PySide6'`.

## Build the installer

```powershell
.\.venv\Scripts\python.exe scripts\process_logo.py       # regenerate icon from assets\logo.png (optional)
.\.venv\Scripts\pyinstaller.exe larkyn.spec --noconfirm  # dist\Larkyn\
ISCC.exe installer\larkyn.iss                            # dist\installer\LarkynSetup.exe
```

## Configuration

Config and data live in `%APPDATA%\Larkyn\` (`config.json`, `history.db`,
`larkyn.log`, `accounts.dat`). Everything is editable in the app, on the pages **AI cleanup**
and **Settings**; changes apply live. Default configuration of the AI on your PC (`llm`):

```json
{
  "provider": "ollama",
  "endpoint": "http://localhost:11434/v1",
  "model": "gemma4:e2b-it-qat",
  "temperature": 0.2,
  "top_p": 0.9,
  "max_tokens": 4096,
  "timeout_s": 30,
  "think": false,
  "keep_loaded": "always",
  "start_ollama": true
}
```

- `timeout_s`: how long to wait for the AI before your exact words are used. If the model
  is still loading, that's 5 seconds at most.
- `keep_loaded`: `always` keeps the model in graphics memory (about 1.8 GB) while Larkyn
  runs. `30m` or `5m` frees it after a break; loading it again takes about 4 seconds.
- `start_ollama`: start Ollama when it's needed and isn't running.

Who cleans up is in `ai`: `this_pc`, `chatgpt`, `claude`, `gemini` or `grok`. Writing styles
that differ from that are in `style_ai`, for example `{"email": "this_pc", "chat": "exact"}`.

Switching to another model or server needs no code edits. If the file is damaged, Larkyn
keeps a copy beside it and tells you.

## Architecture

Modular, swappable plugins behind abstract interfaces (`larkyn/core/interfaces.py`),
wired by an `Orchestrator` that runs the pipeline off the UI thread:

| Component | Module | Backend |
|---|---|---|
| Audio capture | `larkyn/audio/capture.py` | sounddevice |
| Speech-to-text | `larkyn/stt/faster_whisper_engine.py` | faster-whisper |
| Prompt engine | `larkyn/prompt/` | styles + vocabulary + spoken commands + check of the result |
| LLM rewrite | `larkyn/llm/` | Ollama native / OpenAI-compatible, or ChatGPT, Claude, Gemini, Grok |
| Sign-ins and keys | `larkyn/accounts.py` | Windows data protection (DPAPI) |
| Output | `larkyn/output/sink.py` | clipboard / auto-paste / draft |
| History | `larkyn/history/store.py` | SQLite + FTS5 |
| Desktop | `larkyn/win.py`, `larkyn/hotkey.py` | Windows API, pynput |
| UI | `larkyn/ui/` | PySide6 + Fluent widgets, Figtree typeface |

## Troubleshooting

Larkyn logs what it does, but never what you say, to `%APPDATA%\Larkyn\larkyn.log`.
After a start it should contain `Listening for the hotkey`, and after a dictation one line
like this:

```
Dictation pasted: 7.7 s of speech, 24 words | recognition 0.25 s, cleanup 0.31 s, output 0.04 s
```

- **Nothing happens when you press the hotkey:** another app may have taken it. Choose
  other keys in Settings, or start a dictation from the tray icon's menu.
- **It's slow:** Settings shows whether speech recognition runs on the graphics card. On
  the processor, choose the small model.
- **"Cleanup is off":** Ollama isn't running. The tag offers to start it.
- **"The AI is still loading":** normal right after a start. After an update of Ollama or
  the graphics driver it can take up to a minute, once. You get your exact words in the
  meantime, and **Try again** cleans them up.
- **"Usage limit reached":** your plan or credits for that cloud AI are used up for now.
  **Manage usage** shows when they come back.
- **"Grok Build is too old":** Larkyn needs version 2 or later. Install it from
  [xAI's page](https://docs.grok.com/build/overview), then sign in again on the AI cleanup
  page.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest
```

## Trademarks

Larkyn is an independent project. It isn't affiliated with or endorsed by OpenAI, Anthropic,
Google or xAI. ChatGPT and its logo are trademarks of OpenAI; the logo files in `assets/`
aren't covered by the MIT License.
