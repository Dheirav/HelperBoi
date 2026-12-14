"""The live-check helper (modules/livecheck.py), with scripted models: that it runs each prompt under each
condition through run_task, gives the router only to C, and condenses and summarises what it saw."""
import json
import os
import unittest

from modules.evalrun import Final, ScriptedModel, ToolCall
from modules.livecheck import PROMPTS, condensed, load_prompts, parse_conditions, run_livecheck, summarise
from modules.router import Routing


class Router:
    top_k = 2

    def __init__(self, skills):
        self.skills, self.asked = tuple(skills), []

    def route(self, request):
        self.asked.append(request)
        return Routing(skills=self.skills, scores={s: 1.0 for s in self.skills}, seconds=0.01)


class Models:
    """One scripted model per run: reads the file under A and C, loads files first under B."""

    def __call__(self, task, cond, run, client, meta=None, router=None):
        from modules.evalrun import run_task
        steps = [ToolCall("list_dir", {"path": "docs"}), Final("done")]
        if cond == "B":
            steps = [ToolCall("use_skill", {"name": "files"})] + steps
        return run_task(task, cond, run, ScriptedModel(steps), meta=meta, router=router)


class Prompts(unittest.TestCase):
    def test_the_prompts_file_has_unique_ids_and_valid_skills_and_none_is_an_evaluation_task(self):
        prompts = load_prompts()
        self.assertEqual(len({p["id"] for p in prompts}), len(prompts))
        self.assertTrue(all(set(p["skills"]) <= {"files", "apps", "notes", "quiz"} for p in prompts))
        taken = set()
        for name in ("tasks.json", "tasks.v2.json"):
            # Built from the folder, not by replacing text in the path: on Windows the
            # separators are backslashes, so a text replace silently opened the prompts file.
            with open(os.path.join(os.path.dirname(os.path.dirname(PROMPTS)), name), encoding="utf-8") as f:
                taken |= {t["prompt"].strip().lower() for t in json.load(f)["tasks"]}
        self.assertEqual([p["id"] for p in prompts if p["prompt"].strip().lower() in taken], [])


class Running(unittest.TestCase):
    def test_every_prompt_runs_under_every_condition_and_only_c_gets_the_router(self):
        router = Router(["files", "apps"])
        prompts = [{"id": "T1", "prompt": "List the docs folder.", "skills": ["files"]},
                   {"id": "T2", "prompt": "Open the calculator.", "skills": ["apps"]}]
        lines = []
        rows = run_livecheck(prompts, None, router, runner=Models(), progress=lines.append)
        self.assertEqual([(r["prompt_id"], r["condition"]) for r in rows],
                         [(p, c) for p in ("T1", "T2") for c in ("A", "B", "C")])
        self.assertEqual(router.asked, ["List the docs folder.", "Open the calculator."])
        self.assertEqual(len(lines), 6)
        by = {(r["prompt_id"], r["condition"]): r for r in rows}
        self.assertEqual(by[("T1", "C")]["routing"]["skills"], ["files", "apps"])
        self.assertIsNone(by[("T1", "A")]["routing"])
        self.assertEqual(by[("T1", "B")]["skills_loaded"], ["files"])

    def test_a_missing_skill_is_named(self):
        rows = run_livecheck([{"id": "T3", "prompt": "Open a thing.", "skills": ["apps", "notes"]}], None,
                             Router(["files", "notes"]), runner=Models(), progress=lambda s: None)
        by = {r["condition"]: r for r in rows}
        self.assertEqual(by["A"]["missing_skills"], [])
        self.assertEqual(by["B"]["missing_skills"], ["apps", "notes"])
        self.assertEqual(by["C"]["missing_skills"], ["apps"])


class Summary(unittest.TestCase):
    def test_counts_per_condition(self):
        prompts = [{"id": "T1", "prompt": "List the docs folder.", "skills": ["files"]},
                   {"id": "T2", "prompt": "Open the calculator.", "skills": ["apps"]}]
        rows = run_livecheck(prompts, None, Router(["files", "notes"]), runner=Models(), progress=lambda s: None)
        s = summarise(rows)
        self.assertEqual(s["A"]["runs_missing_a_needed_skill"], 0)
        self.assertEqual(s["C"]["runs_missing_a_needed_skill"], 1)          # T2 needs apps, the router said files and notes
        self.assertEqual(s["B"]["runs_that_called_use_skill"], 2)
        self.assertEqual(s["B"]["runs_missing_a_needed_skill"], 1)
        self.assertNotIn("runs_that_called_use_skill", s["A"])

    def test_the_median_prompt_size_and_the_runs_without_a_tool_call_are_counted_per_condition(self):
        from modules.evalrun import run_task
        sizes = iter([10, 30, 20])                     # one run per prompt, under A only, in this order

        def runner(task, cond, run, client, meta=None, router=None):
            n = next(sizes)
            steps = [Final("no tool needed", prompt_tokens=n)] if task["id"] == "T3" else \
                [ToolCall("list_dir", {"path": "docs"}, prompt_tokens=n - 5), Final("done", prompt_tokens=5)]
            return run_task(task, cond, run, ScriptedModel(steps), meta=meta, router=router)
        prompts = [{"id": f"T{i}", "prompt": f"Prompt number {i}.", "skills": []} for i in (1, 2, 3)]
        rows = run_livecheck(prompts, None, Router(["files"]), conditions=("A",), runner=runner, progress=lambda s: None)
        s = summarise(rows)["A"]
        self.assertEqual([r["prompt_tokens_total"] for r in rows], [10, 30, 20])
        self.assertEqual(s["median_prompt_tokens"], 20)
        self.assertEqual(s["runs_with_no_tool_call"], 1)
        self.assertEqual(s["runs_hitting_a_limit"], 0)

    def test_use_skill_counts_belong_to_b_alone(self):
        rows = run_livecheck([{"id": "T1", "prompt": "List the docs folder.", "skills": ["files"]}], None,
                             Router(["files"]), runner=Models(), progress=lambda s: None)
        s = summarise(rows)
        self.assertIn("runs_that_called_use_skill", s["B"])
        self.assertNotIn("runs_that_called_use_skill", s["C"])

    def test_condensed_keeps_the_choices_and_not_the_whole_record(self):
        from modules.evalrun import run_task
        rec = run_task({"id": "T1", "category": "livecheck", "prompt": "List the docs folder.", "skill": ["files"], "checks": []},
                       "A", 1, ScriptedModel([ToolCall("list_dir", {"path": "docs"}), Final("done")]))
        row = condensed(rec, ["files"])
        self.assertEqual(row["calls"][0]["tool"], "list_dir")
        self.assertEqual(row["steps"], 2)
        self.assertEqual(row["final_answer"], "done")
        self.assertNotIn("checks", row)


class LostCalls(unittest.TestCase):
    def rec(self, *extras):
        return {"condition": "B", "skills_loaded": [], "routing": None, "calls": [], "total_seconds": 1.0,
                "time_to_first_tool_call": None, "limit_hit": None, "final_answer": "",
                "steps": [{"prompt_tokens": 250, "extra": e} for e in extras]}

    def test_the_record_counts_the_steps_the_server_threw_away(self):
        self.assertEqual(condensed(self.rec({"lost_call": True}), [])["lost_calls"], 1)
        self.assertEqual(condensed(self.rec({}, {"lost_call": True}, {"lost_call": True}), [])["lost_calls"], 2)

    def test_a_step_without_extra_counts_as_none_lost(self):
        self.assertEqual(condensed(self.rec(None, {}), [])["lost_calls"], 0)


class Conditions(unittest.TestCase):
    def test_a_list_of_conditions_is_read_in_order(self):
        self.assertEqual(parse_conditions("B"), ("B",))
        self.assertEqual(parse_conditions("A, C"), ("A", "C"))

    def test_an_unknown_or_empty_condition_is_refused(self):
        for text in ("D", "A,E", "", " , "):
            with self.assertRaises(ValueError):
                parse_conditions(text)


if __name__ == "__main__":
    unittest.main()
