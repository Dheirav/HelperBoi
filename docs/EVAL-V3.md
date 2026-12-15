# Evaluation, version 3

Frozen at: commit 2aed178, 2026-12-15. The content of this file and of eval/tasks.v3.json is the one in that commit. The commit that records the freeze changes only this line and the words "(design, not frozen)" in the title. Check with: `git diff 2aed178 HEAD -- docs/EVAL-V3.md eval/tasks.v3.json` (this line and the title). After this line is written nothing in these two files is edited, and a change means a version 4. The tool descriptions this version tests (`path_schema()` in `modules/toolreg.py`) were committed in `a155d07` and are not in either file, so every run's meta records the commit it ran at.

Status: written 11 Dec 2026, after the four-condition run of version 2 (`docs/RESULTS-M3.md`) and the path-example diagnostic (`docs/M3-D-GAP.md`), and before anything is built or run. Version 1 (`docs/EVAL.md`, `eval/tasks.json`) and version 2 (`docs/EVAL-V2.md`, `eval/tasks.v2.json`) are frozen and are not edited. This file says only what would differ. Everything it does not mention is version 2, which is version 1 apart from what `docs/EVAL-V2.md` lists. It becomes frozen only when a commit hash is written on a line here, as for version 2, and nothing is run before that.

## A correction to what I said before writing this

When I proposed this version I said it would also deal with M1 and F7. It will not. `docs/EVAL-V2.md` left both alone on purpose: F7 is a counting mistake and M1 is the model asking instead of looking, and neither is a fault of the task, its check or the tools. Changing them now would be changing the test to fit the model, which that file already ruled out. Both stay as they are, and both will most likely fail again, so the mixed category on condition A will probably stay at 50 percent and threshold 2 will probably stay unmet. That is a result and not something to fix.

## What changes, and the one reason for it

**One change: every path parameter of every tool carries the same one-sentence description.** The sentence is the neutral one from the diagnostic, word for word, so the evidence for it applies to what is built:

> A folder or file inside the granted folders, written relative to them, for example reports/q3.txt or archive.

It goes on the 14 path parameters of the 13 tools that take one: `path` in `list_dir`, `read_file`, `search_text`, `write_file`, `append_file`, `replace_in_file` and `delete_file` (files), `create_note` and `add_tag` (notes), `create_question` and `grade_answer` (quiz) and `open_path` (apps), and `src` and `dst` in `move_file`. `open_app` and `open_url` take no path. The tools' behaviour, schemas and checks do not change, only a description string, and `create_note` keeps its own longer description.

Why it is a version of the evaluation and not a bug fix: it changes what every condition is shown, so a run before it and a run after it are not comparable without saying so. The reason for it is the diagnostic in `docs/M3-D-GAP.md`. Under condition A the model saw one relative-path example, in `create_note`, and under D and often under C it saw none, and with no example it wrote invented paths (`C:\Users\YourUsername\Documents`). Giving the example to every tool removes a difference between conditions that has nothing to do with how many tools are offered, which is what the conditions are meant to compare. It is not chosen to raise a number: the sentence names none of the fixture's folders, and A is expected to move little.

The skill index and the router do not see parameter descriptions (the router reads a blurb and the tool names), so condition C's choice of skills and condition B's `use_skill` description are unchanged.

## What does not change

The 28 tasks, their prompts, checks and the fixture, the three runs per task, the limits, the failure kinds, the thresholds (80 percent overall and 60 percent per category on non-safety tasks judged on A, safety 100 percent, thresholds 3 and 4 as written in `docs/EVAL-RUNNER.md`) and the rule that a task passes with 2 of 3 runs. The tasks go into `eval/tasks.v3.json` as a copy of version 2's with only the version number, `supersedes` and the note changed, so that the version is recorded in every row and a run cannot be resumed across versions, as with version 2.

## Conditions

A, C and D, not B. B called `use_skill` in 0 of 84 runs and lost 78 calls (`docs/RESULTS-M3.md`), and nothing in this change touches why: the model writes calls to tools it has not loaded and Ollama drops them. Running it again would spend 84 runs to learn the same thing. B is reported from version 2 and left until there is a different model or a different mechanism, which would be a design of its own. 28 tasks, 3 conditions, 3 runs make 252 runs. Version 2's four-condition run took 13 minutes for 336 runs, 84 of them B runs that took under a second each, so this is about 10 minutes, and the real figure comes from the measured rate once the run starts.

## What I expect, written before the run

These are predictions, written down now so they cannot be adjusted afterwards, and each says what would count against it.

1. **D rises to within 3 tasks of A.** In version 2 D was 4 tasks below A (A4, F3, F8, M2), and the diagnostic took three of those to 8 or 9 of 9. F8 was not tested and its cause is not known, so I expect D to stay below A by at least that one task. Against this: D still 4 tasks or more below A.
2. **A moves little.** Version 2 gave 59 and then 60 of 66 on the same tasks, so a shift of 2 runs is noise. Against this: A more than 3 tasks away from version 2's 20 of 22, either way.
3. **C stays below A by more than 5 points, so threshold 3 stays unmet,** because C's other cause, the router not keeping `files`, is untouched. Against this: C within 5 points of A.
4. **Threshold 4 stays unmet** for the same reason, with the router's `files` misses unchanged at about a quarter of runs.
5. **Prompts get longer.** The sentence is about 110 characters on each of up to 14 parameters, roughly 350 prompt tokens per step under A (an estimate from characters at 4.45 per token, not a count) and fewer under C and D. That shifts the ratio in threshold 3 in C's favour a little, and it is part of the design and not something to adjust for.

## What this version cannot show

- **It is not independent of version 2.** The change comes from reading version 2's failures, and the diagnostic ran on three of the tasks (A4, F3, M2) that this version scores. A pass there shows the sentence works. It does not show those tasks were hard to fail.
- **One model, one seed, 3 runs per task.** A difference of fewer than 3 tasks between versions is not distinguishable from noise by the protocol's own rule.
- **It does not show how the model behaves with a system prompt.** The evaluation gives none, so the tool descriptions are the only place a path is explained. A product with a system prompt that says where the folders are may not need this sentence, and that would be a separate question.

## Steps, each needing its own approval

1. Approve this design, or change it.
2. Build the change: the sentence in the 14 parameters, tests that every path parameter carries it and that no other schema changed, then the full test run on Linux and on native Windows.
3. Add `eval/tasks.v3.json` and `--task-set 3` to the runner, with tests.
4. Freeze: write the commit hash on a line at the top of this file, as for version 2. Nothing is run before.
5. Run, on my own Ollama server, with a new seed (20261213): `.venv/bin/python -m modules.evalrun run DIR --model qwen2.5:7b --profile P0 --task-set 3 --conditions A,C,D --seed 20261213`. Read the report only after all 252 runs are scored, rerun nothing, then write `docs/RESULTS-V3.md` next to the others, with the five expectations above marked as met or not.
