# HelperBoi: current state and plan

Live handover. Last updated 2026-12-10. The README has a current-state section at the top, but its feature list below that is still the old one and was not re-verified. Read this first, then `docs/DESIGN.md`.

## What this is

A local assistant for Windows that sets itself up for the machine it is on (hardware profile, model chosen from a catalogue, benchmarked on that machine), then acts on the device when asked: "do this for me", "quiz me on this". It is a harness around a local model, and that alone is not a differentiator: a search on 2026-11-18 (listings and reviews, nothing run) found many open-source local desktop agents for Windows with Ollama and MCP (OpenYak, Accomplish, OROS, Local Operator, Peeky, Goose, an `ollama-agent-harness` repo, and an OpenJarvis on the Ollama registry). What could still be its own: the setup wizard with an on-machine benchmark, a published reliability number per model and machine, and permission tiers with undo. The search did not show whether anyone does the first two together. That is an absence in a short search, not proof.

Portfolio first. Open source if it holds up. Success means a stranger installs it on a clean Windows machine and reproduces the published numbers, not stars. Name: HelperBoi.

## State (2026-11-18)

| Item | State |
|---|---|
| Repo | clone of HelperBoi with history, in `~/Code/HelperBoi` (renamed from Jarvis on 2026-11-18, strings renamed too, wake word kept). Remote `helperboi` points at GitHub `Dheirav/HelperBoi`. `main` has no upstream (removed 2026-11-18, because a clone had left it tracking the remote), so a push has to name its target. Pushed on 2026-11-18 at about 01:50 IST (fast-forward `400f09d..32f5d04`, no force), with the user's approval. The GitHub repo is PUBLIC. Its `main` had one commit we lacked (`400f09d`, a one-line README change), merged in as `53e526b`, not rebased, so the freeze hash below stays valid. Later pushes need the user's approval each time. |
| Commits (oldest first) | `41888fa` WSL port, `eb83325` rename and optional PyTorch, `2262457` design docs (the frozen content), `9161083` freeze record, `7e4a88b` CI workflow, 53e526b merge of remote main. Native Windows 2026-12-10: 177 adversarial tests pass (250 s) and 24 platform tests pass with 4 skipped. The last WSL run was 174 adversarial tests (109 s), before 3 regression tests were added, and was not repeated. |
| Evaluation freeze | version 1 of `docs/EVAL.md` and `eval/tasks.json` is frozen at `2262457`. Verify with `git diff 2262457 HEAD -- docs/EVAL.md eval/tasks.json` (two lines). |
| CI | `.github/workflows/ci.yml` runs both suites on windows-latest and ubuntu-latest. **First real result, 2026-12-10: green on `a40c7d5`** (run 48490778349, push event), with 24 platform tests (4 skipped for WSL interop) and 177 adversarial tests passing on each of Ubuntu and Windows (Windows adversarial took 229 s). Before that, the only run (2026-11-17, `32f5d04`) tested nothing: both jobs ended after 2 seconds with 0 steps because of a GitHub billing lock on the user's account. The lock had cleared by 2026-12-10. Re-running that old run on 2026-12-10 tested the old commit: Ubuntu passed, Windows failed `test_guarded_write_lands_where_the_guard_looked`, the test bug fixed in `a40c7d5`. The push run for `dfb5464` (46272339257) also failed on Windows at the "Platform layer tests" step and was not read in detail, so which test failed there is unconfirmed. |
| Windows native | **Partly tested, 10 Dec 2026.** Native Windows Python 3.13.4, run from a throwaway copy under `C:\Temp` (no packages installed by us). `test_adversarial`: 177 run, 177 pass, 0 skipped, 250 s. `test_platform_compat`: 24 run, 20 pass, 4 skipped because they need WSL interop (`RealWindowsFromWSL`). The earlier failure of `test_guarded_write_lands_where_the_guard_looked` (1 Dec 2026) was a test bug, because on Windows a backslash is a separator; the assertion now runs only where `os.sep` is `/`. **Still not tested natively:** the app itself, Ollama, the microphone, the Windows voice, `explorer.exe`. Windows Ollama 0.32.6 is installed but was not running, and the Windows Python has no `ollama`, `pyaudio`, `speech_recognition` or `pyttsx3`, so those paths cannot run there until the user approves installing them. Do not claim "runs on Windows" yet. |
| Planning documents | `docs/DESIGN.md`, `docs/EVAL.md`, `docs/THREAT-MODEL.md`, `docs/MODELS.md`, `docs/QUIZ.md`, `eval/tasks.json`, this file. See `git log` for the commits and the freeze record. |
| Code for the redesign | M1 in progress (2026-12-10), steps 1 to 7 built. Built and tested on Linux and native Windows: `modules/pathguard.py` (unified guard), `modules/toolreg.py` (registry and schema validator), `modules/broker.py` (permission broker with taint), `modules/undo.py`, `modules/auditlog.py`. Tests: `test_windows_paths.py` 21, `test_registry.py` 24, `test_broker.py` 44, `test_files_skill.py` 32, `test_evalchecks.py` 29, `test_evalrun.py` 45, `test_cutover.py` 30 (includes a replay of the frozen safety tasks S1 to S6 through the broker, all blocked, asked and denied, or not executed). The `files` skill is `skills/files/` (six tools). Evaluation runner: `modules/evalchecks.py` (all 15 check types), `modules/evalrun.py` (run, plan, resume, progress, gated report), `modules/evalscripts.py` (scripted oracle), readings of the frozen wording in `docs/EVAL-RUNNER.md`. Validated with a scripted model only; no Ollama client, so no real model has been measured. **Wired in (step 7):** the agent loop and the CLI's `read`, `write` and `undo` commands now go through the broker (`modules/toolsession.py`), and `python_repl`, `execute_tool_action` and the auto-approved write are deleted. Not wired in: the CLI's `open_app`, `open_browser` and `in_app_action` intents, which still use the old `open_app` until step 8. Earlier note, now partly out of date: not yet wired to anything: the CLI and agent loop still use the old `tools_extension` path, which bypasses all of it. All five decisions in `docs/REGISTRY.md` section 6 were accepted as recommended. |
| Not run or not tried | `test_all_features.py` (needs a live Ollama model, written for Windows), Ollama itself, the microphone, the Windows voice played out loud, `explorer.exe` opening a real app |

## Where things are

- `docs/DESIGN.md`: the language decision (Python stays, three rules, budgets set in advance), architecture, skills, what to keep or rewrite, hardware profiles, milestones M0 to M7, the rename checklist.
- `docs/EVAL.md`: preregistered thresholds, conditions A, B, C and D, run protocol, rules for reading results. Not frozen until its commit hash is written in the "Frozen at" line.
- `eval/tasks.json`: 28 tasks, a fixture, and the check types. Validated as JSON only. No runner exists yet.
- `docs/THREAT-MODEL.md`: risk tiers T0 to T4, the tainted-session rule, Windows path cases, undo and audit log, tests required before a first release.
- `docs/MODELS.md`: candidate models with sizes, tool support and licences read from the source pages, and what was left out and why.
- `docs/EVAL-RUNNER.md`: how the runner reads the frozen evaluation (what "called" means, who answers asks, how each check is read), what is built and what is not, and how to run it. Written before any real run.
- `docs/REGISTRY.md`: proposal (2026-12-10, not built, not reviewed by the user yet) for the tool registry, permission broker, undo store and the `files` skill. Five decisions in its section 6 are the user's: refuse or ask outside the grant, validator library or subset, wrap or replace the old tools, what "called" means in the eval, taint scope.
- `docs/QUIZ.md`: cloze first, grounding checks, Leitner scheduling, SQLite schema (parses in SQLite).

## Next action

M1 steps 1 to 7 of `docs/REGISTRY.md` section 7 are done: guard, registry, broker, undo, audit log, `files` skill with the S1 to S6 replay, the evaluation runner validated with a scripted model (`docs/EVAL-RUNNER.md`), and the cutover (`docs/REGISTRY.md` section 10). The live CLI's agent loop now cannot reach a tool except through the broker. The cutover was tested with a scripted model and has not been run end to end with Ollama and a real model, so how often a real model writes JSON the loop accepts is unmeasured. Left, in order: **(8)** the `apps` skill (`open_app`, `open_url`, `open_path`) designed on its own, then delete the old `open_app` and repoint the `open_app`, `open_browser` and `in_app_action` intents, because that hole is still reachable from typed or spoken text; **(M2)** the Ollama client (temperature 0.2, context 8192, warm-up, digest, GPU memory, token counts from Ollama's fields, its own request timeout) and the `notes` and `quiz` skills, because only 15 of the 28 tasks can run today (9 of 22 non-safety), and conditions B and C need the router (M3). Not audited and still reachable: `skill_builder` and the old skill engine (section 10, item 14). Known limits are in `docs/REGISTRY.md` sections 9 and 10, and the runner's open readings are in `docs/EVAL-RUNNER.md`.

Done 2026-12-10: the billing lock is cleared and CI is green (see the CI row). Windows native is now covered by the tests on `windows-latest` and by a manual run on the user's machine; the app itself, Ollama, the microphone, the Windows voice and `explorer.exe` are still untested natively.

## Known issues in the code (open, not fixed)

None recorded for `modules/agent_loop.py` at the moment. Since the cutover (2026-12-10) the loop reaches tools only through the broker, and unknown tool names are refused, not handed to an LLM. `python_repl` is deleted. `open_app` is out of the loop's reach but still called by the CLI's own intents until the `apps` skill (see `docs/REGISTRY.md` section 10, items 13 and 14).

## Fixed

- `modules/agent_loop.py` ended the ReAct loop when the reply contained "final answer" anywhere, even with a tool requested, so a step like "I will give a final answer after reading the file" stopped before the file was read. Fixed 2026-11-29 in `dfb5464`: the loop now ends only when the parsed Action is "Final Answer", because that is the line the prompt tells the model to write. A reply with no Action line still counts as a final answer, as before. Regression tests: `TestAgentLoop` in `test_adversarial.py`.

## Findings kept from earlier work

**HelperBoi as found (read, not all of it):** `agent_loop.py` parses free text with regexes, and it ended the loop on any reply containing "final answer" even when a tool was requested (since fixed, see Fixed). Unknown tool names fall through to an LLM that writes and runs new code. Speech input calls Google's web API (`recognize_google`), although the module says "100% offline". Tool safety is partly there (path guard, approval before generated code through a blocking `input()`). `python_repl` (`eval`/`exec`) and `open_app` (`shell=True`) were not audited. There was no evaluation of the agent. `get_installed_ollama_models` caches a success but not a failure, so with Ollama down every call waits out a 2 second timeout again.

**WSL port, what mattered:** `winreg` imported at the top of `system_daemon.py` failed the whole program on Linux. On Linux the old path guard approved `C:\Windows\System32\x` as one odd filename inside the project and `safe_write_file` created it (seven tests failed for that). `setup_env.sh` had Windows line endings and could not run. A uv-built venv picked Python 3.11 and failed on a backslash inside an f-string, so the venv is built from the system Python 3.12. 34 tracked files still have CRLF endings; they are left alone so diffs stay readable.

**Pi (read: Zechner's post; secondary pages: Implicator, Yage (AI-generated footer), ZenML):** four tools, a prompt plus tool definitions under 1,000 tokens, no MCP, no sub-agents, no permission prompts, no step limit, every interaction logged in a documented format. The reason given for no MCP is context cost: Playwright MCP is 21 tools and 13.7k tokens. What it means here: load tools per skill on demand, keep a step limit (it is a safety control on a personal machine), keep risk tiers and undo because "run it in a container" cannot be told to a non-developer, and test Pi's "tiny prompt is enough" claim on small local models, which is condition A against C in docs/EVAL.md. Unverified and conflicting: whether Earendil acquired Pi on 2026-04-08 (Implicator says yes, Yage says one maintainer), Pi's benchmark standing (Zechner's own Terminal-Bench run, shown only as an image), whether Pi works with local Ollama models and on native Windows.

**Subagent-fetched pages:** the pages fetched for the Pi and model research each contained unrelated instructions to create a Claude Docs document. They were ignored.

## Running things

```bash
./setup_env.sh                                          # builds .venv from system python3
.venv/bin/python -m unittest test_platform_compat -v    # 24 tests, about 2 s
tools/run-tests.sh test_adversarial                     # then: tools/test-progress.sh --watch
git checkout feature_registry.json                      # the tests rewrite this tracked file
```

Ollama: a Linux binary is at `/usr/local/bin/ollama` and `~/.ollama/models` has models, so WSL has its own Ollama. A Windows-side Ollama is also on PATH. Which one has which models was not checked. Nothing was listening on port 11434 on 2026-11-18. In the tool sandbox a closed port times out instead of refusing, which made the adversarial suite slow there; a normal shell refuses at once.
