# Follow-up requests in the CLI (design, 2026-12-15)

## The problem

Each line typed at the prompt starts a new conversation for the model. After "create a note called ideas" the line "now add a second heading to it" reaches a model that has never seen the first, so it cannot know what "it" is. This was seen on 2026-12-15 and left alone then (NEXT.md, Fixed).

## Why it needs a design and not just a list that grows

The loop is the thing the evaluation measures. Its first message is the request alone, with no system prompt, so the numbers describe exactly that. Any change to what the model is shown is a change to something nobody has measured (the header of `modules/agent_loop.py` says so). Two facts follow.

1. **The first request of a session must stay exactly what it is today.** Only a request that comes after an earlier one may differ, and that case has never been measured. It is reported as unmeasured, here and in the README.
2. **The context is small.** `num_ctx` is 8192, and the loop stops with "the conversation grew too long" when Ollama cuts a prompt. Tool results can be 7000 characters each (`notes/big.txt` in the tests), so carrying whole tool histories forward would hit that limit within two or three requests.

## What is carried, and what is not

**Carried: each earlier request and the model's final answer to it, as plain text.** That is enough for "now add a heading to it", because the answer to the first request names what was made ("Created notes/ideas.md").

**Not carried: tool calls and their results.** They are large, they are in the audit log anyway, and a model that needs a file's content again can read it again. Not carrying them also means a file's text from an earlier read is not replayed into later requests without being read again.

**Not stored: a request that did not end in an answer.** A step limit, a time limit, a halted loop or a context overflow produces a sentence from the harness and not from the model, and replaying it as if the model had said it would teach the next request a wrong picture.

**Limits:** the last 6 exchanges and at most 6000 characters in all (about 1500 tokens, a fifth of the context, by the 4 characters per token rule used elsewhere in the docs, an estimate and not a count). Older exchanges are dropped first. One answer is cut to 1500 characters with a marker, so a long listing cannot push everything else out.

## What stays the same

- The tool list, the broker, the taint rule, the asking and undo. Taint is a property of the broker, which already lives for the whole session, so following up does not clear it.
- A request that is not for the agent (a command word, `grant`, an app action) is not added to the conversation, because the model never saw it.
- `new` starts a fresh conversation. It is one whole word, like the other commands.

## What this does not show

- Whether the model does better, worse or the same on a follow-up than on a first request. Nothing in the evaluation covers it. A live check on 2026-12-15 is a demonstration and not a measurement.
- The effect on the pass rate of the 28 tasks is none by construction, because each runs as a first request, and `test_agent_loop` checks that the first message is still the request alone.
