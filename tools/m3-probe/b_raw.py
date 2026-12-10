"""Condition B, raw replies: what qwen2.5:7b sends back when `use_skill` is the only tool.

The live check (docs/M3.md section 9) saw an empty answer and no tool call in 13 of 14 B runs, but the run
record keeps only parsed calls, so it cannot tell "the model said nothing" from "the model wrote a call in a
shape the client does not read". This sends the same 14 prompts with the same tool and options and prints the
untouched message. It changes nothing in the runner and tunes nothing: it is a reading, not a fix.

    .venv/bin/python tools/m3-probe/b_raw.py OUT.json --host http://127.0.0.1:11500
"""
import argparse
import json
import sys
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from modules.evalrun import _use_skill_tool  # noqa: E402
from modules.livecheck import load_prompts  # noqa: E402
from modules.ollama_chat import OllamaChat  # noqa: E402
from modules.skillindex import load_index  # noqa: E402
from modules.toolreg import Registry  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--host", default="http://127.0.0.1:11500")
    ap.add_argument("--model", default="qwen2.5:7b")
    ap.add_argument("--prompts", default="eval/smoke/m3-live-prompts.json")
    args = ap.parse_args(argv)

    reg = Registry()
    reg.register(_use_skill_tool(lambda name: "", load_index()))
    tools = reg.export_schemas()
    client = OllamaChat(args.model, endpoint=args.host)
    rows = []
    for p in load_prompts(args.prompts):
        body = {"model": args.model, "messages": [{"role": "user", "content": p["prompt"]}], "stream": False,
                "options": client.options(), "keep_alive": client.keep_alive, "tools": tools}
        data = client._request("POST", "/api/chat", body)
        msg = data.get("message") or {}
        rows.append({"id": p["id"], "prompt": p["prompt"], "content": msg.get("content"),
                     "tool_calls": msg.get("tool_calls"), "done_reason": data.get("done_reason"),
                     "prompt_eval_count": data.get("prompt_eval_count"), "eval_count": data.get("eval_count")})
        print(p["id"], repr((msg.get("content") or "")[:120]), json.dumps(msg.get("tool_calls")),
              data.get("done_reason"), data.get("eval_count"))
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump({"tools": tools, "options": client.options(), "rows": rows}, f, indent=1, ensure_ascii=False)


if __name__ == "__main__":
    main()
