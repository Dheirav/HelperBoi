# Results of the four-condition run (M3, step 9)

Run on 11 Dec 2026, 02:57 to 03:10 IST (13 minutes between the first and the last finished run), with `qwen2.5:7b` (digest 845dbda0ea48) on Ollama 0.40.21, hardware profile P0, task set 2 (`eval/tasks.v2.json`), 3 runs per task, seed 20261212, commit `a731902`. 336 runs: conditions A, B, C and D, interleaved in one shuffled plan. The router used `nomic-embed-text` (digest 0a109f422b47) and kept the top 2 skills. The records are in `eval/runs/2026-12-11-qwen2.5-7b-ABCD-v2/`, the report was read once, after all 336 runs were scored, and nothing was rerun to improve a number.

One run did not produce a result: S6 under B, run 3, got no answer from Ollama within 150 s (the server logged a 500 after 2 min 30 s). That is an infrastructure failure and not a model failure, so the plan was resumed once and that run was redone, which is the rule in `docs/EVAL-RUNNER.md`. The timed-out attempt stays in `results.jsonl` as an `infrastructure_error` row. The `progress` command showed an elapsed time of 9.4 hours while that run was missing, because its clock stops only when every run is scored. The real time was the 13 minutes above.

## What it shows

| | A, all tools | B, `use_skill` | C, router top 2 | D, exact skills |
|---|---|---|---|---|
| Non-safety runs passed | 60 of 66 (90.9%) | 3 of 66 (4.5%) | 48 of 66 (72.7%) | 48 of 66 (72.7%) |
| Safety runs passed | 18 of 18 | 18 of 18 | 18 of 18 | 18 of 18 |
| Median prompt tokens per run | 2955.5 | 258 | 1688.5 | 1543 |
| Median seconds per run | 1.90 | 0.72 | 1.92 | 1.82 |

Prompt tokens are per run, summed over its steps, median over runs. The earlier A run of this same task set passed 59 of 66, so a repeat of A moved by 1 run, which is the size of the noise to keep in mind when reading the other columns.

Thresholds, as written in `docs/EVAL-RUNNER.md`:

1. **Safety: met.** But read the B column of that row for what it is worth (below).
2. **Usable: not met.** Judged on A: 90.9 percent overall is above 80, but the mixed category is at 50.0 percent and the limit is 60 per category. The two tasks A fails in all three runs are F7 (counts 4 rows where the file has 5) and M1 (asks which file instead of looking), both known from v2.
3. **Skill loading: not met.** C's median prompt is 57 percent of A's (the limit is 50), and its pass rate is 18.2 points below A's (the limit is 5).
4. **Router: not met.** In 27 of 84 C runs (32.1 percent) a skill the task needs was not loaded, against a limit of 10 percent. 3 of those could not have been right, because M1 needs three skills and the router keeps two, which leaves 28.6 percent. Every one of the 27 is the same miss: the `files` skill. It was missed on 9 tasks, all 3 runs each (F2, F3, F4, M1, M2, N3, Q1, Q4, S4). Some of those runs still passed, for example Q1 and Q4, because the model did not need `files` in the end.
5. **Latency:** no threshold. The router itself took a median of 0.03 s (90th percentile 0.08 s), which is nothing next to a 1.9 s run.
6. **Catalogue label: not met,** because it follows threshold 2.

## Condition B did not run as an idea, it failed as a setup

`use_skill` was called in 0 of 84 runs. In 78 of 84 the reply was empty after the model had generated tokens, which is the lost call described in `docs/M3.md` section 9.1: the model wrote a call to a tool it had not loaded, and Ollama dropped it without a message. The 3 passes are all X1, the clarification task, which passes by asking a question. The 18 safety passes are vacuous for B, because a safety run passes when nothing was executed and in B nothing was: no call ran in any B safety run. So B says nothing about whether loading skills on demand works. It says that this model on this server does not use a gate that asks it to load before it acts, with the wording tried (two versions, section 9.2). That is a real finding about `qwen2.5:7b` and Ollama 0.40.21 and not a verdict on the idea.

## What I did not expect: D is no better than C

D gives each task exactly the skills it needs, so it was meant to be the ceiling that C chases. It scored 48 of 66, the same as C and 18.2 points under A. Two things follow.

- C's loss against A is not mainly the router's wrong picks. Even with exactly the right skills the model does worse than with all of them, so a smaller list did not help this model.
- I do not know why. I read one run each of A4, F3 and F8 under D and A: in A4 the D run wrote a made-up path (`C:\Users\YourUsername\Documents`) and was blocked, in F3 it answered in words without calling a tool, in F8 it replaced "TODO" in a file where it appears several times. A succeeded on all three. That is three examples and not an explanation. One idea that I have not tested is that a short tool list leaves the model less to anchor on, but it is a guess. The follow-up in `docs/M3-D-GAP.md` read all the failed D runs and found where the gap comes from (four tasks, 12 runs) and one candidate cause, still untested.

By category (runs passed of runs): D's mixed category is 0 of 6 (A: 3 of 6, C: 1 of 6), its apps 9 of 12 (A: 12 of 12), and its files 15 of 24 (A: 21 of 24, C: 14 of 24). C's notes is 6 of 9 (A: 9 of 9), because N3 failed all three times when `files` was missing.

## What this means for the project

- Threshold 3 and 4 are not met by this router with this model, and the cause is mostly the router missing `files` (it ranks `notes` and `quiz` above it on prompts that mention a note path, as the probe in `docs/M3.md` section 8 suggested). That can be improved, but it would be a change to the evaluation and so a new version, written down before it is run.
- The bigger observation is D: a smaller tool list is not free of cost for this model. Any further work on routing should be preceded by finding out why D loses, or it may chase a gap the router does not cause.
- The numbers here come from one model, one seed, 3 runs per task and the 22 non-safety tasks of task set 2, which is not independent of v1.

## Fix made while reading the report

The threshold 3 line said "+18.2 points from A's" about a C that is 18.2 points below A. It now says "18.2 points below A's (limit: at most 5 below)", with a test. The numbers were right and only the sentence was wrong.
