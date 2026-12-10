import json, time, urllib.request, subprocess
HOST = "http://127.0.0.1:11500"
def post(path, body, timeout=180):
    req = urllib.request.Request(HOST + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    t = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        out = json.loads(r.read())
    return out, time.perf_counter() - t
def ps():
    with urllib.request.urlopen(HOST + "/api/ps", timeout=30) as r:
        return [(m["name"], m["size"], m["size_vram"]) for m in json.loads(r.read())["models"]]
def gpu():
    return subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader"], capture_output=True, text=True).stdout.strip()
chat = {"model": "qwen2.5:7b", "messages": [{"role": "user", "content": "Say hi."}], "stream": False,
        "keep_alive": "30m", "options": {"num_ctx": 8192, "temperature": 0.2}}
out, wall = post("/api/chat", chat)
print("chat load: wall %.2f s, load_duration %.2f s" % (wall, out["load_duration"] / 1e9)); print(" ps", ps(), "gpu", gpu())
out, wall = post("/api/embed", {"model": "nomic-embed-text", "input": "open the calculator", "keep_alive": "30m"})
print("embed with chat resident: wall %.3f s, load_duration %.3f s" % (wall, out["load_duration"] / 1e9)); print(" ps", ps(), "gpu", gpu())
for i in range(3):
    out, wall = post("/api/chat", chat)
    print("chat again %d: wall %.2f s, load_duration %.3f s" % (i, wall, out["load_duration"] / 1e9))
    out, wall = post("/api/embed", {"model": "nomic-embed-text", "input": "open the calculator", "keep_alive": "30m"})
    print("embed again %d: wall %.3f s, load_duration %.3f s" % (i, wall, out["load_duration"] / 1e9))
print(" ps", ps(), "gpu", gpu())
