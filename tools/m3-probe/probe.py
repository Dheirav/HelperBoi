import json, re, time, math, urllib.request, sys
HOST = "http://127.0.0.1:11500"
def post(path, body, timeout=120):
    req = urllib.request.Request(HOST + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    t = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        out = json.loads(r.read())
    return out, time.perf_counter() - t
def get(path):
    with urllib.request.urlopen(HOST + path, timeout=30) as r:
        return json.loads(r.read())

M = "nomic-embed-text"
print("== show")
show, _ = post("/api/show", {"model": M})
print({k: show.get(k) for k in ("capabilities", "details")})
print("template:", repr(show.get("template"))[:200], "| params:", repr(show.get("parameters"))[:200])
print("model_info keys:", [k for k in show.get("model_info", {}) if "context" in k or "embedding" in k])

print("== cold then warm single embeds")
for i in range(4):
    out, wall = post("/api/embed", {"model": M, "input": "open the calculator"})
    print(i, "wall %.3f s" % wall, "load_duration %.3f s" % (out.get("load_duration", 0) / 1e9),
          "total %.3f s" % (out.get("total_duration", 0) / 1e9), "dims", len(out["embeddings"][0]),
          "prompt_eval_count", out.get("prompt_eval_count"))
print("== batch of 4 and a long input")
out, wall = post("/api/embed", {"model": M, "input": ["a", "b", "c", "d"]})
print("batch wall %.3f s, vectors %d" % (wall, len(out["embeddings"])))
long = "word " * 20000
try:
    out, wall = post("/api/embed", {"model": M, "input": long})
    print("long input: HTTP ok, wall %.3f, prompt_eval_count %s" % (wall, out.get("prompt_eval_count")))
except Exception as e:
    print("long input error:", e)
try:
    out, wall = post("/api/embed", {"model": M, "input": ""})
    print("empty input:", len(out["embeddings"]), "vectors")
except Exception as e:
    print("empty input error:", repr(e)[:200])
print("== ps after embed only")
print(json.dumps([{k: m[k] for k in ("name", "size", "size_vram")} for m in get("/api/ps")["models"]]))
