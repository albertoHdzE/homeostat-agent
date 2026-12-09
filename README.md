# Homeostat Agent

A cybernetic problem-solving system for macOS: an autonomous agent that perceives a problem, constructs a solution, verifies it by execution, and iterates on its own failures until it delivers a proven result. The human does not guide the work — the human supervises it, acting as a governor that authorizes the effort (time, attempts, API calls) the agent may spend on a solution.

The project is named after W. Ross Ashby's **Homeostat** (1948), the first machine built to exhibit ultrastability: when its behavior failed, it reconfigured its own internal parameters until it found a working configuration. This agent applies the same principle to problem-solving — and it is deliberately **not wired to any specific kind of challenge**, following Ashby's Law of Requisite Variety: only internal variety can absorb the variety of arbitrary problems.

## Scientific Background

The design draws on cybernetics (Wiener; Ashby; Beer), the science of self-regulating, goal-directed systems:

- **Closed-loop regulation (feedback).** The core of the agent is an error-controlled loop: solve, execute, compare against expectations, feed the failure back as context, and solve again. A verified solution is a fixed point of this solve-verify dynamic — the loop converges or the attempt budget expires.
- **Ultrastability (Ashby).** Adaptation operates at two levels. The inner loop adjusts the *solution* when tests fail. The outer loop adjusts the *approach*: the human can inject a directive (F9) that changes the parameters of the search itself, and rejected answers captured from the environment re-enter as feedback for the next attempt.
- **Homeostasis.** The system restores its own functions after disturbance without human repair: the global hotkey monitor is a self-healing Quartz event tap that re-enables itself when macOS disables it, and the notification backend detects machine capabilities at runtime (pync where available, native AppleScript otherwise).
- **Human-on-the-loop (supervisory control).** In classical AI assistants the human is *in* the loop, steering each step. Here the human is *on* the loop: the agent runs autonomously and the human acts as a governor, triggering work and authorizing how much effort may be expended — a viability constraint over the agent's dynamics, not a navigator inside them.

The longer-term research direction is complexity science proper: multiple interacting solving strategies whose selection emerges from measured feedback dynamics (convergence rates, failure basins, stability of the iteration), moving the system from a cybernetic regulator toward a complex adaptive system.

## How the Concepts Map to the System

| Cybernetic concept | Implementation |
|---|---|
| Perception (sensory channel) | Full-screen capture (Pillow) + OCR (Tesseract) in a parallel background worker |
| Distillation | OCR text is parsed; irrelevant windows and UI chrome are filtered out |
| Effector (action channel) | Solutions generated via Claude Opus 5.5 (headless Claude Code, default), GPT-6-Luna (headless Codex CLI) or DeepSeek-V4-Pro (API), model selected live with F10; answers delivered to the macOS clipboard |
| Error-controlled feedback | Solutions are executed and tested in a sandboxed temp directory; failures loop back as context (up to 4 attempts, extendable) |
| Environmental feedback | Rejected answers / grader messages recaptured with F6 re-enter as task context |
| Ultrastable parameter shift | F9 user directives steer approach, debugging, or emphasis on the next attempt |
| Homeostatic recovery | Self-healing hotkey tap; runtime-adaptive notification backend |
| Governor (viability constraint) | The human triggers capture/process and controls attempt and retry budgets |
| Memory / provenance | SQLite database plus append-only provenance log of every question, answer, code version, and event |

## Features

- Global hotkeys (F6/F7/F8/F9/F10) monitored via a self-healing Quartz event tap — they keep working from any app and any desktop/Space, even after macOS disables the tap
- Full-screen capture with Pillow; OCR via Tesseract runs in a background worker and is parallelized across CPU cores
- Question parsing, answering, and solution generation via Claude Opus 5.5 (default), GPT-6-Luna or DeepSeek-V4-Pro, all at high reasoning effort (screenshots are distilled to OCR text; irrelevant windows/UI chrome are filtered out at parse time)
- Generated solutions are executed and tested in a sandboxed temp directory; failed attempts loop with failure feedback (up to 4 attempts) until tests pass
- Loaded-problem workbench: each key sets one thing, and the status bar shows all of it (`problem:[#4, 5 shot(s)] directive:[E2 of #4]` plus the model). **F6** is the source: tap = capture a screenshot into the loaded problem, double-tap = load a stored problem (or `n` = new empty problem). **F7** is the action: tap = process (solve), double-tap = explain. **F9** is the context. **F10** is the model. Results stay attached to the loaded problem: solve attempts update it, explanations are added to its list, and extra captures are appended to its screenshots. The problem stays loaded after F7, so a new problem starts with F6 double-tap -> `n` (or the first capture after launch)
- Model selection (F10): starts on Claude; cycles Claude -> OpenAI -> DeepSeek -> Claude, mid-session (terminal mode: `b`). All three get the same solver instruction and high effort; every call logs `llm_call_metrics` (backend, model, effort, latency, ok) to the provenance log for side-by-side comparison. The solve -> execute -> verify loop is backend-independent: only text generation changes. Claude runs `claude -p` on your Claude subscription, isolated (no tools, MCP, hooks or saved sessions). OpenAI runs `codex exec` on your ChatGPT login (ephemeral, user config ignored, read-only sandbox); Codex's built-in tools cannot be removed, so the model is told not to use them and every tool call is logged (`tool_calls`). Both subscription backends count against their plans' usage windows
- Explain (F7 double-tap): instead of solving, explains the loaded problem and what went wrong (reads failure feedback in the screenshots: test results, wrong answers, errors) in plain words, with at most 3 likely causes and 3 hints, and no solution code. Uses the model selected with F10. Nothing is copied to the clipboard and the problem's solve result is not changed; each explanation is saved as E1, E2, ... of that problem (table `explanations`). OCR loses indentation, so structure bugs can only be suspected, not seen
- Directives (F9): pick one of the loaded problem's saved explanations (E1, E2, ...), type a free-form note (`t`), or clear (`c`). The loaded directive is attached to every F7 (process or explain) until changed, cleared, or another problem is loaded; it steers the solver without overriding the problem statement
- Learning header: every code solution (and every math/logic text answer) opens with a bilingual comment, **[EN] APPROACH** and **[ES] ENFOQUE**. It is written in plain everyday words for a total beginner: the idea and why it works, how the problem was split into small steps (in solving order), and a **Watch out / Cuidado** list. That list flags errors, contradictions, traps or garbled (OCR-damaged) parts found in the question and says which reading the solution assumed. These warnings never block the answer. Only this explanation is in two languages; the code, identifiers and inline comments stay in English. The header is added before verification, so the code that passes the tests is exactly the code that lands on the clipboard. If an older solution is fed back to the model, its header is replaced, not duplicated
- Answers are copied straight to the macOS clipboard for exact pasting (no transcription typos)
- Every question, answer, code version, and event is stored in a SQLite database plus an append-only provenance log

## Ultra mode: perception, analysis and delivery to Telegram

Ultra mode is the processing side of a two-machine setup: one Mac captures, a more powerful Mac (the "Ultra") analyses and answers. It works on a **job folder** of screenshots:

```
job/shot-1.png, shot-2.png, ...        screenshots in capture order
job/manifest.json (optional)           {"directive": "...", "shots": [{"file": "shot-1.png",
                                         "app": "Safari", "window": "...", "url": "..."}]}
```

```
venv/bin/python main.py --ultra-process path/to/job            # analyse and send to Telegram
venv/bin/python main.py --ultra-process path/to/job --no-send  # print only
venv/bin/python main.py --ultra-process path/to/job --kind exam  # force the route
```

1. **Perception** (`perception.py`, local, under a second for a few shots): Apple Vision OCR (English and Spanish, line positions kept; Tesseract fallback). Consecutive shots are compared line by line: lines that stay in place are UI (menu bar, address bar, sidebars) and are removed; lines that move by a common offset reveal a scroll, and only the new lines are stitched in. Shots become **documents** labelled with their source (URL, window, app). Side panels are moved out of the reading flow, and indentation is rebuilt from line positions so code keeps its structure. The F6/F7 pipeline uses the same Vision OCR.
2. **Analysis** (`ultra.py`, one call to the model selected as the default backend): decides whether the session is **research** (papers, websites, mixed material) or a self-contained **exam**-style task. Research is grouped by topic, and both the explicit questions and the implied intent are answered (e.g. a blog claim checked against the paper). Exam tasks go through the existing solve -> execute -> verify pipeline.
3. **Delivery** (`delivery.py`): one Telegram message. The top is a plain-text **watch digest** of at most 240 bytes, sized for watches that show about 256 bytes of a notification. Below it is the full formatted answer, split across messages only when it exceeds Telegram's 4,096 characters. Long code is attached as a file. The full result is also saved as `job/result.json`.

### Two Macs: silent capture on one, processing on the other

- **Mini** (`main.py --role mini`, `mini.py`): runs in the background with no window, sound or notification. **F6** silently captures the main display. It also records the app in front, the window title and, for Safari, Chrome, Brave, Edge and Arc, the page URL. **F7** sends the batch; the next F6 starts a new one. **F9** opens a small text box for a directive. The answer comes back on Telegram and in the clipboard. If the Ultra cannot be reached, the batch is processed on the Mini instead. Screenshots are deleted once the Ultra has them. A batch that cannot be delivered stays in `data/outbox` and is retried at the next start.
- **Ultra** (`main.py --role ultra`, `link.py`): an HTTP service on port 8765 that queues jobs on disk (`data/jobs`) and processes them one at a time with `ultra.process_job`. Jobs interrupted by a restart are picked up again.
- **Pairing:** every request carries `HOMEOSTAT_PAIR_SECRET` and is refused without it. Create the secret with `venv/bin/python main.py --new-pair-secret`, which writes it to `.env` and copies the line to the clipboard. Paste it into the other Mac's `.env`. The Mini finds the Ultra through `HOMEOSTAT_ULTRA_URLS` (e.g. `http://Your-Mac-Studio.local:8765`; Macs on the same network resolve `.local` names by themselves). Add a Tailscale address after it to reach the Ultra from outside the home network.
- **Start at login:** `./install-agent ultra` on the processing Mac and `./install-agent mini` on the capturing one. Each installs a LaunchAgent that restarts itself if it stops and logs to `data/logs/<role>.log`. The Mini needs Accessibility, Input Monitoring and Screen Recording for its Python once; the installer prints the exact path. Remove with `./install-agent <role> --uninstall`.

Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env` (see `.env.example`). A notification reaches a paired watch only when the chat is not open on the phone. Tests: `PYTHONPATH=. venv/bin/python -m pytest tests -q`.

## Requirements

- macOS (the global hotkey monitor and clipboard integration are macOS-only)
- Python 3.13+ (3.13 requires pynput >= 1.8.1, already pinned)
- [Tesseract](https://formulae.brew.sh/formula/tesseract) OCR binary: `brew install tesseract`
- A DeepSeek API key (only if you use the DeepSeek backend)
- Optional, for the Claude backend: Claude Code installed and logged in (`claude` on PATH)
- Optional, for the OpenAI backend: Codex CLI installed and logged in with ChatGPT (`codex` on PATH)

## Setup

1. Clone the repository:
   ```
   git clone https://github.com/albertoHdzE/homeostat-agent.git
   cd homeostat-agent
   ```

2. Create a virtual environment and install dependencies:
   ```
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```

3. (Optional, only for the DeepSeek backend) Provide your DeepSeek API key in a `.env` file (see `.env.example`):
   ```
   cp .env.example .env
   # edit .env and set DEEPSEEK_API_KEY=...
   ```

4. Install the OCR binary if you haven't:
   ```
   brew install tesseract
   ```

## Usage

1. Run the script:
   ```
   python main.py
   ```

2. On first run, macOS will ask for permissions for the terminal app — grant both, then fully quit and relaunch the terminal:
   - **Accessibility** (System Settings → Privacy & Security → Accessibility) — required for global hotkeys
   - **Screen Recording** (same panel) — required for screenshots to contain window content

3. When you encounter a problem:
   - `F6` captures a screenshot into the loaded problem; `F6` twice quickly opens the stored-problem list (load one, or `n` for a new empty problem)
   - `F7` processes the loaded problem (waits for background OCR, then parses, solves, and self-tests); `F7` twice quickly explains it instead and saves the explanation to that problem
   - `F8` quits the listener
   - `F9` loads a directive for the loaded problem: one of its saved explanations, or a typed note (e.g. "prefer an O(n log n) approach"). It stays loaded until changed or cleared
   - `F10` selects the model; the status bar shows `now:[...]` and `next:[...]`
   - Terminal control mode keys: `c` capture, `l` load, `p` process, `e` explain, `i` directive, `b` model, `q` quit

   Function keys are used so the hotkeys never collide with text you type into the target interface. If your keyboard maps the F-keys to media functions, either press them together with `fn` or enable "Use F1, F2, etc. keys as standard function keys" in System Settings → Keyboard.

4. The final answer is placed on your clipboard automatically — paste it with Cmd+V instead of retyping it.

   Notifications adapt to the machine automatically: on Intel Macs and Apple Silicon with Rosetta 2 they use pync/terminal-notifier; on Apple Silicon without Rosetta (where pync's Intel-only binary cannot run) the app falls back to native AppleScript notifications. The selected backend is printed at startup and requires no configuration.

5. If the environment rejects an answer, capture the feedback screen with `F6` and press `F7` again: visible feedback (failed tests, grader messages) is parsed as task context for the next attempt. Combine this with an `F9` directive when you want to redirect the approach explicitly.

## Maintenance

- `./clean-env` resets the agent to a pristine state (deletes the database, provenance log, screenshots, sandbox runs, and caches; asks for confirmation, `-y` skips it). State is recreated automatically on the next run.
- Runtime artifacts live in `screenshots/`, `data/`, and `temp_runs/` — all git-ignored.
- Verification helper scripts (require the venv): `temp_runs/hotkey_smoke_test.py`, `temp_runs/async_capture_test.py`, `temp_runs/iterative_loop_test.py`.

## Important Notes

- This tool is for research, educational, and demonstration purposes.
- Use responsibly and ethically.
- Be aware of the terms of service of any platform you interact with.
- This tool is designed specifically for macOS and may not work on other operating systems.

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

## Disclaimer

This project explores autonomous, self-regulating problem-solving as a systems-design question. It should not be used to gain unfair advantages in assessments or to violate the rules of any platform. It is specifically designed for macOS users and may not function on other operating systems.
