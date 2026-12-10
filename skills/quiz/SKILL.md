# quiz

Quiz the user on one of their notes, and grade an answer against it. This is the M2 slice (`docs/M2.md`,
decision 3): fill-in-the-blank questions and key-term grading, with no model inside either tool.

| Tool | Tier | What it does |
|---|---|---|
| `create_question` | 0 | Make 1 to 10 fill-in-the-blank questions from a note, each with its answer and the sentence it came from |
| `grade_answer` | 0 | Compare an answer with the best matching passage of a note and return correct, incorrect or unclear |

Requires: nothing. Both read one note and store nothing.

What it does not do: write short-answer questions with a model (M5), judge an answer that is in between (M5),
schedule reviews or keep a history (`docs/QUIZ.md`). `grade_answer` is a heuristic: it accepts an answer that is a
correct part of the passage, and it cannot see a negation. It says "unclear" when the overlap is in between, and
the right response is to tell the person that and show the passage, not to pick a side.

A note with fewer than two usable sentences (a usable one has at least 4 words and 20 characters) is refused with
"Not enough material", and no question is made.

Risk: both return sentences from the note, so after either runs, changes ask first for the rest of the session,
as after `read_file`.
