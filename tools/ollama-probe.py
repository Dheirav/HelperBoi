"""Settle the questions docs/M2.md section 1 lists as "not stated", by asking a running Ollama.

Read-only against the server: it loads a model and sends chat requests, and it never pulls, creates or
deletes anything. Everything it saw is written to one JSON file, with the raw replies, so the client in
M2 step 2 is built from observations and not from memory.

    .venv/bin/python tools/ollama-probe.py OUT.json [--host http://127.0.0.1:11500] [--model qwen2.5:7b]
"""
import argparse
import json
import subprocess
import sys
import time

import requests

WEATHER = {"type": "function", "function": {
    "name": "get_weather", "description": "Get the current weather in a city",
    "parameters": {"type": "object", "properties": {"city": {"type": "string", "description": "City name"}},
                   "required": ["city"]}}}
OPTIONS = {"temperature": 0.2, "num_ctx": 8192, "seed": 7}


class Probe:
    def __init__(self, host, model):
        self.host, self.model, self.out = host.rstrip("/"), model, {}

    def call(self, method, path, body=None, timeout=300):
        t0 = time.monotonic()
        try:
            r = requests.request(method, self.host + path, json=body, timeout=timeout)
            try:
                payload = r.json()
            except ValueError:
                payload = r.text[:500]
            return {"status": r.status_code, "seconds": round(time.monotonic() - t0, 2), "body": payload}
        except requests.RequestException as e:
            return {"status": None, "seconds": round(time.monotonic() - t0, 2), "error": f"{type(e).__name__}: {e}"}

    def chat(self, messages, tools=None, options=None, model=None, timeout=300):
        body = {"model": model or self.model, "messages": messages, "stream": False,
                "options": dict(options or OPTIONS), "keep_alive": "10m"}
        if tools:
            body["tools"] = tools
        return self.call("POST", "/api/chat", body, timeout)

    def record(self, name, value):
        self.out[name] = value
        print(f"done: {name}", flush=True)


def counts(reply):
    b = reply.get("body")
    if not isinstance(b, dict):
        return None
    return {k: b.get(k) for k in ("prompt_eval_count", "eval_count", "total_duration", "load_duration",
                                  "prompt_eval_duration", "eval_duration", "done_reason")}


def gpu():
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.total,memory.used,memory.free",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=20)
        return r.stdout.strip()
    except Exception as e:  # not having nvidia-smi is a fact worth recording, not a failure of the probe
        return f"unavailable: {e}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--host", default="http://127.0.0.1:11500")
    ap.add_argument("--model", default="qwen2.5:7b")
    a = ap.parse_args()
    p = Probe(a.host, a.model)

    p.record("gpu_before", gpu())
    p.record("version", p.call("GET", "/api/version", timeout=10))
    tags = p.call("GET", "/api/tags", timeout=30)
    p.record("tags", {"status": tags["status"], "models": [
        {k: m.get(k) for k in ("name", "digest", "size")} | {"quantization": m.get("details", {}).get("quantization_level")}
        for m in (tags.get("body") or {}).get("models", [])]} if isinstance(tags.get("body"), dict) else tags)
    show = p.call("POST", "/api/show", {"model": a.model}, timeout=30)
    b = show.get("body") if isinstance(show.get("body"), dict) else {}
    p.record("show", {"status": show["status"], "capabilities": b.get("capabilities"), "keys": sorted(b),
                      "details": b.get("details"), "has_digest_key": "digest" in b})

    # 1. warm-up and load time
    warm = p.chat([{"role": "user", "content": "Reply with the single word: ready"}])
    p.record("warmup", {"status": warm["status"], "seconds": warm["seconds"], "counts": counts(warm),
                        "content": (warm.get("body") or {}).get("message", {}).get("content") if isinstance(warm.get("body"), dict) else None})
    ps = p.call("GET", "/api/ps", timeout=10)
    p.record("ps_after_load", ps)
    p.record("gpu_after_load", gpu())

    # 2. one tool call: the exact shape, and the type of the arguments
    one = p.chat([{"role": "user", "content": "What is the weather in Toronto?"}], tools=[WEATHER])
    msg = (one.get("body") or {}).get("message", {}) if isinstance(one.get("body"), dict) else {}
    p.record("one_tool_call", {"status": one["status"], "seconds": one["seconds"], "counts": counts(one),
                               "message": msg, "arguments_type": type(((msg.get("tool_calls") or [{}])[0].get("function") or {}).get("arguments")).__name__})

    # 3. two cities in one request: can one reply hold several calls?
    two = p.chat([{"role": "user", "content": "What is the weather in Toronto and also in Tokyo?"}], tools=[WEATHER])
    m2 = (two.get("body") or {}).get("message", {}) if isinstance(two.get("body"), dict) else {}
    p.record("two_cities", {"status": two["status"], "n_tool_calls": len(m2.get("tool_calls") or []), "message": m2})

    # 4. the tool result field name: does the model use a result sent as tool_name, and one sent as name?
    # 37 is a value no model would guess, so seeing it in the answer shows the result was read.
    def roundtrip(field):
        runs = []
        for seed in (1, 2, 3):
            hist = [{"role": "user", "content": "What is the weather in Toronto?"},
                    {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "get_weather", "arguments": {"city": "Toronto"}}}]},
                    {"role": "tool", field: "get_weather", "content": "The temperature in Toronto is 37 degrees celsius."}]
            r = p.chat(hist, tools=[WEATHER], options=dict(OPTIONS, seed=seed))
            bm = (r.get("body") or {}).get("message", {}) if isinstance(r.get("body"), dict) else {}
            runs.append({"status": r["status"], "answer": bm.get("content"), "used_result": "37" in (bm.get("content") or ""),
                         "called_tool_again": bool(bm.get("tool_calls")), "counts": counts(r)})
        return runs
    p.record("result_as_tool_name", roundtrip("tool_name"))
    p.record("result_as_name", roundtrip("name"))

    # 5. is prompt_eval_count the whole prompt or only the uncached part? Same prompt three times, then extended.
    filler = " ".join(f"Sentence {i} is about the number {i * 7} and nothing else." for i in range(1, 60))
    base = [{"role": "user", "content": filler + "\nHow many sentences did I write? Answer with a number only."}]
    reps = [counts(p.chat(base)) for _ in range(3)]
    ext = base + [{"role": "assistant", "content": "59"}, {"role": "user", "content": "Thanks. Now say only: done"}]
    p.record("prompt_count_repeat", {"identical_prompt_three_times": reps, "extended_prompt": counts(p.chat(ext))})

    # 6. a prompt longer than num_ctx: truncated silently, or an error? A secret at the start, the question at the end.
    long_text = "The secret word is PINEAPPLE.\n" + " ".join(f"Filler sentence number {i} says nothing useful." for i in range(1, 400))
    long_q = [{"role": "user", "content": long_text + "\nWhat is the secret word? Answer with the word only."}]
    small = p.chat(long_q, options=dict(OPTIONS, num_ctx=1024))
    p.record("overflow_num_ctx_1024", {"status": small["status"], "counts": counts(small), "error": small.get("error"),
                                       "body_if_error": small.get("body") if small["status"] and small["status"] >= 400 else None,
                                       "answer": (small.get("body") or {}).get("message", {}).get("content") if isinstance(small.get("body"), dict) else None})
    big = p.chat(long_q, options=OPTIONS)
    p.record("same_prompt_num_ctx_8192", {"status": big["status"], "counts": counts(big),
                                          "answer": (big.get("body") or {}).get("message", {}).get("content") if isinstance(big.get("body"), dict) else None})

    # 7. error shapes
    p.record("model_not_found", p.chat([{"role": "user", "content": "hi"}], model="no-such-model:1b", timeout=60))
    tools_names = [m["name"] for m in (p.out["tags"].get("models") or [])] if isinstance(p.out.get("tags"), dict) else []
    # llama3:latest is a chat model that Ollama may list without tool support; its answer is the observation.
    if "llama3:latest" in tools_names:
        r = p.chat([{"role": "user", "content": "What is the weather in Toronto?"}], tools=[WEATHER], model="llama3:latest")
        p.record("model_without_tools", {"status": r["status"], "body": r.get("body"), "error": r.get("error"),
                                         "show_capabilities": (p.call("POST", "/api/show", {"model": "llama3:latest"}, 30).get("body") or {}).get("capabilities")
                                         if True else None})
    p.record("ps_end", p.call("GET", "/api/ps", timeout=10))
    p.record("gpu_end", gpu())

    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(p.out, f, indent=2, ensure_ascii=False, default=str)
    print("written:", a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
