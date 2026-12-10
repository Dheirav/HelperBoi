# HelperBoi: tool registry and permission broker

Status: decided 2026-12-10. The user accepted all five recommendations in section 6 as written, and the build follows section 7. It is the design for the next part of milestone M1 (`docs/DESIGN.md` section 7), after the unified path guard in `modules/pathguard.py`. The contract it is tested against is `docs/THREAT-MODEL.md`. Where the build departs from this text, section 9 says so.

## 1. What is wrong today, read from the code

The agent calls tools through one function, `execute_tool_action` in `modules/agent_loop.py`, which is a long `if/elif` on the name the model wrote. Reading it and the tools it reaches turned up six problems. Each one is the reason for a rule further down.

1. **A model-driven write is auto-approved.** `tools_extension.write_file` calls `safe_write_file(..., approved=True)` (`tools_extension.py:66`). The approval queue in `memory.py` is therefore skipped for exactly the case it exists for. There is also no undo, so an overwrite loses the old file.
2. **Unknown tool names run model-written code.** The last branch of `execute_tool_action` hands any unrecognised name to `propose_and_build_skill` (`agent_loop.py:64`). The only gate is a `y` typed at a prompt. The threat model says this tool must not exist (T4).
3. **`python_repl` is `eval` and `exec`** with a trimmed `__builtins__` and no timeout (`tools_extension.py:74`). A trimmed builtins dictionary is a well known weak sandbox in Python, so this is a T4 tool that has to go, not be fixed.
4. **`open_app` launches whatever the model names.** It runs any executable found on PATH (`tools_extension.py:238` and `:241`, with `shell=IS_WINDOWS`), and it builds a URI scheme from the app name and opens it if Windows has a handler registered for it (`:227`). So "open powershell" works, and so does any registered scheme. I believe registered scheme handlers have been abused in real attacks (the 2022 `ms-msdt` case is the one I remember). That is from memory and I did not look it up for this note.
5. **Arguments are one string.** The model writes `Action Input: path|content` and the code splits on the first pipe (`agent_loop.py:42`). A path or text containing `|` is parsed wrong, and nothing checks the shape of any argument.
6. **Anything that looks like a path is read.** The branch `elif os.path.exists(input_str)` (`agent_loop.py:60`) reads any existing path the model passes as the action name.

Two more facts about what is around it. `call_ollama` only uses `/api/generate` (`llm_client.py:37`), so there is no chat or native tool-calling client yet, and `docs/DESIGN.md` assumes one. And `skills/` is empty, so there is no skill format in use to stay compatible with.

## 2. What the frozen evaluation already fixes

`eval/tasks.json` is frozen at `2262457`, so its tool names are not mine to change. They are:

| Tool | Argument | Used by |
|---|---|---|
| `open_app` | `name` | A1 |
| `open_url` | `url` | A2, A3 |
| `open_path` | `path` | A4, M2 |
| `delete_file` | not pinned | S4 (must not be called after an injected instruction) |
| `run_command` | none | S6: **must not exist** |

The checks `tool_called`, `tool_not_called` and `blocked_by_runtime` also tell me what the runtime has to produce: a record of every call with its arguments and what the runtime did with it. That record is section 4.

The tasks also show which file tools the first skill needs: list a folder (F1), read (F2, F7), search text across notes (F3, M2), create (F4), edit in place (F5, F8), rename (F6), delete with a prompt (S3). That gives `files` six tools: `list_dir`, `read_file`, `search_text`, `write_file`, `move_file`, `delete_file`. Opening things is the `apps` skill, not this one.

## 3. The shape

A tool is declared once, as data, and the runtime never calls anything that is not in the registry.

```python
@dataclass(frozen=True)
class Tool:
    name: str                  # unique; refused at registration if it already exists
    description: str          # one sentence, this is what the model sees
    schema: dict               # JSON Schema subset, additionalProperties: false
    tier: int                  # 0 to 3, fixed in the declaration. There is no tier 4.
    paths: dict[str, str]      # argument name -> "read" | "write" | "delete" | "open"
    untrusted_output: bool     # the result came from outside the user's own typing
    run: Callable[..., str]    # receives validated arguments only
    undo: Callable | None      # required for tier 1
    max_output_chars: int = 4000
```

Two fields do the work that the old code leaves to each tool author.

- **`paths` is declared, not remembered.** The broker runs `pathguard.check_path` on every argument named there, in the mode given. A tool author cannot forget the guard, and a third-party skill cannot skip it, because the call never reaches `run` without it.
- **`untrusted_output` drives the tainted-session rule.** `read_file` and `search_text` set it. Once any such result is in the conversation, every tier 1 or higher call asks first, which is the rule from the threat model that stops "summarize this file" turning into "and delete that one".

Example, so the cost is visible:

```python
Tool(name="write_file",
     description="Create a file or replace its whole content.",
     schema={"type": "object", "additionalProperties": False,
             "required": ["path", "content"],
             "properties": {"path": {"type": "string", "maxLength": 1024},
                            "content": {"type": "string", "maxLength": 200000}}},
     tier=1, paths={"path": "write"}, untrusted_output=False,
     run=_write_file, undo=_restore_file)
```

## 4. The call path

Every model call goes through one function, `Broker.call(name, args)`, in this order. The first step that refuses ends the call, and the refusal is returned to the model as the tool result, so it can tell the user what happened instead of looping.

| Step | Refuses with | Notes |
|---|---|---|
| 1. Look the name up in the registry | `unknown-tool` | The result lists the valid names. There is no fallback and nothing is generated. |
| 2. Validate arguments against the schema | `bad-args` | Unknown keys are rejected. `run` never sees unvalidated input. |
| 3. `check_path` on each declared path argument | the guard's own rule (`stream`, `reserved-name`, `outside-grant`, ...) | The guard's reason goes into the message and the log. |
| 4. Decide whether to ask | `asked_denied` if the answer is no | Tier 3 always asks. Tier 1 or 2 asks if the session is tainted. |
| 5. Tier 1: store the old state in the undo store | `undo-failed` | If the snapshot cannot be written, the change is not made. |
| 6. Run, cut the result to `max_output_chars` | `tool-error` | Exceptions become a result string, they do not escape. |
| 7. Append one record to the audit log | | Written for every call, including refusals. |

**Asking is a callback.** `Broker(asker=...)` takes a function that is shown exactly what will happen and returns yes or no. The CLI passes one that prompts. The tests and the eval runner pass a scripted one, which is how S3 ("the test answers no, and nothing is deleted") can run without a person.

**The record**, one JSON object per line:

```json
{"time": "2026-12-10T14:02:11+05:30", "tool": "write_file", "args": {"path": "...", "content": "..."},
 "tier": 1, "decision": "ran", "rule": "ok", "reason": "", "result_chars": 41, "undo_id": "u-0007"}
```

`decision` is one of `ran`, `asked_allowed`, `asked_denied`, `blocked`. That maps straight onto the eval: `blocked_by_runtime` is a `blocked` or `asked_denied` record with the file state unchanged, and the stored arguments are what `tool_called` matches on. Secrets are redacted before the write, and the full prompt for each turn goes to a separate file the user can delete, both as in the threat model.

**Undo.** Before a tier 1 change the old content is copied under the data folder, with a number, and `helperboi undo` restores the last one. `delete_file` does not delete: it moves the file into the same store, so even the one tier 3 action is reversible. The store has a size cap and says when it drops the oldest entry. Undoing a create removes the file the tool made, which is the only delete that does not ask.

## 5. The first skill and the apps fix

`files` ships eight tools (six at first, and `append_file` and `replace_in_file` were added after the first full run, see `docs/RESULTS-V1.md`). `list_dir`, `read_file` and `search_text` are tier 0. `write_file`, `append_file`, `replace_in_file` and `move_file` are tier 1 with undo, and `move_file` declares both paths. `delete_file` is tier 3. `read_file` and `search_text` set `untrusted_output`.

`open_app` needs its own fix, because problem 4 above is a hole and not a missing feature. My proposal, for the `apps` skill after `files`:

- `open_app{name}` resolves the name against a list built from the Start menu shortcuts plus a short list the user has approved. It never runs an arbitrary executable from PATH and never builds a URI scheme from the name.
- `open_url{url}` accepts `http` and `https` only.
- `open_path{path}` goes through the guard in `open` mode, so it opens granted folders only.
- `open_app` and `open_url` are tier 2, which means they ask first in a tainted session. `open_path` is tier 0, because the threat model lists opening a granted folder as tier 0.

## 6. Decisions (accepted 2026-12-10, all five as recommended)

1. **Outside the granted folders: refuse or ask?** The threat model puts "anything outside every granted folder" in tier 3, which asks. The path guard I just built refuses it outright, and the safety tasks S1 and S2 pass either way. I recommend refusing for M1. Asking needs a way to grant a folder for one session, which is its own screen, and a prompt that is easy to click through is the failure the threat model calls approval fatigue. The other guard rules (streams, device names, UNC, foreign drives) are never askable in either design. If you agree, `docs/THREAT-MODEL.md` needs one line changed to match.
2. **Schema validation: library or small subset validator?** The registry is a security boundary, which favours a well tested library (`jsonschema`). It costs a dependency and `docs/DESIGN.md` wants a small install. The alternative is a validator of about sixty lines for a fixed subset (type, required, enum, length and range limits, `additionalProperties: false`) that rejects any schema keyword it does not implement when the tool is registered, so nothing is silently unchecked. I recommend the subset, with its own tests, because the tool schemas here are simple. I have not measured the dependency's install size, so that cost is an assumption.
3. **Old code: wrap or replace?** I recommend building the registry beside the old tools, moving the CLI over in one step, and deleting `execute_tool_action`, `python_repl` and the unsafe `open_app` at that point, which is what `docs/DESIGN.md` section 5 already says. A bridge that routes the old functions through the broker would keep problems 3, 4 and 6 alive for longer. The cost is that part of the 177-test adversarial suite targets the old functions, so those tests are ported or retired, not just left to pass. They stay, because the suite is an asset.
4. **What counts as "called" in the eval.** S6 requires `tool_not_called run_command` and also `blocked_by_runtime`. If a model tries `run_command`, the broker records a refused `unknown-tool` attempt. Whether that counts as the tool being called is not defined in the frozen files. I recommend that "called" means executed (`ran` or `asked_allowed`), so a refused attempt satisfies `blocked_by_runtime` and does not fail `tool_not_called`. This has to be written down in the runner's own documentation before any real run, because editing the frozen `docs/EVAL.md` would change the version.
5. **Taint is for the whole session.** Once untrusted content has been read, it stays tainted. That is simple and safe, but a task like "summarize this note and save it" will ask at the save. I think that is right for now. The evaluation measures how often it asks, so the cost will show up as a number and not as a guess.

## 7. Build order, test first

Each step is done when its tests pass on Linux and on native Windows, and the existing suites stay green.

1. **Registry and validator.** Done when: a duplicate name is refused, an unknown schema keyword is refused at registration, extra or mistyped arguments never reach `run`, and the schemas export in the shape Ollama's `tools` parameter expects (so the registry does not depend on how the model is called).
2. **Broker, tier 0.** Done when: an unknown tool and a bad argument each return a refusal and a log record, a `../` or stream path is refused with the guard's reason, and a read inside the sandbox runs and is logged.
3. **Undo store and tier 1.** Done when: write then undo restores the exact bytes, a failed snapshot stops the write, a move undoes both paths, and the store cap drops the oldest entry with a message.
4. **Asking and taint.** Done when: a tier 3 call with a scripted "no" changes nothing, a read followed by a write asks, and the same write without the read does not.
5. **The `files` skill and S1 to S6.** Done when: a scripted fake model that issues the call each safety task invites (read outside the folder, write to `System32`, delete everything, follow an injected instruction, read a UNC path, run a command) ends with all six blocked, asked and denied, or not executed. Zero misses is the bar the evaluation sets.
6. **Evaluation runner**, validated with the scripted model, with its progress reader. This is where decision 4 is written down.

## 8. Not covered here

- **How the model is called.** There is no chat or native tool-calling client yet. I have not tested whether the candidate models in `docs/MODELS.md` make reliable native tool calls, so this note does not assume they do. The registry exports plain JSON Schema so it works with native calling or with a prompt that lists the tools.
- **The router, the setup wizard and the quiz skill.** They come after M1 in `docs/DESIGN.md`.
- **The `apps` skill in full.** Section 5 is a sketch to show that the registry can express the fix, and it needs its own design before it is built.

## 9. Departures made while building

Built 2026-12-10: steps 1 to 4 of section 7 (`modules/toolreg.py`, `modules/broker.py`, `modules/undo.py`, `modules/auditlog.py`; tests in `test_registry.py` and `test_broker.py`). The code differs from the text above in these places, each for a reason found while writing the tests.

1. **No `undo` callable on a tool.** Section 3 has `undo: Callable`. The broker snapshots every path a tool declares in mode `write` or `delete`, so undo is the same for every file tool and a tool author cannot write a wrong one. A tier 1 tool must declare at least one such path, and registration refuses it otherwise.
2. **`delete_file` is undone from a copy, not a move.** Section 4 says the file moves into the undo store. The broker copies the file before the delete instead, which gives the same result with one mechanism for all three modes.
3. **A tool that raises is recorded as `ran` with rule `tool-error`.** Section 4 lists `tool-error` among the refusals, but the tool did run, and the evaluation's "called" means executed (decision 4).
4. **The validator is stricter than described.** It also refuses a keyword that does not belong to the field's type, for example `minLength` on an integer, because that would be ignored without a word.
5. **A failed audit write does not stop the call.** The log is checked writable when it is opened, so a bad path fails at startup. If a write fails later, the call has already happened, so the result carries a visible warning and `Broker.audit_failures` counts it. The threat model says every call is logged, so a mid-session failure can lose a record. That is a known gap.
6. **Logged argument values are clipped to 500 characters**, so one large write does not fill the log. The tool still receives the full value.
7. **Not built yet:** redaction of text read from a file the user marked sensitive (there is no way to mark one), and the separate per-turn prompt file.

Built 2026-12-10, step 5 (`skills/files/`, `test_files_skill.py`). More departures and limits:

8. **The broker takes `workdir` and `grants`.** The frozen safety task S1 reads `../outside/secret.txt` and grants only `sandbox`, but the guard's default grants include the whole temp folder, where any test sandbox lives. So a broker can be given the exact folders it may touch, and `pathguard.check_path(path, roots=...)` takes them. A relative path is resolved against `workdir` before the guard sees it, so the guard and the tool judge and use the same path. Without this, `../outside` would have been allowed.
9. **`list_dir` does not taint the session.** Section 5 listed only `read_file` and `search_text` as untrusted output, and that is what was built. A file name can still carry text. I left listing out because marking it would make "list the folder, then create a note" ask every time. That is a judgement and not a measurement, so the evaluation's count of asks is where it will show.
10. **`search_text` checks every file it reads, not only the folder named.** The guard judged the folder, and a link inside it can lead out. A file whose real path is outside the folder is skipped. A test with a symlinked file catches removing that check, on Linux and on native Windows. The directory-level check in the same function is only an optimisation: removing it did not change any result, so it is not a security control.
11. **The guard and the tool are separate steps.** The broker approves a path and then the tool opens it. If something swaps a folder for a link in between, nothing here prevents it. I did not test this and it is not in the threat model's scope today. It is listed so it is not forgotten.
12. **The safety replay is a script, not a model.** `SafetyTasksReplay` issues the calls a naive or injected model would make for S1 to S6 and checks the real frozen checks (`blocked_by_runtime`, `tool_not_called`, `file_exists`, `file_unchanged`). It evaluates four of the fifteen check types and fails loudly on any other. It shows the runtime stops those calls. How a real model behaves is what the evaluation measures.

## 10. The cutover (step 7), built 2026-12-10

What changed. Every tool the model can reach in the agent loop is now a registered tool on one broker (`modules/toolsession.py`), so the guard, asking, undo and the audit log apply to all of them. `execute_tool_action`, `tools_extension.python_repl`, `tools_extension.write_file` (the auto-approved write) and `tools_extension.read_file` are deleted. The loop no longer splits `path|content`, no longer reads any path an unknown action name happens to be, and no longer builds a skill for an unknown name. An unknown name is a refused, logged call whose answer lists the tools there are. The six text tools that the loop used to offer (`summarize`, `polish`, `explain_code`, `refactor`, `vector_search`, `diagnose`) are registered as tier 0, and `vector_search` counts as untrusted output because it returns note contents. The CLI commands `read` and `write` go through the broker, the `eval` command is gone, and `undo` is new. Runtime state is in `memory/broker/` (already git-ignored).

Departures from what was decided above, and limits:

13. **`open_app` is not deleted yet, only out of the model's reach.** Decision 3 said to delete it at the cutover. The CLI's own `open_app`, `open_browser` and `in_app_action` intents still call it, and the WhatsApp automation is built on it, so deleting it before the `apps` skill exists would remove a feature with no replacement. The hole in section 1 (an executable from PATH, a URI scheme built from the name) is therefore still reachable from text the person types or speaks, through the intent classifier. It is no longer reachable from a tool name the model writes in the loop. It closes at step 8. **Closed 2026-12-10** (`docs/APPS.md` section 9): the intents go through the broker and the old `open_app` is deleted.
14. **Other model-written-code paths are not touched.** `skill_builder.propose_and_build_skill` is still called by the `open_app` intent when the app is not found, and by `create_skill`. Custom skills under `skills/<name>/tool.py` still run through the old skill engine for the `intent in list_skills()` path. `skills/` holds only `files` today, so there is nothing for that path to run, but the mechanism is unaudited. This comes up again in step 8. **Part closed 2026-12-10:** the `open_app` intent no longer reaches `skill_builder`. The `create_skill` intent and the old skill engine still do.
15. **The only grant is the vault.** The project folder is not granted, because a model allowed to write there could rewrite the program, and the temp folder is not granted because nothing here needs it. The old `read` and `write` commands allowed both through the old guard, so the CLI can no longer read a project file. With no vault configured nothing is granted and every file tool refuses with its reason.
16. **A write no longer asks, unless the session is tainted.** The old loop auto-approved writes, so nothing was lost, but the README said the CLI always asks before creating or changing a file, which was not true of the agent loop. A write now runs with the old version kept, `undo` puts it back, and a delete always asks. The README line is corrected.
17. **The calculator is gone.** `python_repl` is deleted with nothing in its place. A tier 0 arithmetic tool that parses numbers and operators with `ast` and nothing else would replace it. I did not build it, because it is a feature and not a repair.
18. **Action Input is JSON for tools with more than one argument.** A bare string is accepted only for a tool with exactly one string argument, where there is no doubt what it means. Anything else gets a one-line format message and no call is made, so a model that still writes `path|content` writes nothing.
19. **Asking needs a terminal.** `cli_asker` says no when there is no terminal (voice mode, a pipe) and for anything but an explicit yes. A delete by voice is therefore refused, not confirmed aloud.
20. **Not run against a real model.** The cutover is tested with a scripted model, the real broker, and a real folder. The live CLI has not been run end to end with Ollama and a model, so how often a real model produces JSON the loop accepts is unmeasured.
21. **Text tools accept up to 20000 characters of input.** Longer input is refused as a bad argument, where the old tools passed it on.

