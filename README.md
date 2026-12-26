# Larkyn

A privacy-first, system-wide **voice-to-writing** assistant for Windows 11. Hold a
hotkey, talk, let go: Larkyn writes down what you said with Whisper, cleans it up with
a local language model (**`gemma4:e2b-it-qat`** via Ollama), and pastes it into the app
you're in. It takes out the filler words and fixes the grammar, or gives you your exact
words if you prefer.

Everything runs on your machine. No telemetry, no analytics, no data leaves the box.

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
  (Settings can change that.) Without an NVIDIA card everything still works, but slower.

## Install (end users)

First-time setup takes about 10 minutes, most of it downloads. Larkyn needs one
companion program — **Ollama** — which runs the AI model locally on your PC.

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

Click the icon and choose **Words and settings** to pick another hotkey or to check the
AI with **Test it**.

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
`larkyn.log`). Everything is editable from the in-app **Settings** page; changes
apply live. Default model configuration:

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

Switching to another model or server is a Settings change — no code edits. If the file is
damaged, Larkyn keeps a copy beside it and tells you.

## Architecture

Modular, swappable plugins behind abstract interfaces (`larkyn/core/interfaces.py`),
wired by an `Orchestrator` that runs the pipeline off the UI thread:

| Component | Module | Backend |
|---|---|---|
| Audio capture | `larkyn/audio/capture.py` | sounddevice |
| Speech-to-text | `larkyn/stt/faster_whisper_engine.py` | faster-whisper |
| Prompt engine | `larkyn/prompt/` | styles + vocabulary + spoken commands + check of the result |
| LLM rewrite | `larkyn/llm/` | Ollama native / OpenAI-compatible |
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

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest
```
