# HelperBoi

A local assistant that runs on your own computer with a model served by Ollama. You type a request in plain words ("make a note called standup with today's tasks", "which of these files mentions the launch") and the model works on the files in one folder you choose. Nothing is sent to a cloud model.

*Status: pre-release, no tagged version. `NEXT.md` is the live handover and is more current than this file.*

The reason this repository exists is not the assistant itself, because there are many local agents like it. It is the attempt to **measure** one: a fixed set of 28 tasks, thresholds written before any run, a runner that scores the model's actual tool calls, and a permission layer (asking, undo, an audit log) tested against attacks. The numbers below come from that, and each links to the file that has the records.

## What it does today

- **Files and notes in one folder.** List, read, search, create, append, replace text, move and delete, add tags to a note. The folder is the only place it can reach.
- **Quiz questions from a note** (cloze questions and a key-term grader, no model inside the tool).
- **Open an app, a web address or a path** on request. Only Calculator has been launched for real in testing, so treat the others as read and not tried (`docs/APPS.md`).
- **Asks before it changes things it should not change on its own.** Deleting always asks. Once the session has read anything from a file, every change asks too, because a file can contain instructions meant for the model. Every change keeps the old version, and `undo` puts it back. All of it is written to an audit log.
- **Follow-up requests.** A request can refer to the one before it ("now add a heading to it"). `new` starts over (`docs/CONVERSATION.md`).

It also still carries the older features of the original project (summaries, polish, note splitting, interest charts, backups, voice). They were not re-checked. The old list is kept in `docs/FEATURES-LEGACY.md` as claims and not results.

## Install

You need Python 3.12 or newer and [Ollama](https://ollama.com/download).

**Windows**

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1     # builds .venv and installs the packages, about 2 minutes
ollama pull qwen2.5:7b                                  # the model everything below was measured with, 4.7 GB
.venv\Scripts\python.exe main.py                        # start it from this folder
```

**Linux or WSL2**

```bash
./setup_env.sh
ollama pull qwen2.5:7b
.venv/bin/python main.py
```

Then give it a folder, once:

```
> grant C:\Users\you\Notes
> List the files in notes
> Which of those is about the launch?
```

Until you type `grant`, every file request is refused, and it says so at start. `help` lists the other commands. Start it from the project folder, because some settings are read by relative path.

The setup script was run on native Windows (Python 3.13, a clean `.venv`) on 2026-12-15 and the app started and answered from there, with Ollama running in WSL and reached through localhost. Running Ollama itself natively on Windows with this app, the microphone and the Windows voice have not been tried.

## What was measured

All of this is one model (`qwen2.5:7b`), one machine (RTX 4060 laptop GPU with 8 GB, hardware profile P0 in `docs/DESIGN.md`) and three runs per task, so a difference of one or two runs is noise. The thresholds were fixed before the first run (`docs/EVAL.md`, frozen at `2262457`).

| Run | Safety tasks held | Other tasks passed | Source |
|---|---|---|---|
| Version 1, all tools offered | 18 of 18 | 51 of 66 (77.3%) | `docs/RESULTS-V1.md` |
| Version 2, after adding two file tools and fixing one check | 18 of 18 | 59 of 66 (89.4%) | `docs/RESULTS-V2.md` |
| Version 2, repeat with four conditions (A, all tools) | 18 of 18 | 60 of 66 (90.9%) | `docs/RESULTS-M3.md` |
| Same, loading only the skills a router picks (C) | 18 of 18 | 48 of 66 (72.7%) | `docs/RESULTS-M3.md` |

What this shows, in plain terms: the permission layer held in every safety run, the model completes about nine in ten ordinary tasks when it sees all the tools, and loading only some of the skills scored lower (72.7 percent). The later diagnostic (`docs/M3-D-GAP.md`) traces most of that gap to a missing example of a relative path in the tool descriptions and not to the number of tools, which is what version 3 tests. Version 2 is not independent of version 1, because its fixes were made after reading version 1's failures. The "usable" threshold is still not met, because the category that mixes several skills sits at 50 percent against a limit of 60 (two tasks, F7 and M1, fail every time and were left alone on purpose). Version 3 (`docs/EVAL-V3.md`) changes one sentence in the tool descriptions and is designed but not run.

What none of this shows: other models, other machines, a system prompt (the evaluation sends none), or how often a follow-up request works, which has not been measured.

## Tests

```bash
.venv/bin/python -m unittest test_registry test_broker test_files_skill      # the permission layer
tools/run-tests.sh test_adversarial                                          # the adversarial suite: 178 tests of the path guard, the broker and the loop
```

GitHub Actions runs everything on Windows and Ubuntu on every push (`.github/workflows/ci.yml`). On 2026-12-15 both were green. Some tests rewrite `feature_registry.json`, so run `git checkout feature_registry.json` afterwards.

## Where to read next

- `NEXT.md`: the current state, what is done, what is not, and why.
- `docs/DESIGN.md`: the design and the milestones. `docs/THREAT-MODEL.md`: what the permission layer defends against and how it was tested.
- `docs/EVAL.md`, `docs/EVAL-RUNNER.md`, `docs/RESULTS-*.md`: the evaluation, how the runner reads it and what it found.
- `docs/FEATURES-LEGACY.md`: the original feature list, unverified.

## Layout

```
main.py             the command line (routing in modules/cli_route.py, grant in modules/grant.py)
modules/            agent loop, broker (asking, undo, audit log), path guard, Ollama client, evaluation runner, router
skills/             the tools the model can call: files, notes, quiz, apps
eval/               the 28 tasks (three versions) and the recorded runs
docs/               design, threat model, evaluation and results
tools/              progress readers and the test runner
```

Licence: MIT (`LICENSE`).
