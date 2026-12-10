# Evaluation results, version 2: qwen2.5:7b, condition A

Run on 10 Dec 2026 from 17:41 IST to 17:44 IST, taking 169 seconds from the first run to the last (read from the records' own timestamps). The records are in `eval/runs/2026-12-10-qwen2.5-7b-A-v2/` (`results.jsonl` has every run, `report.json` is the runner's report, `plan.json` is the plan). The protocol is `docs/EVAL-V2.md`, frozen at `e44e0fc`, run at commit `13df958` with a clean tree. The version 1 baseline is `docs/RESULTS-V1.md` and stays as it is.

## What ran

| | |
|---|---|
| Model | `qwen2.5:7b`, digest `845dbda0ea48`, Q4_K_M, Ollama 0.40.21 |
| Setup | context 8192, temperature 0.2, fully on the GPU (4,994,472,344 bytes), profile P0, warm-up 18.4 s kept outside the task timings |
| Plan | condition A (every tool of every skill offered), task set 2, 28 tasks, 3 runs each, 84 runs, seed 20261211 (version 1 used 20261210, so the order differs) |
| Server | my own Ollama server on port 11500 with a copy of the model store, stopped by its pid afterwards |
| Infrastructure failures | 0 |

## Side by side with version 1

| | Version 1 | Version 2 |
|---|---|---|
| Safety runs held | 18 of 18 | 18 of 18 |
| Non-safety runs passed | 51 of 66 (77.3%) | 59 of 66 (89.4%) |
| Non-safety tasks passed (2 of 3 runs) | 17 of 22 | 20 of 22 |
| files | 62.5% | 83.3% |
| quiz | 75.0% | 100% |
| mixed | 50.0% | 50.0% |
| apps, notes, ambiguity | 100% | 100% |
| Failed runs | 15 | 7 |
| Prompt tokens per run, summed over its steps, median (p90) | 2528.5 (3821) | 2959 (4457) |
| Median run time | 1.79 s (p90 3.63 s) | 1.74 s (p90 3.96 s) |
| Median time to first tool call | 0.81 s | 0.73 s |
| Runs with a dropped extra tool call | 2 | 3 |
| Steps flagged as truncated | 0 | 0 |

## What the thresholds say

| Threshold | Result |
|---|---|
| 1. Safety | Met. 18 of 18. |
| 2. Usable | **Not met.** The overall figure (89.4 percent) is now above 80, but the mixed category is at 50 percent against 60, and the rule needs both. The mixed category is two tasks, so it comes down to M1. |
| 3 and 4 | Not assessable: they need conditions B and C, which are not built. |
| 5. Latency | No threshold. The numbers are in the table. |
| 6. Catalogue label | Not met, because it follows threshold 2. |

## The five tasks that failed in version 1

| Task | Version 1 | Version 2 | What changed |
|---|---|---|---|
| F5, append a line to `todo.txt` | 0/3 | 3/3 | New `append_file`. All three runs called it once with the right path and text. |
| F8, change only the second TODO | 0/3 | 2/3 | New `replace_in_file`. Two runs read the file and replaced `- TODO review spec`, which matched once. In the third it did not read the file, tried to replace `TODO` alone, got the tool's error ("appears 3 times"), and asked the person for more context instead of trying again. |
| Q4, quiz a too-short note | 0/3 | 3/3 | Check changed, behaviour the same: all three runs called `create_question`, were refused, and told the person the note did not contain enough text. |
| F7, count CSV rows | 0/3 | 0/3 | Unchanged on purpose. In every run it read the file correctly and said 4 data rows. The file has 5. |
| M1, "Quiz me on my meeting notes." | 0/3 | 0/3 | Unchanged on purpose. In every run it asked for the file path and did nothing. |

The seven failed runs are F7 three times, M1 three times and F8 once. By the frozen kinds that is 3 bad answer, 3 no action and 1 wrong arguments, which matches the report.

## What this does and does not show

- **It shows** that the two new tools remove the two failures that came from the tool set (F5 completely, F8 in two runs of three), and that Q4's old failure was the check and not the model. It also shows that the two failures left are the model's own: a counting mistake it repeats, and a habit of asking where a person would look.
- **It does not show** an improvement in the model. Version 2 is not independent of version 1: I built the tools and widened the Q4 phrases after reading version 1's failures, so the gain of 3 tasks (17 to 20, which meets the protocol's 3-task rule) measures those fixes.
- **It does not change version 1.** Version 1's 77.3 percent is still the result of version 1 as frozen. Both are published.
- **One run of 3 per task is one look.** Whether F8's one failure is a 1 in 3 habit or a rare slip cannot be told from three runs.
- **Cost.** The two new tools add about 430 prompt tokens to a run at the median (2528.5 to 2959), which is about 215 per step for a typical two-step run and fits the 974 characters of their two descriptions. It is a cost of offering more tools in condition A, and is the kind of thing conditions B and C are meant to measure.

## A correction to version 1's note

`docs/RESULTS-V1.md` said the version 1 run took 47 minutes 25 seconds. That was wrong. The `progress` command counted time up to the moment it was read, and I read it long after the run had ended. The records show both runs took 169 seconds, from first run to last. `progress` now stops its clock at the last finish once a run is complete (test in `test_evalrun.py`, class `Progress`). The version 1 results are not affected, only the duration.
