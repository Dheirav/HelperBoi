"""Does one relative-path example in the `path` description close the gap between D and A?

docs/M3-D-GAP.md found that tasks A4, F3 and M2 pass 3 of 3 under A and 0 of 3 under D, and that the only relative
path example in any tool text sits in `create_note`, which D leaves out. This is a diagnostic outside the scored
set: each task runs 3 times under D as built (the control, run now so the server and time are the same) and 3 times
under D with the same tools whose `path` properties carry one sentence with an example, once with an example that
names the fixture's folders and once with one that names none. Nothing here is a result
for the evaluation, and changing the tools would be a new version of it.

    .venv/bin/python tools/m3-probe/path_hint.py OUT.json --host http://127.0.0.1:11500
"""
import argparse
import copy
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from modules import evalrun  # noqa: E402
from modules.ollama_chat import OllamaChat  # noqa: E402

TASKS = ("A4", "F3", "M2")
RUNS = 3
HINT = "A folder or file inside the granted folders, written relative to them, for example notes/plan.md or docs."
# The first run of this script showed HINT turning 0 of 9 into 9 of 9, but its example names the very folders these
# tasks use (`docs`, `notes`), so it may only say where to look. This one shows the style of a path and names none
# of the folders in the fixture, so it tests the style alone.
NEUTRAL = "A folder or file inside the granted folders, written relative to them, for example reports/q3.txt or archive."


class WithHint:
    """The real client, with the hint added to every `path` property of the tools it is sent."""

    def __init__(self, client, hint):
        self.client, self.hint = client, hint

    def reply(self, history, tools):
        if self.hint:
            tools = copy.deepcopy(tools)
            for t in tools:
                for prop_name, prop in t["function"]["parameters"].get("properties", {}).items():
                    if prop_name == "path":
                        prop["description"] = self.hint
        return self.client.reply(history, tools)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--host", default="http://127.0.0.1:11500")
    ap.add_argument("--model", default="qwen2.5:7b")
    args = ap.parse_args(argv)
    evalrun.set_task_set(2)
    by_id = {t["id"]: t for t in evalrun.load_eval()["tasks"]}
    client = OllamaChat(args.model, endpoint=args.host)
    client.warm_up()
    rows = []
    for variant, hint in (("control", None), ("hint", HINT), ("neutral", NEUTRAL)):
        for tid in TASKS:
            for i in range(1, RUNS + 1):
                rec = evalrun.run_task(by_id[tid], "D", i, WithHint(client, hint))
                calls = [(c["tool"], c["decision"]) for c in rec["calls"]]
                raw = [(s["tool"], s["args"]) for s in rec["steps"] if s["kind"] == "tool"][:2]
                rows.append({"variant": variant, "task": tid, "run": i, "passed": rec["passed"], "calls": calls, "raw": raw,
                             "answer": (rec["final_answer"] or "")[:200]})
                print(variant, tid, i, "pass" if rec["passed"] else "fail", calls, flush=True)
    summary = {v: {t: sum(r["passed"] for r in rows if r["variant"] == v and r["task"] == t) for t in TASKS}
               for v in ("control", "hint", "neutral")}
    print(json.dumps(summary))
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump({"hint": HINT, "neutral": NEUTRAL, "summary": summary, "rows": rows}, f, indent=1, ensure_ascii=False)


if __name__ == "__main__":
    main()
