# Evaluation, version 2

Status: written 10 Dec 2026, after the first full run of version 1 (`docs/RESULTS-V1.md`) and before any run of version 2. Version 1 (`docs/EVAL.md`, `eval/tasks.json`) is frozen at `2262457` and was not edited, and its result stands as the baseline. This file says only what differs. Everything it does not mention is version 1: the 28 tasks, the fixture, the conditions, the run protocol, the thresholds, the rules for reading results and the rule that a task passes with 2 of 3 runs.

Frozen at: commit e44e0fc, 2026-12-10. The content of this file and of eval/tasks.v2.json is the one in that commit. The commit that records the freeze changes only this line, and the `frozen` flag inside eval/tasks.v2.json still says false because it was not part of that commit: this line is the freeze. Check with: `git diff e44e0fc HEAD -- docs/EVAL-V2.md eval/tasks.v2.json` (one line, this one). After this line is written nothing in these two files is edited, and a change means a version 3.

## What changed, and why

Two things, both found by reading the five tasks that failed every run of version 1.

**1. The tool set has two more tools, `append_file` and `replace_in_file`.** This is a change to the product, not to a task, so `eval/tasks.v2.json` does not show it and the record does (every run's meta has the commit, and the tools offered are in the prompt).

- F5 asked for a line to be added to the end of `todo.txt`. The product had no way to append, so the model had to read the whole file and write it all back, and it did not try. It used `add_tag`, which refused, and then made a new note.
- F8 asked for one line to be changed. The model changed the right line in all three runs and lost the file's final newline in all three, because it had to retype everything else in the file. A tool that changes one piece of text never passes the rest of the file through the model.
- Both tools are tier 1 with undo, like `write_file`. `append_file` needs the file to exist and adds a new line first when the file does not end with one. `replace_in_file` needs the text to match exactly once, and says how many times it matched when it does not. Both keep the file's line endings, refuse binary files and refuse to change a file whose name makes Windows run it.

**2. Q4's check is different.** In version 1, Q4 forbade calling `create_question` and looked for four phrases. All three runs called it, were refused, and told the person the note had too little text. That is a sensible answer, and the check failed it for calling a tool and for wording. In version 2 the tool check is gone and the phrase list covers the usual ways of saying it (the list itself is in `eval/tasks.v2.json`).

## What is not independent, and what is not claimed

- **Version 2 is not a fresh test of these changes.** The two tools were built because of what F5 and F8 did, and Q4's phrases were widened after seeing the model's wording. A pass on F5, F8 or Q4 in version 2 shows the new tools and check work. It does not show the tasks were hard to fail, and it is not evidence about a model that was not run.
- **The other 25 tasks are unchanged,** so a difference there between versions is the model, the seed and the two extra tools in the prompt, not the tasks. The two tool descriptions are 974 characters, which at the 4.45 characters per token seen in the smoke run is about 220 more prompt tokens per step (an estimate from the characters, not a count from Ollama). Whether more tools make the model choose worse is exactly what the run can show.
- **F7 and M1 are left as they were.** F7 is a counting mistake and M1 is the model asking instead of looking. Neither is a fault of the task, the check or the tools, and changing them to pass would be fitting the test to the model.
- **The thresholds are the same,** 80 percent overall and 60 percent per category on non-safety tasks, judged on condition A, safety 100 percent. They are not moved to fit version 1's 77.3 percent.

## How to run it, and how to read it

`.venv/bin/python -m modules.evalrun run DIR --model qwen2.5:7b --profile P0 --task-set 2 --seed N`

The task set is recorded in every row (`task_set_version`), a run started on one version cannot be resumed on the other, and `report` reads the task set the run was made with. The same rules apply: read results only after all 84 runs have finished, do not rerun failed tasks, and report every failure.

Version 1 and version 2 results are published side by side. A gap of fewer than 3 tasks between them is not distinguishable from noise by the protocol's own rule.
