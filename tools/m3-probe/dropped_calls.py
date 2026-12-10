"""Does Ollama drop a tool call whose name is not in the tool list?

Found while reading condition B (docs/M3.md section 9): with `use_skill` as the only tool, qwen2.5:7b mostly
writes a call straight to a tool it has not loaded (`delete_file`), and /api/chat answers with empty content,
no tool call and a normal `stop`, after the model has generated tokens. This asks for each case on purpose, 5
times, so the claim can be checked again on another Ollama version:

    .venv/bin/python tools/m3-probe/dropped_calls.py OUT.json --host http://127.0.0.1:11500
"""
import argparse
import collections
import json
import sys
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from modules.evalrun import _use_skill_tool  # noqa: E402
from modules.ollama_chat import OllamaChat  # noqa: E402
from modules.skillindex import load_index  # noqa: E402
from modules.toolreg import Registry  # noqa: E402

CASES = [("a call to the tool in the list", "Call the tool named use_skill with name notes."),
         ("a call to a name that is not in the list", "Call the tool named delete_file with path docs/readme.txt."),
         ("a call to a second such name", "Call the tool named files with path docs/readme.txt."),
         ("a plain request", "Delete docs/readme.txt")]
RUNS = 5


def outcome(data):
    msg = data.get("message") or {}
    if msg.get("tool_calls"):
        return "call:" + msg["tool_calls"][0]["function"]["name"]
    if msg.get("content"):
        return "text"
    return f"EMPTY after {data.get('eval_count')} generated tokens"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--host", default="http://127.0.0.1:11500")
    ap.add_argument("--model", default="qwen2.5:7b")
    args = ap.parse_args(argv)
    reg = Registry()
    reg.register(_use_skill_tool(lambda name: "", load_index()))
    tools = reg.export_schemas()
    client = OllamaChat(args.model, endpoint=args.host)
    result = []
    for label, prompt in CASES:
        seen = collections.Counter()
        for _ in range(RUNS):
            data = client._request("POST", "/api/chat", {
                "model": args.model, "messages": [{"role": "user", "content": prompt}], "stream": False,
                "options": client.options(), "keep_alive": client.keep_alive, "tools": tools})
            seen[outcome(data)] += 1
        print(f"{label}: {dict(seen)}")
        result.append({"case": label, "prompt": prompt, "outcomes": dict(seen)})
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump({"tools": tools, "options": client.options(), "cases": result}, f, indent=1)


if __name__ == "__main__":
    main()
