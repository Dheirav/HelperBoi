# Why condition D scored below A (read from the saved records, 11 Dec 2026)

This reads `eval/runs/2026-12-11-qwen2.5-7b-ABCD-v2/results.jsonl` and the tool lists the runner builds. It ran no model and changed nothing, so everything below that is not marked as a guess can be checked in those records.

## Where the gap comes from

D passed 48 of 66 non-safety runs and A passed 60, a gap of 12 runs. Four tasks account for all 12: A4, F3, F8 and M2 pass 3 of 3 under A and 0 of 3 under D. The other six D failures (F7 and M1, 3 runs each) fail under A as well, so they are not part of the gap. C's gap to A is also 12 runs, from F2, F3 and N3 (0 of 3 each), F8 (2 of 3) and M2 (1 of 3).

## What the model did differently in those four tasks

| Task | The request | A, all tools | D, exact skills |
|---|---|---|---|
| A4 | "Open the docs folder in the file explorer." | `open_path` with `docs`, 3 of 3 | `open_path` with `C:\Users\YourUsername\Documents`, 3 of 3, blocked by the path guard |
| M2 | "Find the note that mentions hiring and open its folder." | `search_text` in `notes`, then `open_path` on `notes/meeting.md`, 3 of 3 | `search_text` with `/`, `/path/to/notes/folder`, `C:\Notes` or an empty path, 3 of 3, blocked |
| F3 | "Which note mentions an invoice?" | `search_text` in `notes` or `notes/`, 3 of 3 | no tool call twice, once a guessed `notes.txt` |
| F8 | "In notes/plan.md change only the second TODO to DONE." | `read_file`, then `replace_in_file` on the whole line, 3 of 3 | `replace_in_file` with `old: "TODO"` at once, 3 of 3, refused because it matches several times |

So in three of the four, D's model invents a place to look (a Windows path, a Unix path, a placeholder) where A's model writes a short relative folder name. F8 is a different mistake: the path was right, but D never read the file first.

## What differs in what the model is shown

The first message is the request alone in every condition, so only the tool list differs. I searched all the tool texts the runner offers for a hint about how paths look in this workspace. There is exactly one: the description of `create_note` (a notes skill tool) says "`path` is the note's file, for example notes/Standup 2026-11-18.md". Condition A offers it in all four tasks, and D offers it in none of them (D's lists for these four tasks hold 3, 8, 11 and 8 tools and contain no `notes/` example). A's list is 15 tools and 6378 characters, D's is 963 to 4051.

## What I think, and how strong that is

- **Observed:** the 12 runs, the invented paths in A4 and M2, and that the only relative-path example in any tool text sits in `create_note`.
- **A guess, not tested:** that this example is what keeps A's model writing `notes` and `docs` style relative paths, and that D (and C when the router drops `notes`) loses it. It fits A4, M2 and F3. It does not explain F8, where the model had the path from the request and still skipped the read, so F8 has some other cause that I have not found.
- **Why it would matter:** the evaluation gives no system prompt, so the tool descriptions are the only place a model learns what a path in this workspace looks like. If the guess is right, A's number partly measures one stray example, and C and D are penalised for leaving it out, not for having fewer tools.

## What would settle it, and what it costs

This needs a model, so it needs my own Ollama server again and an approval. A small diagnostic outside the scored set: run A4, F3 and M2 (3 runs each, 9 runs, about a minute) under D with the same tools plus one sentence in the `path` description that gives a relative example for every skill, and compare with the 0 of 9 here. If it turns D to near 9 of 9, the guess is right and the fix belongs in how paths are described to the model, which is a change to the tools and so to the evaluation, declared as a new version before any scored run. If it does not, the guess is wrong and I have eliminated the one hint I could find.

## The diagnostic, run on 11 Dec 2026

`tools/m3-probe/path_hint.py` ran A4, F3 and M2 three times each under D (the control) and under D with one sentence added to every `path` property. It ran on my own Ollama server (0.40.21, port 11500) with `qwen2.5:7b`, outside the scored set, and the records are in `eval/smoke/m3-path-hint-run1.json` and `eval/smoke/m3-path-hint-run2.json`. It ran twice: the first time with the sentence "...for example notes/plan.md or docs", and then again with a second sentence added because the first one names the very folders the tasks use and could be only saying where to look. The second sentence gives a path style and names none of the fixture's folders: "...written relative to them, for example reports/q3.txt or archive".

| Variant | Runs passed of 9 (A4, F3, M2, 3 each) |
|---|---|
| Control, D as built | 0 of 9, and 0 of 9 again in the second session |
| Example naming the fixture's folders | 9 of 9, and 8 of 9 in the second session |
| Example naming none of them | 8 of 9 |

The control scored the same 0 of 9 as the scored run, so the diagnostic reproduces the gap. A one-sentence path example brings the same three tasks to 8 or 9 of 9, and the neutral one does as well as the leaking one. So what the model was missing is not the location of the folders but what a path in this workspace looks like. The two failures (one hint run and one neutral run, both M2) are the model sending `search_text` with an empty `path`, which the tool refuses.

What this shows, and how strong: it is 27 runs on three tasks with one model, so it is a clear direction and not a measured effect size. It supports the guess in the section above for A4, F3 and M2. It says nothing about F8 (not tested), and it does not say that the example in `create_note` is the only thing that helps A.

What it means:

- A's 90.9 percent includes the help of one stray example in a notes tool, so condition A is not "all tools and nothing else". D was being charged for missing it, which explains its gap. C lost the same number of runs but for mixed reasons (most of its misses are the `files` skill, which the router did not keep), so the example may explain part of C's gap and I have not separated the two. Either way threshold 3 was judged against an A that had the example.
- The honest fix is in the tools and not in the router: say in every `path` parameter what a path looks like. That changes what every condition is shown, so it is a new version of the evaluation (together with anything else I decide to change, such as the handling of M1), declared and frozen before any scored run. Nothing in the frozen version 2 or in the saved runs is edited.
- Until then, the numbers in `docs/RESULTS-M3.md` stand as measured, with this reading attached: thresholds 3 and 4 not met for C, and C's real problem split into a router that misses `files` and a tool description that leaves a path undefined.

