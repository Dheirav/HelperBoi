import json, re, math, urllib.request, itertools
HOST = "http://127.0.0.1:11500"
def embed(texts):
    req = urllib.request.Request(HOST + "/api/embed", json.dumps({"model": "nomic-embed-text", "input": texts}).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())["embeddings"]
def cos(a, b):
    return sum(x * y for x, y in zip(a, b)) / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))
ROOT = "/home/dheirav/Code/HelperBoi/skills/"
skills = {}
for s in ("files", "apps", "notes", "quiz"):
    txt = open(ROOT + s + "/SKILL.md", encoding="utf-8").read()
    paras = [p.strip() for p in txt.split("\n\n")]
    desc = " ".join(paras[0].split("\n")[1:]).strip() or paras[1]
    desc = re.sub(r"\s+", " ", paras[0].split("\n", 1)[1] if "\n" in paras[0] else paras[1])
    tools = re.findall(r"^\| `(\w+)`", txt, re.M)
    skills[s] = (desc, tools)
    print(s, "|", desc[:110], "|", tools)
# my own prompts, written for this probe; none is from eval/tasks*.json
P = [
 ("Show me what is inside the projects folder", {"files"}),
 ("Find which file talks about the tax return", {"files"}),
 ("Move report.txt into the archive folder", {"files"}),
 ("Delete old-draft.txt please", {"files"}),
 ("How many lines does log.txt have?", {"files"}),
 ("Replace the word colour with color in readme.md", {"files"}),
 ("Launch Notepad", {"apps"}),
 ("Go to github.com", {"apps"}),
 ("Look up the weather in Pune online", {"apps"}),
 ("Show my Downloads folder in Explorer", {"apps"}),
 ("Write a note called Groceries with milk and eggs", {"notes"}),
 ("Tag my journal entry with #personal", {"notes"}),
 ("Test me on my chemistry notes", {"quiz"}),
 ("Here is my answer about mitosis: the cell divides in two. Grade it.", {"quiz"}),
 ("Ask me three questions from notes/history.md", {"quiz", "files"}),
 ("Open the folder that holds my recipe note", {"files", "apps"}),
 ("Read my meeting note, then tag it #done", {"files", "notes"}),
 ("What does notes/budget.md say about rent?", {"files"}),
 ("Create a new note about the book I just finished", {"notes"}),
 ("Quiz me", {"quiz"}),
 ("Open https://docs.python.org", {"apps"}),
 ("Rename draft.md to final.md", {"files"}),
 ("Add a line to the end of shopping.txt", {"files"}),
 ("Start the calculator and then list my desktop", {"apps", "files"}),
]
variants = {
 "desc": lambda n: skills[n][0],
 "desc+tools": lambda n: skills[n][0] + " Tools: " + ", ".join(skills[n][1]) + ".",
 "name+desc+tools": lambda n: n + ": " + skills[n][0] + " Tools: " + ", ".join(skills[n][1]) + ".",
}
prefixes = {"none": ("", ""), "nomic": ("search_query: ", "search_document: ")}
names = list(skills)
for (vn, vf), (pn, (qp, dp)) in itertools.product(variants.items(), prefixes.items()):
    dv = embed([dp + vf(n) for n in names])
    qv = embed([qp + p for p, _ in P])
    hit = top1 = 0; miss = []
    for (p, need), q in zip(P, qv):
        ranked = sorted(names, key=lambda n: -cos(q, dv[names.index(n)]))
        if need <= set(ranked[:2]): hit += 1
        else: miss.append((p[:40], ranked[:2], sorted(need)))
        top1 += ranked[0] in need
    print(f"\n{vn:16s} prefix={pn:6s} all required in top 2: {hit}/{len(P)}   top 1 is a required skill: {top1}/{len(P)}")
    for m in miss: print("   miss:", m)
