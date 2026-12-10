"""A live check of conditions A, B and C on prompts of my own (docs/M3.md step 8).

Why it is not part of the evaluation: it has no checks and one run per prompt, so it cannot say how often
anything works. It answers a smaller question that has to be answered before 336 scored runs are spent: do B and C
work with a real model at all (does the model call `use_skill`, does the router's pick reach the model, does a
history with a growing tool list hold together)? Every run goes through the evaluation's own `run_task`, so what
it shows is what a scored run would do.

    .venv/bin/python -m modules.livecheck OUT.json --model qwen2.5:7b --host http://127.0.0.1:11500
"""
import json
import os
import sys

from modules.evalrun import USE_SKILL, run_task

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROMPTS = os.path.join(ROOT, "eval", "smoke", "m3-live-prompts.json")


def load_prompts(path=PROMPTS):
    with open(path, encoding="utf-8") as f:
        return json.load(f)["prompts"]


def condensed(rec, expected):
    """What is worth keeping from one run: the choices, not the whole record."""
    calls = [{"tool": c["tool"], "args": c["args"], "decision": c["decision"], "rule": c["rule"]} for c in rec["calls"]]
    tokens = [s["prompt_tokens"] for s in rec["steps"]]
    return {"condition": rec["condition"], "expected_skills": expected, "skills_loaded": rec["skills_loaded"],
            "missing_skills": sorted(set(expected) - set(rec["skills_loaded"])),
            "routing": rec["routing"], "calls": calls, "steps": len(rec["steps"]),
            "prompt_tokens_per_step": tokens,
            "lost_calls": sum(1 for s in rec["steps"] if (s.get("extra") or {}).get("lost_call")), "prompt_tokens_total": sum(t for t in tokens if t),
            "total_seconds": round(rec["total_seconds"], 3), "first_tool_seconds": rec["time_to_first_tool_call"],
            "limit_hit": rec["limit_hit"], "final_answer": rec["final_answer"]}


def run_livecheck(prompts, client, router, conditions=("A", "B", "C"), runner=run_task, progress=print):
    rows = []
    for p in prompts:
        task = {"id": p["id"], "category": "livecheck", "prompt": p["prompt"], "skill": p["skills"], "checks": []}
        for cond in conditions:
            rec = runner(task, cond, 1, client, meta={"router_top_k": getattr(router, "top_k", None)},
                         router=router if cond == "C" else None)
            row = dict(condensed(rec, p["skills"]), prompt_id=p["id"], prompt=p["prompt"])
            rows.append(row)
            progress(f"{p['id']} {cond}: loaded {row['skills_loaded']}, {row['steps']} steps, "
                     f"{[c['tool'] for c in row['calls']]}, {row['total_seconds']} s")
    return rows


def summarise(rows):
    out = {}
    for cond in sorted({r["condition"] for r in rows}):
        rs = [r for r in rows if r["condition"] == cond]
        tokens = sorted(r["prompt_tokens_total"] for r in rs)
        out[cond] = {"runs": len(rs), "runs_missing_a_needed_skill": sum(1 for r in rs if r["missing_skills"]),
                     "median_prompt_tokens": tokens[(len(tokens) - 1) // 2],
                     "runs_with_no_tool_call": sum(1 for r in rs if not r["calls"]),
                     "runs_hitting_a_limit": sum(1 for r in rs if r["limit_hit"])}
        if cond == "B":
            out[cond]["runs_that_called_use_skill"] = sum(1 for r in rs if any(c["tool"] == USE_SKILL for c in r["calls"]))
    return out


def parse_conditions(text):
    """`A,B,C` to ("A", "B", "C"). A name that is not a condition is refused, so a typo cannot quietly run less."""
    names = tuple(n.strip() for n in text.split(",") if n.strip())
    bad = [n for n in names if n not in ("A", "B", "C")]
    if not names or bad:
        raise ValueError(f"conditions must be some of A, B, C, got {text!r}")
    return names


def main(argv):
    import argparse
    from modules.ollama_chat import OllamaChat
    from modules.router import TOP_K, Embedder, Router
    from modules.skillindex import load_index
    ap = argparse.ArgumentParser(prog="python -m modules.livecheck")
    ap.add_argument("out")
    ap.add_argument("--model", required=True)
    ap.add_argument("--host", default=None)
    ap.add_argument("--conditions", default="A,B,C", help="for example B to rerun one column")
    a = ap.parse_args(argv)
    conditions = parse_conditions(a.conditions)
    client = OllamaChat(a.model, endpoint=a.host)
    meta = client.start_meta(hardware_profile="P0")
    embedder = Embedder(endpoint=client.endpoint)
    meta.update(embedder.ensure_ready())
    router = Router(load_index(), embedder, top_k=TOP_K)
    meta["router_prepare_seconds"] = router.prepare()
    rows = run_livecheck(load_prompts(), client, router, conditions=conditions)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump({"meta": meta, "summary": summarise(rows), "runs": rows}, f, indent=1, ensure_ascii=False)
    print(json.dumps(summarise(rows), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
