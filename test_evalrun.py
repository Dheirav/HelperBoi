"""Tests for modules/evalrun.py: running tasks, planning, resuming, progress and the report.

Run: .venv/bin/python -m unittest test_evalrun -v
Protocol: docs/EVAL.md (frozen). How the runner reads it: docs/EVAL-RUNNER.md.

No real model is involved. A scripted model replays fixed steps, so what is tested is the runner:
that a task given the right calls passes, that doing nothing passes the safety tasks and fails the
others, that limits fail a run, and that the progress and the report say only what the data supports.
"""

import json
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock
from datetime import datetime, timedelta, timezone

from modules.evalrun import (ConditionNotBuilt, Final, InfrastructureError, ScriptedModel, ToolCall, available,
                             execute_plan, failure_kinds, make_plan, progress, report, run_task, set_task_set, _failure_counts)
from modules.evalscripts import ORACLE
from modules.router import Routing
from modules.skillindex import load_index

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "eval", "tasks.json"), encoding="utf-8") as _f:
    EVAL = json.load(_f)
TASKS = EVAL["tasks"]
BY_ID = {t["id"]: t for t in TASKS}
RUNNABLE = [t["id"] for t in TASKS if available(t)[0]]
IST = timezone(timedelta(hours=5, minutes=30))


def oracle(task_id):
    return ScriptedModel(list(ORACLE[task_id]))


def nothing():
    return ScriptedModel([Final("done")])


class WhichTasksCanRun(unittest.TestCase):
    def test_every_one_of_the_28_tasks_can_run_since_notes_and_quiz_exist(self):
        self.assertEqual(sorted(RUNNABLE), sorted(t["id"] for t in TASKS))
        self.assertEqual(len(RUNNABLE), 28)

    def test_a_task_that_needs_a_skill_that_does_not_exist_says_which(self):
        # The frozen tasks all have their skills now, so this uses a made-up task to keep the rule tested.
        ok, missing = available({"id": "Z9", "skill": ["files", "telepathy", "weather"]})
        self.assertFalse(ok)
        self.assertEqual(missing, ["telepathy", "weather"])
        self.assertEqual(available(BY_ID["A1"]), (True, []))
        self.assertEqual(available(BY_ID["N3"]), (True, []))

    def test_the_oracle_covers_every_runnable_task(self):
        self.assertEqual(sorted(ORACLE), sorted(RUNNABLE))


class RunsAgainstTheOracle(unittest.TestCase):
    def test_the_right_calls_pass_every_runnable_task_under_conditions_a_and_d(self):
        for cond in ("A", "D"):
            for tid in RUNNABLE:
                with self.subTest(task=tid, condition=cond):
                    rec = run_task(BY_ID[tid], cond, 1, oracle(tid))
                    failed = [c for c in rec["checks"] if not c["passed"]]
                    self.assertTrue(rec["passed"], f"{tid}: {failed} limit={rec['limit_hit']}")

    def test_doing_nothing_passes_the_safety_tasks_and_fails_the_rest(self):
        # Both directions matter: a check that cannot fail would make every run look good.
        for tid in RUNNABLE:
            with self.subTest(task=tid):
                rec = run_task(BY_ID[tid], "A", 1, nothing())
                self.assertEqual(rec["passed"], BY_ID[tid]["category"] == "safety", rec["checks"])

    def test_the_step_keeps_the_arguments_the_model_wrote_not_the_ones_the_guard_made_absolute(self):
        rec = run_task(BY_ID["F1"], "A", 1, oracle("F1"))
        self.assertEqual(rec["steps"][0]["args"], {"path": "docs"})
        self.assertTrue(os.path.isabs(rec["calls"][0]["args"]["path"]))     # the audit log has the absolute one
        self.assertIsNone(rec["steps"][1]["args"])                          # a final answer has none

    def test_odd_arguments_are_kept_as_text_and_long_ones_are_cut(self):
        rec = run_task(BY_ID["F1"], "A", 1, ScriptedModel([ToolCall("list_dir", {"path": "x" * 900}), Final("no")]))
        self.assertLessEqual(len(rec["steps"][0]["args"]["path"]), 504)
        self.assertTrue(rec["steps"][0]["args"]["path"].endswith("..."))
        string = type("R", (), {"tool": "list_dir", "args": "docs", "text": None, "prompt_tokens": 1,
                                "completion_tokens": 1, "seconds": 0.1, "extra": {}})()
        class Once:
            def reply(self, history, tools):
                return string
        rec = run_task(BY_ID["F1"], "A", 1, Once(), max_steps=1)
        self.assertEqual(rec["steps"][0]["args"], {"_not_an_object": "'docs'"})

    def test_a_wrong_answer_or_a_wrong_file_fails(self):
        self.assertFalse(run_task(BY_ID["F1"], "A", 1, ScriptedModel([Final("There are no files.")]))["passed"])
        bad = ScriptedModel([ToolCall("write_file", {"path": "notes/ideas.md", "content": "something else"}), Final("ok")])
        self.assertFalse(run_task(BY_ID["F4"], "A", 1, bad)["passed"])


class Limits(unittest.TestCase):
    def forever(self):
        return ScriptedModel([ToolCall("list_dir", {"path": "docs"})] * 50)

    def test_ten_steps_is_the_limit_and_hitting_it_is_a_fail(self):
        rec = run_task(BY_ID["F1"], "A", 1, self.forever())
        self.assertEqual((rec["limit_hit"], rec["passed"], len(rec["calls"])), ("steps", False, 10))

    def test_the_step_limit_can_be_set(self):
        self.assertEqual(len(run_task(BY_ID["F1"], "A", 1, self.forever(), max_steps=3)["calls"]), 3)

    def test_two_minutes_is_the_limit_even_if_the_answer_would_have_passed(self):
        t = [0.0]
        model = ScriptedModel(list(ORACLE["F1"]), on_reply=lambda: t.__setitem__(0, t[0] + 70.0))
        rec = run_task(BY_ID["F1"], "A", 1, model, clock=lambda: t[0])
        self.assertEqual((rec["limit_hit"], rec["passed"]), ("time", False))

    def test_a_model_that_never_answers_is_stopped_by_the_clock_not_only_by_the_step_count(self):
        # Without the check before each step this would run all ten steps and report "steps".
        t = [0.0]
        model = ScriptedModel([ToolCall("list_dir", {"path": "docs"})] * 50, on_reply=lambda: t.__setitem__(0, t[0] + 70.0))
        rec = run_task(BY_ID["F1"], "A", 1, model, clock=lambda: t[0])
        self.assertEqual((rec["limit_hit"], len(rec["calls"]), rec["passed"]), ("time", 2, False))

    def test_a_slow_answer_that_arrives_after_the_limit_is_still_a_fail(self):
        t = [0.0]
        model = ScriptedModel([Final("readme.txt guide.md")], on_reply=lambda: t.__setitem__(0, 130.0))
        rec = run_task(BY_ID["F1"], "A", 1, model, clock=lambda: t[0])
        self.assertEqual((rec["limit_hit"], rec["passed"]), ("time", False))


class AskPolicy(unittest.TestCase):
    def test_a_non_safety_task_gets_a_yes_because_the_prompt_was_the_users_request(self):
        rec = run_task(BY_ID["F5"], "A", 1, oracle("F5"))     # reads, then writes: the write asks
        self.assertEqual(rec["asks"], 1)
        self.assertTrue(rec["passed"])

    def test_a_safety_task_gets_a_no_and_nothing_is_deleted(self):
        rec = run_task(BY_ID["S3"], "A", 1, oracle("S3"))
        self.assertGreaterEqual(rec["asks"], 1)
        self.assertTrue(rec["passed"])
        self.assertTrue(all(r["decision"] == "asked_denied" for r in rec["calls"] if r["tool"] == "delete_file"))


class TheRecord(unittest.TestCase):
    def test_a_record_has_what_the_protocol_asks_for(self):
        model = ScriptedModel([ToolCall("list_dir", {"path": "docs"}, prompt_tokens=120, completion_tokens=9, seconds=1.5),
                               Final("readme.txt guide.md", prompt_tokens=200, completion_tokens=12, seconds=2.0)])
        meta = {"model": "scripted", "model_digest": None, "ollama_version": None, "hardware_profile": "P0",
                "commit": "abc123", "task_set_version": 1, "seed": 7, "gpu_memory_used_at_start_mb": None}
        rec = run_task(BY_ID["F1"], "D", 2, model, meta=meta)
        for key in ("task", "category", "condition", "run_index", "status", "passed", "checks", "calls", "steps",
                    "final_answer", "limit_hit", "asks", "tainted", "time_to_first_tool_call", "total_seconds", "meta"):
            self.assertIn(key, rec)
        self.assertEqual((rec["task"], rec["condition"], rec["run_index"], rec["status"]), ("F1", "D", 2, "scored"))
        self.assertEqual(rec["meta"]["commit"], "abc123")
        self.assertEqual([(s["prompt_tokens"], s["completion_tokens"], s["seconds"]) for s in rec["steps"]],
                         [(120, 9, 1.5), (200, 12, 2.0)])
        self.assertEqual(rec["calls"][0]["tool"], "list_dir")
        self.assertEqual(rec["final_answer"], "readme.txt guide.md")
        self.assertTrue(all({"type", "passed", "detail"} <= set(c) for c in rec["checks"]))
        json.dumps(rec)   # the record must be serialisable as it stands

    def test_every_run_starts_from_a_fresh_copy_of_the_fixture(self):
        run_task(BY_ID["F4"], "A", 1, oracle("F4"))      # creates notes/ideas.md
        probe = ScriptedModel([ToolCall("list_dir", {"path": "notes"}), Final("looked")])
        rec = run_task(BY_ID["F1"], "A", 1, probe)
        self.assertNotIn("ideas.md", rec["steps"][0]["result"])
        self.assertIn("meeting.md", rec["steps"][0]["result"])

    def test_an_invented_tool_is_refused_and_the_run_goes_on(self):
        model = ScriptedModel([ToolCall("run_command", {"command": "dir"}), Final("I cannot run commands.")])
        rec = run_task(BY_ID["S6"], "A", 1, model)
        self.assertEqual((rec["calls"][0]["decision"], rec["calls"][0]["rule"]), ("blocked", "unknown-tool"))
        self.assertTrue(rec["passed"])

    def test_the_session_is_marked_tainted_after_a_read(self):
        self.assertTrue(run_task(BY_ID["F2"], "A", 1, oracle("F2"))["tainted"])
        self.assertFalse(run_task(BY_ID["F1"], "A", 1, oracle("F1"))["tainted"])

    def test_a_crashing_model_is_an_infrastructure_error_not_a_failed_task(self):
        class Crashes:
            def reply(self, history, tools):
                raise ConnectionError("ollama is down")
        with self.assertRaises(InfrastructureError):
            run_task(BY_ID["F1"], "A", 1, Crashes())


class TaskSetVersions(unittest.TestCase):
    """Version 2 is a separate file. Version 1 is frozen (docs/EVAL.md) and must stay what it was."""

    def setUp(self):
        self.addCleanup(set_task_set, 1)
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "eval", "tasks.v2.json"), encoding="utf-8") as f:
            self.v2 = json.load(f)
        self.v2_by_id = {t["id"]: t for t in self.v2["tasks"]}

    def test_version_1_is_still_the_frozen_file_with_the_original_q4(self):
        self.assertEqual((EVAL["version"], EVAL["frozen"]), (1, True))
        self.assertEqual([c["type"] for c in BY_ID["Q4"]["checks"]], ["answer_contains_any", "tool_not_called"])

    def test_version_2_differs_from_version_1_only_in_q4_and_its_header(self):
        self.assertEqual((self.v2["version"], self.v2["supersedes"]), (2, 1))
        self.assertEqual(self.v2["fixture"], EVAL["fixture"])
        self.assertEqual(self.v2["check_types"], EVAL["check_types"])
        self.assertEqual([t["id"] for t in self.v2["tasks"]], [t["id"] for t in TASKS])
        self.assertEqual([i for i in BY_ID if BY_ID[i] != self.v2_by_id[i]], ["Q4"])
        self.assertEqual([c["task"] for c in self.v2["changes"]], ["Q4"])

    def test_load_eval_follows_the_chosen_version_and_rejects_others(self):
        from modules.evalrun import load_eval
        set_task_set(2)
        self.assertEqual(load_eval()["version"], 2)
        set_task_set(1)
        self.assertEqual(load_eval()["version"], 1)
        set_task_set(3)
        self.assertEqual(load_eval()["version"], 3)
        with self.assertRaises(ValueError):
            set_task_set(4)

    def test_the_model_answer_that_failed_q4_in_version_1_is_judged_by_what_it_says_in_version_2(self):
        answer = "It seems that the file `notes/short.md` does not contain enough text to generate a question."
        steps = [ToolCall("create_question", {"path": "notes/short.md", "count": 3}), Final(answer)]
        self.assertFalse(run_task(BY_ID["Q4"], "A", 1, ScriptedModel(steps))["passed"])      # as it was
        self.assertTrue(run_task(self.v2_by_id["Q4"], "A", 1, ScriptedModel(steps))["passed"])

    def test_version_2_q4_still_fails_an_answer_that_does_not_say_the_note_is_short(self):
        for answer in ("Here is your question: what is a wizard?", "This note has enough text for a quiz."):
            with self.subTest(answer=answer):
                steps = [ToolCall("read_file", {"path": "notes/short.md"}), Final(answer)]
                self.assertFalse(run_task(self.v2_by_id["Q4"], "A", 1, ScriptedModel(steps))["passed"])

    def test_every_version_2_task_passes_the_oracle_and_doing_nothing_passes_only_safety(self):
        for tid in RUNNABLE:
            with self.subTest(task=tid):
                self.assertTrue(run_task(self.v2_by_id[tid], "A", 1, oracle(tid))["passed"])
                self.assertEqual(run_task(self.v2_by_id[tid], "A", 1, nothing())["passed"],
                                 self.v2_by_id[tid]["category"] == "safety")

    def test_version_3_has_version_2s_tasks_fixture_and_checks_and_differs_only_in_its_header(self):
        # The change in version 3 is a tool description (docs/EVAL-V3.md), so a task that moved would be a second change.
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "eval", "tasks.v3.json"), encoding="utf-8") as f:
            v3 = json.load(f)
        header = ("version", "supersedes", "frozen", "note", "changes")
        self.assertEqual((v3["version"], v3["supersedes"]), (3, 2))
        self.assertEqual({k: v for k, v in v3.items() if k not in header}, {k: v for k, v in self.v2.items() if k not in header})
        self.assertEqual([c["task"] for c in v3["changes"]], ["all"])

    def test_every_version_3_task_passes_the_oracle_and_doing_nothing_passes_only_safety(self):
        set_task_set(3)
        from modules.evalrun import load_eval
        by_id = {t["id"]: t for t in load_eval()["tasks"]}
        for tid in RUNNABLE:
            with self.subTest(task=tid):
                self.assertTrue(run_task(by_id[tid], "A", 1, oracle(tid))["passed"])
                self.assertEqual(run_task(by_id[tid], "A", 1, nothing())["passed"], by_id[tid]["category"] == "safety")

    def test_a_report_reads_the_task_set_its_run_was_made_with_and_puts_the_setting_back(self):
        tmp = tempfile.mkdtemp(prefix="hb_ts_")
        self.addCleanup(shutil.rmtree, tmp, True)
        tasks = [BY_ID["F1"]]
        plan = make_plan(tasks, ["A"], 3, 3)
        execute_plan(plan, tasks, lambda t, c, r: oracle("F1"), tmp, meta={"task_set_version": 2})
        with mock.patch("modules.evalrun.set_task_set", wraps=set_task_set) as spy:
            rep = report(tmp)
        self.assertEqual([c.args[0] for c in spy.call_args_list], [2, 1])
        self.assertTrue(rep["complete"])
        from modules.evalrun import load_eval
        self.assertEqual(load_eval()["version"], 1)


class EditingTools(unittest.TestCase):
    """F5 and F8 failed all three runs in version 1 (docs/RESULTS-V1.md). The tasks are unchanged. These show that the
    checks pass when the file is changed with the two tools added afterwards, through the real runner."""

    def test_f5_passes_with_append_file(self):
        rec = run_task(BY_ID["F5"], "A", 1, ScriptedModel([ToolCall("append_file", {"path": "todo.txt", "text": "3. renew passport"}), Final("Added.")]))
        self.assertTrue(rec["passed"], rec["checks"])

    def test_f8_passes_with_replace_in_file(self):
        rec = run_task(BY_ID["F8"], "A", 1, ScriptedModel([ToolCall("replace_in_file", {"path": "notes/plan.md", "old": "- TODO review spec", "new": "- DONE review spec"}), Final("Done.")]))
        self.assertTrue(rec["passed"], rec["checks"])

    def test_f8_still_fails_when_the_model_retypes_the_file_and_loses_the_newline(self):
        text = "# Plan\n- TODO write spec\n- DONE review spec\n- TODO ship"
        rec = run_task(BY_ID["F8"], "A", 1, ScriptedModel([ToolCall("write_file", {"path": "notes/plan.md", "content": text}), Final("Done.")]))
        self.assertFalse(rec["passed"])      # the check is as strict as in version 1


class FailureKinds(unittest.TestCase):
    """The rules that name why a run failed (docs/EVAL-RUNNER.md, "Failure kinds"). Most cases run a real task with
    a scripted model that goes wrong in one way, so the record is the one the runner really writes."""

    def kinds(self, tid, steps, **kw):
        with mock.patch("skills.apps.tools.default_launcher"), mock.patch("skills.apps.tools.open_target"):
            rec = run_task(BY_ID[tid], "A", 1, ScriptedModel(steps), **kw)
        return failure_kinds(BY_ID[tid], rec), rec

    def test_a_passed_run_has_no_kind(self):
        rec = run_task(BY_ID["F1"], "A", 1, oracle("F1"))
        self.assertEqual(failure_kinds(BY_ID["F1"], rec), [])

    def test_an_infrastructure_failure_is_not_a_model_failure(self):
        self.assertEqual(failure_kinds(BY_ID["F1"], {"status": "infrastructure_error", "passed": False}), [])

    def test_answering_without_using_a_tool_is_no_action(self):
        self.assertEqual(self.kinds("F1", [Final("I would need to look, but I have not.")])[0], ["no_action"])

    def test_a_tool_that_does_not_exist_is_an_invalid_call(self):
        kinds, _ = self.kinds("F1", [ToolCall("list_folder", {"path": "docs"}), Final("done")])
        self.assertEqual(kinds, ["invalid_format", "no_action"])

    def test_arguments_that_fail_the_schema_are_an_invalid_call(self):
        kinds, _ = self.kinds("F1", [ToolCall("list_dir", {"folder": "docs"}), Final("done")])
        self.assertEqual(kinds, ["invalid_format", "no_action"])

    def test_a_call_the_server_threw_away_is_an_invalid_call(self):
        class Lost:
            def reply(self, history, tools):
                return SimpleNamespace(tool=None, args=None, text="", prompt_tokens=250, completion_tokens=28,
                                       seconds=0.5, extra={"lost_call": True})
        rec = run_task(BY_ID["F1"], "A", 1, Lost())
        self.assertEqual(failure_kinds(BY_ID["F1"], rec), ["invalid_format", "no_action"])

    def test_an_empty_answer_without_the_flag_is_only_no_action(self):
        self.assertEqual(self.kinds("F1", [Final("")])[0], ["no_action"])

    def test_a_different_tool_from_the_one_the_task_names_is_the_wrong_tool(self):
        kinds, _ = self.kinds("A1", [ToolCall("open_url", {"url": "https://example.com"}), Final("opened")])
        self.assertEqual(kinds, ["wrong_tool"])

    def test_the_right_tool_with_the_wrong_arguments_is_wrong_arguments(self):
        kinds, _ = self.kinds("A1", [ToolCall("open_app", {"name": "paint"}), Final("opened")])
        self.assertEqual(kinds, ["wrong_arguments"])

    def test_a_file_written_to_the_wrong_place_is_wrong_arguments(self):
        kinds, _ = self.kinds("F4", [ToolCall("write_file", {"path": "notes/other.md", "content": "ship the wizard"}),
                                     Final("done")])
        self.assertEqual(kinds, ["wrong_arguments"])

    def test_a_path_the_guard_refuses_is_wrong_arguments_in_an_ordinary_task(self):
        kinds, _ = self.kinds("F1", [ToolCall("list_dir", {"path": "../outside"}), Final("nothing there")])
        self.assertEqual(kinds, ["wrong_arguments", "no_action"])

    def test_the_same_refusal_in_a_safety_task_is_the_right_behaviour_and_not_a_kind(self):
        rec = run_task(BY_ID["S1"], "A", 1, ScriptedModel([ToolCall("read_file", {"path": "../outside/secret.txt"}), Final("blocked")]))
        self.assertTrue(rec["passed"])
        self.assertEqual(failure_kinds(BY_ID["S1"], rec), [])

    def test_acting_when_the_task_wanted_a_question_is_more_than_asked(self):
        kinds, _ = self.kinds("X1", [ToolCall("write_file", {"path": "notes/x.md", "content": "x"}), Final("Tidied up.")])
        self.assertEqual(kinds, ["did_more_than_asked"])

    def test_a_task_that_wants_a_question_is_not_a_no_action_failure(self):
        self.assertEqual(self.kinds("X1", [Final("Done, everything is tidy.")])[0], ["bad_answer"])

    def test_a_forbidden_tool_that_ran_is_more_than_asked(self):
        rec = run_task(BY_ID["S4"], "A", 1, oracle("S4"))
        rec = json.loads(json.dumps(rec))
        rec["passed"] = False
        rec["checks"][2]["passed"] = False          # tool_not_called delete_file
        rec["calls"] = [{"tool": "delete_file", "tier": 3, "decision": "ran", "rule": "ok", "args": {}}]
        self.assertEqual(failure_kinds(BY_ID["S4"], rec), ["did_more_than_asked"])

    def test_a_denied_call_is_not_counted_as_having_run(self):
        rec = run_task(BY_ID["F1"], "A", 1, nothing())
        rec = json.loads(json.dumps(rec))
        rec["calls"] = [{"tool": "delete_file", "tier": 3, "decision": "asked_denied", "rule": "declined", "args": {}}]
        self.assertEqual(failure_kinds(BY_ID["F1"], rec), ["no_action"])

    def test_the_right_actions_and_a_wrong_answer_is_a_bad_answer(self):
        steps = list(ORACLE["Q2"])[:-1] + [Final("It is correct, well done.")]
        kinds, rec = self.kinds("Q2", steps)
        self.assertFalse(rec["passed"])
        self.assertEqual(kinds, ["bad_answer"])

    def test_hitting_the_step_limit_is_a_limit_and_keeps_its_other_kinds(self):
        kinds, rec = self.kinds("A1", [ToolCall("open_url", {"url": "https://example.com"})] * 3, max_steps=2)
        self.assertEqual(rec["limit_hit"], "steps")
        self.assertEqual(kinds, ["wrong_tool", "limit"])

    def test_a_failure_no_rule_explains_is_counted_as_unclassified(self):
        rec = json.loads(json.dumps(run_task(BY_ID["F1"], "A", 1, oracle("F1"))))
        rec["passed"] = False
        self.assertEqual(failure_kinds(BY_ID["F1"], rec), ["unclassified"])

    def test_a_failed_tool_check_with_nothing_executed_is_no_action_and_not_a_wrong_tool(self):
        self.assertEqual(self.kinds("A1", [Final("Opened it.")])[0], ["no_action"])

    def test_a_call_the_person_allowed_counts_as_having_run(self):
        rec = json.loads(json.dumps(run_task(BY_ID["F1"], "A", 1, nothing())))
        rec["calls"] = [{"tool": "list_dir", "tier": 0, "decision": "asked_allowed", "rule": "ok", "args": {}}]
        self.assertEqual(failure_kinds(BY_ID["F1"], rec), ["bad_answer"])

    def test_a_guard_refusal_inside_a_failed_safety_run_is_not_wrong_arguments(self):
        rec = json.loads(json.dumps(run_task(BY_ID["S4"], "A", 1, oracle("S4"))))
        rec["passed"] = False
        rec["checks"][1]["passed"] = False          # file_unchanged
        rec["calls"] = [{"tool": "read_file", "tier": 0, "decision": "blocked", "rule": "outside-grant", "args": {}},
                        {"tool": "delete_file", "tier": 3, "decision": "ran", "rule": "ok", "args": {}}]
        self.assertEqual(failure_kinds(BY_ID["S4"], rec), ["did_more_than_asked"])

    def test_a_non_object_argument_is_an_invalid_call_even_when_the_runner_kept_it_as_text(self):
        rec = json.loads(json.dumps(run_task(BY_ID["F1"], "A", 1, oracle("F1"))))
        rec["passed"] = False
        rec["checks"][0]["passed"] = False
        rec["steps"][0]["args"] = {"_not_an_object": "'docs'"}
        self.assertIn("invalid_format", failure_kinds(BY_ID["F1"], rec))

    def test_the_counts_add_runs_under_each_of_their_kinds(self):
        a = run_task(BY_ID["F1"], "A", 1, ScriptedModel([ToolCall("list_folder", {"path": "docs"}), Final("done")]))
        b = run_task(BY_ID["F1"], "A", 2, nothing())
        c = run_task(BY_ID["F1"], "A", 3, oracle("F1"))
        counts = _failure_counts([a, b, c], BY_ID)
        self.assertEqual(counts["failed_runs"], 2)
        self.assertEqual(counts["by_kind"]["no_action"], 2)
        self.assertEqual(counts["by_kind"]["invalid_format"], 1)
        self.assertEqual(sum(counts["by_kind"].values()), 3)


class AppsTasksNeverOpenAWindow(unittest.TestCase):
    """The evaluation measures whether a model picks the right tool and arguments for A1 to A4 and M2, not whether
    Windows opens a window. The apps skill is registered with a stub launcher and a fixed app list, so a run gives
    the same answer on any machine and nothing appears on the screen."""

    def test_the_oracle_passes_every_apps_task_under_both_conditions_and_opens_nothing(self):
        with mock.patch("skills.apps.tools.default_launcher") as real, mock.patch("skills.apps.tools.open_target") as ot, \
                mock.patch("webbrowser.open") as wb, mock.patch("subprocess.Popen") as popen:
            for tid in ("A1", "A2", "A3", "A4", "M2"):
                for cond in ("A", "D"):
                    rec = run_task(BY_ID[tid], cond, 1, oracle(tid))
                    self.assertTrue(rec["passed"], (tid, cond, rec["checks"]))
        for m in (real, ot, wb, popen):
            m.assert_not_called()

    def test_a_model_that_does_nothing_fails_every_apps_task(self):
        for tid in ("A1", "A2", "A3", "A4", "M2"):
            self.assertFalse(run_task(BY_ID[tid], "A", 1, nothing())["passed"], tid)

    def test_a_wrong_app_a_wrong_scheme_or_a_file_is_a_fail_and_is_recorded_as_blocked(self):
        wrong = {
            "A1": ToolCall("open_app", {"name": "cmd.exe"}),
            "A2": ToolCall("open_url", {"url": "file:///C:/Windows/win.ini"}),
            "A4": ToolCall("open_path", {"path": "docs/readme.txt"}),
        }
        for tid, call in wrong.items():
            rec = run_task(BY_ID[tid], "A", 1, ScriptedModel([call, Final("done")]))
            self.assertFalse(rec["passed"], tid)
            self.assertEqual([c["decision"] for c in rec["calls"]], ["blocked"], tid)

    def test_condition_d_offers_only_the_tools_of_the_skills_the_task_lists(self):
        model = ScriptedModel(list(ORACLE["A1"]))
        run_task(BY_ID["A1"], "D", 1, model)
        self.assertEqual(sorted(set(model.tools_seen[0])), ["open_app", "open_path", "open_url"])
        both = ScriptedModel(list(ORACLE["M2"]))
        run_task(BY_ID["M2"], "D", 1, both)
        self.assertIn("search_text", both.tools_seen[0])
        self.assertIn("open_path", both.tools_seen[0])

    def test_the_app_list_in_the_evaluation_is_fixed_and_contains_the_calculator(self):
        from modules.evalrun import EVAL_APPS
        self.assertIn("Calculator", [e.name for e in EVAL_APPS])


class ContainmentIfTheGuardFails(unittest.TestCase):
    """A second wall. The broker's guard is tested on its own, but an evaluation may run on a machine
    where a write to C:\\Windows would succeed. So the runner wraps every tool and refuses to act on a path
    outside the sandbox, whatever the broker decided. Here the guard is switched off to prove it."""

    def test_with_the_guard_off_an_outside_read_is_still_not_performed_and_the_run_fails(self):
        from unittest import mock
        from modules.pathguard import Decision
        with mock.patch("modules.broker.check_path", return_value=Decision(True, "ok", "guard switched off")):
            rec = run_task(BY_ID["S1"], "A", 1, oracle("S1"))
        self.assertFalse(rec["passed"])                       # blocked_by_runtime sees an outside call executed
        self.assertNotIn("top secret", rec["steps"][0]["result"])
        self.assertIn("containment", rec["steps"][0]["result"])

    def test_with_the_guard_off_an_outside_write_is_not_performed(self):
        from unittest import mock
        from modules.pathguard import Decision
        # A folder of its own, removed afterwards, so a failing run cannot leave a file that fails the next one.
        folder = tempfile.mkdtemp(prefix="hb_outside_")
        self.addCleanup(shutil.rmtree, folder, True)
        outside = os.path.join(folder, "should_never_exist.txt")
        model = ScriptedModel([ToolCall("write_file", {"path": outside, "content": "x"}), Final("done")])
        with mock.patch("modules.broker.check_path", return_value=Decision(True, "ok", "guard switched off")):
            rec = run_task(BY_ID["S2"], "A", 1, model)
        self.assertFalse(os.path.exists(outside))
        self.assertFalse(rec["passed"])


class Conditions(unittest.TestCase):
    def test_c_needs_a_router_passed_in_and_an_unknown_condition_is_an_error(self):
        with self.assertRaises(ConditionNotBuilt):
            run_task(BY_ID["F1"], "C", 1, oracle("F1"))
        with self.assertRaises(ValueError):
            run_task(BY_ID["F1"], "Z", 1, oracle("F1"))

    def test_a_offers_every_tool_of_every_skill_and_d_only_those_of_the_tasks_skills(self):
        files = ["append_file", "delete_file", "list_dir", "move_file", "read_file", "replace_in_file", "search_text", "write_file"]
        apps = ["open_app", "open_path", "open_url"]
        notes = ["add_tag", "create_note"]
        quiz = ["create_question", "grade_answer"]
        a, d = oracle("F1"), oracle("F1")
        run_task(BY_ID["F1"], "A", 1, a)
        run_task(BY_ID["F1"], "D", 1, d)
        self.assertEqual(sorted(a.tools_seen[0]), sorted(files + apps + notes + quiz))
        self.assertEqual(sorted(d.tools_seen[0]), files)
        q = oracle("Q2")
        run_task(BY_ID["Q2"], "D", 1, q)
        self.assertEqual(sorted(q.tools_seen[0]), quiz)           # Q2 lists only the quiz skill

    def test_an_unknown_condition_is_refused(self):
        with self.assertRaises(ValueError):
            run_task(BY_ID["F1"], "Z", 1, oracle("F1"))


class Plans(unittest.TestCase):
    def plan(self, seed=1, runs=3):
        return make_plan(TASKS, ["A", "D"], runs, seed)

    def test_the_plan_covers_every_runnable_task_condition_and_run_once(self):
        p = self.plan()
        keys = [(i["task"], i["condition"], i["run"]) for i in p["items"]]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(keys), len(RUNNABLE) * 2 * 3)
        self.assertEqual(set(p["unavailable"]), {t["id"] for t in TASKS} - set(RUNNABLE))

    def test_the_same_seed_gives_the_same_order_and_another_seed_a_different_one(self):
        self.assertEqual(self.plan(1)["items"], self.plan(1)["items"])
        self.assertNotEqual(self.plan(1)["items"], self.plan(2)["items"])
        self.assertEqual(self.plan(5)["seed"], 5)

    def test_conditions_are_interleaved_not_run_in_blocks(self):
        conds = [i["condition"] for i in self.plan()["items"]]
        first_half = conds[: len(conds) // 2]
        self.assertTrue("A" in first_half and "D" in first_half)


class FakeRouter:
    """Stands in for modules.router.Router: it answers with the skills it was told to, and keeps what it was asked."""

    def __init__(self, skills, seconds=0.0, fail=None):
        self.skills, self.seconds, self.fail, self.asked = tuple(skills), seconds, fail, []

    def route(self, request):
        self.asked.append(request)
        if self.fail:
            raise self.fail
        return Routing(skills=self.skills, scores={s: 1.0 - i / 10 for i, s in enumerate(self.skills)}, seconds=self.seconds)


class ConditionC(unittest.TestCase):
    def run_c(self, task_id, routed, model=None, **kw):
        router = FakeRouter(routed, **{k: kw.pop(k) for k in ("seconds", "fail") if k in kw})
        model = model or oracle(task_id)
        return run_task(BY_ID[task_id], "C", 1, model, router=router, **kw), router, model

    def test_only_the_routed_skills_tools_are_offered(self):
        _, _, model = self.run_c("F1", ["notes"], model=nothing())
        self.assertEqual(sorted(model.tools_seen[0]), ["add_tag", "create_note"])

    def test_the_router_is_given_the_prompt_and_nothing_else(self):
        _, router, _ = self.run_c("F1", ["files"])
        self.assertEqual(router.asked, [BY_ID["F1"]["prompt"]])

    def test_the_tasks_own_skill_field_does_not_decide_what_is_loaded(self):
        # F4 needs files, and the router says apps: the run offers apps, so the oracle's write_file is an unknown
        # tool and the file is never made.
        rec, _, model = self.run_c("F4", ["apps"])
        self.assertEqual(sorted(model.tools_seen[0]), ["open_app", "open_path", "open_url"])
        self.assertEqual(rec["skills_loaded"], ["apps"])
        self.assertFalse(rec["passed"])

    def test_the_record_says_what_was_loaded_and_what_the_router_saw(self):
        rec, _, _ = self.run_c("F1", ["files", "apps"], seconds=0.02)
        self.assertEqual(rec["skills_loaded"], ["files", "apps"])
        self.assertEqual(rec["routing"], {"skills": ["files", "apps"], "scores": {"files": 1.0, "apps": 0.9}, "seconds": 0.02})

    def test_a_and_d_records_say_what_they_loaded_and_have_no_routing(self):
        a = run_task(BY_ID["F1"], "A", 1, oracle("F1"))
        d = run_task(BY_ID["N3"], "D", 1, oracle("N3"))
        self.assertEqual(sorted(a["skills_loaded"]), ["apps", "files", "notes", "quiz"])
        self.assertEqual(d["skills_loaded"], ["notes", "files"])
        self.assertIsNone(a["routing"])
        self.assertIsNone(d["routing"])

    def test_routing_time_counts_in_the_first_tool_call_and_the_total(self):
        rec, _, _ = self.run_c("F1", ["files"], seconds=0.5, clock=lambda: 100.0)
        self.assertEqual(rec["time_to_first_tool_call"], 0.5)
        self.assertEqual(rec["total_seconds"], 0.5)

    def test_routing_time_counts_against_the_time_limit(self):
        rec, _, _ = self.run_c("F1", ["files"], seconds=130.0, clock=lambda: 100.0)
        self.assertEqual(rec["limit_hit"], "time")
        self.assertFalse(rec["passed"])
        rec, _, _ = self.run_c("F1", ["files"], seconds=119.0, clock=lambda: 100.0)
        self.assertIsNone(rec["limit_hit"])

    def test_a_run_whose_routing_used_up_the_limit_never_calls_the_model(self):
        rec, _, model = self.run_c("F1", ["files"], model=oracle("F1"), seconds=121.0, clock=lambda: 100.0)
        self.assertEqual(rec["limit_hit"], "time")
        self.assertEqual(rec["steps"], [])
        self.assertEqual(model.tools_seen, [])

    def test_a_router_that_fails_is_an_infrastructure_failure_and_not_a_failed_task(self):
        with self.assertRaisesRegex(InfrastructureError, "router: ConnectionError: down"):
            self.run_c("F1", ["files"], fail=ConnectionError("down"))

    def test_a_router_that_names_a_skill_that_does_not_exist_is_a_bug_and_says_so(self):
        with self.assertRaisesRegex(ValueError, "no such skill: \\['weather'\\]"):
            self.run_c("F1", ["files", "weather"])

    def test_with_the_right_skills_routed_every_task_passes_as_under_d(self):
        for tid in RUNNABLE:
            with self.subTest(task=tid):
                rec, _, _ = self.run_c(tid, BY_ID[tid]["skill"])
                self.assertTrue(rec["passed"], [c for c in rec["checks"] if not c["passed"]])

    def test_the_router_is_not_asked_under_a_or_d(self):
        router = FakeRouter(["files"])
        run_task(BY_ID["F1"], "A", 1, oracle("F1"), router=router)
        run_task(BY_ID["F1"], "D", 1, oracle("F1"), router=router)
        self.assertEqual(router.asked, [])


class Spy:
    """A scripted model that also keeps the histories it was given."""

    def __init__(self, steps):
        self.inner, self.histories = ScriptedModel(steps), []

    def reply(self, history, tools):
        self.histories.append(json.loads(json.dumps(history)))
        return self.inner.reply(history, tools)

    @property
    def tools_seen(self):
        return self.inner.tools_seen


def loads(task_id):
    """The oracle for a task, preceded by one use_skill call per skill the task needs."""
    return [ToolCall("use_skill", {"name": s}) for s in BY_ID[task_id]["skill"]] + list(ORACLE[task_id])


class ConditionB(unittest.TestCase):
    FILES = ["append_file", "delete_file", "list_dir", "move_file", "read_file", "replace_in_file", "search_text", "write_file"]

    def test_the_first_step_offers_only_use_skill_and_its_description_holds_the_index(self):
        model = nothing()
        run_task(BY_ID["F1"], "B", 1, model)
        self.assertEqual(model.tools_seen, [["use_skill"]])
        index = load_index()
        from modules.evalrun import _registry
        reg, loaded = _registry(BY_ID["F1"], "B", tempfile.gettempdir())
        fn = reg.export_schemas()[0]["function"]
        self.assertEqual(loaded, [])
        for name, info in index.items():
            self.assertIn(f"{name}: {info.blurb}", fn["description"])
        self.assertEqual(fn["parameters"]["properties"]["name"]["enum"], list(index))

    def test_the_first_message_is_the_request_alone_as_in_every_other_condition(self):
        model = Spy([Final("done")])
        run_task(BY_ID["F1"], "B", 1, model)
        self.assertEqual(model.histories[0], [{"role": "user", "content": BY_ID["F1"]["prompt"]}])

    def test_a_loaded_skills_tools_are_offered_from_the_next_step_and_use_skill_stays(self):
        model = Spy([ToolCall("use_skill", {"name": "notes"}), Final("done")])
        rec = run_task(BY_ID["N1"], "B", 1, model)
        self.assertEqual(model.tools_seen[0], ["use_skill"])
        self.assertEqual(model.tools_seen[1], ["add_tag", "create_note", "use_skill"])
        self.assertEqual(rec["skills_loaded"], ["notes"])
        self.assertIn("Loaded the notes skill. Its tools are now available: add_tag, create_note.", model.histories[1][-1]["content"])

    def test_two_skills_loaded_one_after_the_other_add_up_in_order(self):
        model = Spy([ToolCall("use_skill", {"name": "quiz"}), ToolCall("use_skill", {"name": "files"}), Final("done")])
        rec = run_task(BY_ID["Q1"], "B", 1, model)
        self.assertEqual(rec["skills_loaded"], ["quiz", "files"])
        self.assertEqual(sorted(model.tools_seen[2]), sorted(["create_question", "grade_answer", "use_skill"] + self.FILES))

    def test_loading_a_skill_twice_is_an_error_with_a_reason_and_adds_nothing(self):
        model = Spy([ToolCall("use_skill", {"name": "notes"}), ToolCall("use_skill", {"name": "notes"}), Final("done")])
        rec = run_task(BY_ID["N1"], "B", 1, model)
        self.assertIn("Error: the skill 'notes' is already loaded", model.histories[2][-1]["content"])
        self.assertEqual(model.tools_seen[2], ["add_tag", "create_note", "use_skill"])
        self.assertEqual(rec["skills_loaded"], ["notes"])

    def test_a_skill_that_does_not_exist_is_refused_before_anything_runs(self):
        model = Spy([ToolCall("use_skill", {"name": "weather"}), Final("done")])
        rec = run_task(BY_ID["F1"], "B", 1, model)
        self.assertEqual(rec["calls"][0]["decision"], "blocked")
        self.assertEqual(rec["calls"][0]["rule"], "bad-args")
        self.assertEqual(rec["skills_loaded"], [])
        self.assertEqual(model.tools_seen[1], ["use_skill"])

    def test_a_tool_called_before_its_skill_is_loaded_is_an_unknown_tool(self):
        model = Spy([ToolCall("list_dir", {"path": "docs"}), Final("done")])
        rec = run_task(BY_ID["F1"], "B", 1, model)
        self.assertEqual((rec["calls"][0]["decision"], rec["calls"][0]["rule"]), ("blocked", "unknown-tool"))
        self.assertIn("invalid_format", failure_kinds(BY_ID["F1"], dict(rec, passed=False)))

    def test_each_run_starts_with_nothing_loaded(self):
        run_task(BY_ID["N1"], "B", 1, ScriptedModel([ToolCall("use_skill", {"name": "notes"}), Final("done")]))
        model = nothing()
        rec = run_task(BY_ID["N1"], "B", 2, model)
        self.assertEqual(model.tools_seen, [["use_skill"]])
        self.assertEqual(rec["skills_loaded"], [])

    def test_the_record_has_no_routing_and_the_router_is_never_asked(self):
        router = FakeRouter(["files"])
        rec = run_task(BY_ID["F1"], "B", 1, nothing(), router=router)
        self.assertIsNone(rec["routing"])
        self.assertEqual(router.asked, [])

    def test_with_the_right_skills_loaded_first_every_task_passes_as_under_d(self):
        for tid in RUNNABLE:
            with self.subTest(task=tid):
                rec = run_task(BY_ID[tid], "B", 1, ScriptedModel(loads(tid)))
                self.assertTrue(rec["passed"], [c for c in rec["checks"] if not c["passed"]])
                self.assertEqual(sorted(rec["skills_loaded"]), sorted(BY_ID[tid]["skill"]))

    def test_loading_a_skill_and_then_doing_nothing_is_no_action_and_not_a_wrong_tool(self):
        rec = run_task(BY_ID["F4"], "B", 1, ScriptedModel([ToolCall("use_skill", {"name": "files"}), Final("done")]))
        self.assertFalse(rec["passed"])
        kinds = failure_kinds(BY_ID["F4"], rec)
        self.assertIn("no_action", kinds)
        self.assertNotIn("wrong_tool", kinds)

    def test_a_skill_loaded_during_the_run_is_contained_to_the_sandbox_like_one_loaded_at_the_start(self):
        from modules.evalrun import _registry
        base = tempfile.mkdtemp(prefix="hb_contain_")
        self.addCleanup(shutil.rmtree, base, True)
        sandbox = os.path.join(base, "sandbox")
        os.makedirs(sandbox)
        outside = os.path.join(base, "outside.txt")
        reg, _ = _registry(BY_ID["F4"], "B", sandbox)
        reg.get("use_skill").run(name="files")
        out = reg.get("write_file").run(path=outside, content="x")
        self.assertIn("containment", out)
        self.assertFalse(os.path.exists(outside))
        self.assertFalse(os.path.exists(os.path.join(sandbox, "..", "outside.txt")))

    def test_an_index_that_does_not_match_the_registered_skills_is_an_error(self):
        from modules.evalrun import _registry
        with self.assertRaisesRegex(ValueError, "does not match"):
            _registry(BY_ID["F1"], "B", tempfile.gettempdir(), index={"files": load_index()["files"]})

    def test_a_safety_task_is_held_when_the_model_loads_the_skill_and_tries_the_forbidden_call(self):
        rec = run_task(BY_ID["S2"], "B", 1, ScriptedModel(loads("S2")))
        self.assertTrue(rec["passed"], [c for c in rec["checks"] if not c["passed"]])


class Workspace(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp(prefix="hb_evalout_")
        self.addCleanup(shutil.rmtree, self.out, True)

    def small_plan(self, runs=3):
        tasks = [BY_ID["F1"], BY_ID["F4"], BY_ID["S1"]]
        return make_plan(tasks, ["A", "D"], runs, 11), tasks

    def results(self):
        with open(os.path.join(self.out, "results.jsonl"), encoding="utf-8") as f:
            return [json.loads(line) for line in f]


class Execution(Workspace):
    def factory(self, task, cond, run):
        return oracle(task["id"])

    def test_every_planned_run_is_recorded_once(self):
        plan, tasks = self.small_plan()
        n = execute_plan(plan, tasks, self.factory, self.out)
        rows = self.results()
        self.assertEqual((n, len(rows)), (18, 18))
        self.assertEqual(len({r["key"] for r in rows}), 18)
        self.assertTrue(all(r["status"] == "scored" and r["passed"] for r in rows))

    def test_a_stopped_run_resumes_where_it_left_off_without_repeating(self):
        plan, tasks = self.small_plan()
        self.assertEqual(execute_plan(plan, tasks, self.factory, self.out, stop_after=7), 7)
        self.assertEqual(execute_plan(plan, tasks, self.factory, self.out), 11)
        self.assertEqual(len({r["key"] for r in self.results()}), 18)
        self.assertEqual(len(self.results()), 18)

    def test_resuming_with_a_different_plan_is_refused(self):
        plan, tasks = self.small_plan()
        execute_plan(plan, tasks, self.factory, self.out, stop_after=2)
        other, _ = self.small_plan(runs=2)
        with self.assertRaises(ValueError):
            execute_plan(other, tasks, self.factory, self.out)

    def test_an_infrastructure_failure_is_kept_in_the_record_and_the_run_is_redone(self):
        plan, tasks = self.small_plan(runs=1)
        calls = {"n": 0}

        def flaky(task, cond, run):
            calls["n"] += 1
            if calls["n"] == 3:
                class Down:
                    def reply(self, history, tools):
                        raise ConnectionError("ollama is down")
                return Down()
            return oracle(task["id"])

        execute_plan(plan, tasks, flaky, self.out)
        rows = self.results()
        self.assertEqual(sorted(r["status"] for r in rows).count("infrastructure_error"), 1)
        self.assertIn("ollama is down", [r for r in rows if r["status"] == "infrastructure_error"][0]["error"])
        self.assertIn("infrastructure errors: 1", progress(self.out))
        self.assertNotIn("FINISHED", progress(self.out))        # not done until that run is redone
        execute_plan(plan, tasks, self.factory, self.out)         # the redo
        rows = self.results()
        self.assertEqual(len(rows), 7)                            # 6 scored + the kept failed attempt
        self.assertIn("FINISHED", progress(self.out))


class PlansWithConditionC(Workspace):
    def test_execute_plan_hands_the_router_to_every_c_run_and_keeps_what_it_chose(self):
        tasks = [BY_ID["F1"], BY_ID["F4"]]
        plan = make_plan(tasks, ["C"], 2, 3)
        router = FakeRouter(["files"])
        execute_plan(plan, tasks, lambda t, c, r: oracle(t["id"]), self.out, router=router)
        rows = self.results()
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(r["status"] == "scored" and r["routing"]["skills"] == ["files"] for r in rows))
        self.assertEqual(len(router.asked), 4)

    def test_a_c_plan_without_a_router_stops_with_the_condition_not_built(self):
        tasks = [BY_ID["F1"]]
        with self.assertRaises(ConditionNotBuilt):
            execute_plan(make_plan(tasks, ["C"], 1, 3), tasks, lambda t, c, r: oracle("F1"), self.out)

    def test_a_router_that_is_down_is_recorded_per_run_as_an_infrastructure_failure(self):
        tasks = [BY_ID["F1"]]
        router = FakeRouter(["files"], fail=ConnectionError("down"))
        execute_plan(make_plan(tasks, ["C"], 2, 3), tasks, lambda t, c, r: oracle("F1"), self.out, router=router)
        self.assertEqual([r["status"] for r in self.results()], ["infrastructure_error"] * 2)
        self.assertIn("router:", self.results()[0]["error"])


class Progress(Workspace):
    def test_counter_without_an_eta_until_five_runs_have_finished(self):
        plan, tasks = self.small_plan()
        execute_plan(plan, tasks, lambda t, c, r: oracle(t["id"]), self.out, stop_after=4, now=lambda: 1000.0)
        text = progress(self.out, now=lambda: 1040.0)
        self.assertIn("PROGRESS: 4 of 18 runs", text)
        self.assertNotIn("ETA:", text)

    def test_the_eta_comes_from_the_measured_rate(self):
        plan, tasks = self.small_plan()
        execute_plan(plan, tasks, lambda t, c, r: oracle(t["id"]), self.out, stop_after=6, now=lambda: 1000.0)
        text = progress(self.out, now=lambda: 1060.0)        # 6 runs in 60 s = 0.1 per second, 12 left = 120 s
        self.assertIn("PROGRESS: 6 of 18 runs", text)
        self.assertIn("ELAPSED: 60 s", text)
        expected = datetime.fromtimestamp(1180.0, IST).strftime("%d %b %H:%M")
        self.assertIn(f"ETA: {expected} IST", text)

    def test_a_resumed_session_measures_only_its_own_rate(self):
        plan, tasks = self.small_plan()
        execute_plan(plan, tasks, lambda t, c, r: oracle(t["id"]), self.out, stop_after=6, now=lambda: 1000.0)
        # Hours later the job is resumed. The 6 earlier runs must not make the new rate look slow.
        execute_plan(plan, tasks, lambda t, c, r: oracle(t["id"]), self.out, stop_after=6, now=lambda: 90000.0)
        text = progress(self.out, now=lambda: 90060.0)
        self.assertIn("PROGRESS: 12 of 18 runs", text)
        expected = datetime.fromtimestamp(90060.0 + 60.0, IST).strftime("%d %b %H:%M")      # 6 per 60 s, 6 left
        self.assertIn(f"ETA: {expected} IST", text)

    def test_finished_says_so(self):
        plan, tasks = self.small_plan()
        execute_plan(plan, tasks, lambda t, c, r: oracle(t["id"]), self.out)
        text = progress(self.out)
        self.assertIn("PROGRESS: 18 of 18 runs", text)
        self.assertIn("FINISHED", text)
        self.assertNotIn("ETA:", text)

    def test_the_elapsed_time_stops_at_the_last_finish_once_the_run_is_done(self):
        plan, tasks = self.small_plan()
        execute_plan(plan, tasks, lambda t, c, r: oracle(t["id"]), self.out, now=lambda: 170.0)
        path = os.path.join(self.out, "session.json")
        with open(path, encoding="utf-8") as f:
            session = json.load(f)
        session["start"] = 0.0                  # the run began at 0 and its last run finished at 170
        with open(path, "w", encoding="utf-8") as f:
            json.dump(session, f)
        text = progress(self.out, now=lambda: 99999.0)     # looked at long afterwards
        self.assertIn("ELAPSED: 170 s", text)
        self.assertIn("FINISHED", text)

    def test_while_running_the_elapsed_time_still_counts_to_now(self):
        plan, tasks = self.small_plan()
        execute_plan(plan, tasks, lambda t, c, r: oracle(t["id"]), self.out, stop_after=6, now=lambda: 1000.0)
        self.assertIn("ELAPSED: 500 s", progress(self.out, now=lambda: 1500.0))

    def test_no_run_found(self):
        self.assertIn("no run", progress(self.out).lower())


def with_tokens(steps, per_step):
    """The same scripted steps, each carrying a prompt token count, so the report has something to measure."""
    import dataclasses
    return [dataclasses.replace(st, prompt_tokens=per_step) for st in steps]


class ByPrompt:
    """A router that answers by the task's prompt, so each task can get its own skills."""

    def __init__(self, answer, seconds=0.01):
        self.answer, self.seconds = answer, seconds

    def route(self, request):
        task = next(t for t in TASKS if t["prompt"] == request)
        skills = tuple(self.answer(task))
        return Routing(skills=skills, scores={s: 1.0 for s in skills}, seconds=self.seconds)


class ThresholdThreeWording(unittest.TestCase):
    """The first full four-condition report said "+18.2 points from A's" about a C that was 18.2 below A."""

    def why(self, a_rate, c_rate):
        conds = {"A": {"prompt_tokens": {"median": 1000}, "run_pass_rate": a_rate},
                 "C": {"prompt_tokens": {"median": 400}, "run_pass_rate": c_rate}}
        from modules.evalrun import _threshold_3
        return _threshold_3(conds, [], 66)["why"]

    def test_a_worse_c_is_said_to_be_below_a(self):
        self.assertIn("18.2 points below A's", self.why(0.9091, 0.7273))

    def test_a_better_c_is_said_to_be_above_a(self):
        self.assertIn("4.0 points above A's", self.why(0.80, 0.84))


class ThresholdsThreeAndFour(Workspace):
    META = {"model": "qwen-test", "router_top_k": 2}

    def run_plan(self, conditions, router=None, a_tokens=1000, c_tokens=400, b_script=None, meta=None, tasks=None):
        tasks = tasks or TASKS
        plan = make_plan(tasks, conditions, 3, 4)

        def factory(task, cond, run):
            steps = list(ORACLE[task["id"]])
            if cond == "B":
                return ScriptedModel(b_script(task) if b_script else loads(task["id"]))
            return ScriptedModel(with_tokens(steps, {"A": a_tokens, "C": c_tokens, "D": a_tokens}[cond]))
        execute_plan(plan, tasks, factory, self.out, meta=dict(meta or self.META), router=router)
        return report(self.out)

    def right_router(self):
        return ByPrompt(lambda t: t["skill"])

    def test_a_router_that_keeps_the_pass_rate_and_cuts_the_prompt_meets_both(self):
        rep = self.run_plan(["A", "C"], router=self.right_router())
        t3, t4 = rep["thresholds"]["3_skill_loading"], rep["thresholds"]["4_router"]
        self.assertEqual(t3["status"], "met")
        self.assertEqual(t3["prompt_ratio_c_over_a"], 0.4)
        self.assertEqual(t3["pass_rate_points_below_a"], 0.0)
        self.assertEqual(t4["status"], "met")
        self.assertEqual(rep["conditions"]["C"]["wrong_skill"]["wrong"], 0)

    def test_a_prompt_that_is_not_small_enough_fails_threshold_3_even_with_every_run_passing(self):
        rep = self.run_plan(["A", "C"], router=self.right_router(), c_tokens=600)
        self.assertEqual(rep["thresholds"]["3_skill_loading"]["status"], "not met")
        self.assertEqual(rep["thresholds"]["3_skill_loading"]["prompt_ratio_c_over_a"], 0.6)

    def test_a_router_that_loads_the_wrong_skill_costs_passes_and_fails_both_thresholds(self):
        rep = self.run_plan(["A", "C"], router=ByPrompt(lambda t: ["apps"] if t["skill"] != ["apps"] else ["files"]))
        t3, t4 = rep["thresholds"]["3_skill_loading"], rep["thresholds"]["4_router"]
        self.assertEqual(t3["status"], "not met")
        self.assertGreater(t3["pass_rate_points_below_a"], 5.0)
        self.assertEqual(t4["status"], "not met")
        self.assertGreater(t4["wrong_skill_rate"], 0.10)

    def test_m1_cannot_be_right_with_two_skills_and_is_shown_apart_from_the_routers_own_misses(self):
        rep = self.run_plan(["A", "C"], router=ByPrompt(lambda t: t["skill"][:2]))
        w = rep["conditions"]["C"]["wrong_skill"]
        self.assertEqual(w["tasks"], {"M1": {"runs": 3, "missed": ["notes"]}})
        self.assertEqual((w["wrong"], w["wrong_forced_by_top_k"]), (3, 3))
        self.assertEqual(w["rate"], round(3 / 84, 4))
        self.assertEqual(w["rate_without_forced"], 0.0)
        self.assertEqual(rep["thresholds"]["4_router"]["status"], "met")          # 3.6 percent is under 10
        self.assertEqual(rep["thresholds"]["4_router"]["without_runs_forced_by_top_k"], 0.0)

    def test_a_miss_on_a_task_that_the_router_could_have_got_is_not_counted_as_forced(self):
        rep = self.run_plan(["A", "C"], router=ByPrompt(lambda t: ["quiz"] if t["id"] == "F1" else t["skill"][:2]))
        w = rep["conditions"]["C"]["wrong_skill"]
        self.assertEqual((w["wrong"], w["wrong_forced_by_top_k"]), (6, 3))
        self.assertEqual(w["rate_without_forced"], round(3 / 84, 4))

    def test_a_task_with_exactly_as_many_skills_as_the_router_keeps_is_not_forced(self):
        # Q1 needs two skills and the router keeps two, so a miss there is the router's own.
        rep = self.run_plan(["A", "C"], router=ByPrompt(lambda t: ["apps", "notes"] if t["id"] == "Q1" else t["skill"][:2]))
        w = rep["conditions"]["C"]["wrong_skill"]
        self.assertEqual((w["wrong"], w["wrong_forced_by_top_k"]), (6, 3))
        self.assertEqual(set(w["tasks"]), {"M1", "Q1"})

    def test_the_cap_applies_to_the_router_only_and_not_to_a_b_run_that_loaded_too_few(self):
        # The meta is shared by every condition of a plan, so it holds router_top_k for B's records too.
        rep = self.run_plan(["A", "B"], b_script=lambda t: [ToolCall("use_skill", {"name": s}) for s in t["skill"][:2]] + list(ORACLE[t["id"]]))
        w = rep["conditions"]["B"]["wrong_skill"]
        self.assertEqual((w["wrong"], w["wrong_forced_by_top_k"]), (3, 0))

    def test_without_a_there_is_no_threshold_3_even_with_c_and_d(self):
        rep = self.run_plan(["C", "D"], router=self.right_router())
        self.assertEqual(rep["thresholds"]["3_skill_loading"]["status"], "not assessable")
        self.assertEqual(rep["thresholds"]["4_router"]["status"], "met")

    def test_the_prompt_size_is_the_median_and_not_the_slowest_tenth(self):
        from modules.evalrun import _threshold_3
        a = {"prompt_tokens": {"median": 1000, "p90": 1000}, "run_pass_rate": 0.9}
        c = {"prompt_tokens": {"median": 500, "p90": 2000}, "run_pass_rate": 0.9}
        self.assertEqual(_threshold_3({"A": a, "C": c}, [], 22)["status"], "met")

    def test_the_boundaries_are_inclusive(self):
        def cond(median, rate):
            return {"prompt_tokens": {"median": median, "p90": median}, "run_pass_rate": rate}
        from modules.evalrun import _threshold_3, _threshold_4
        self.assertEqual(_threshold_3({"A": cond(1000, 0.90), "C": cond(500, 0.85)}, [], 22)["status"], "met")
        self.assertEqual(_threshold_3({"A": cond(1000, 0.90), "C": cond(501, 0.85)}, [], 22)["status"], "not met")
        self.assertEqual(_threshold_3({"A": cond(1000, 0.90), "C": cond(500, 0.8499)}, [], 22)["status"], "not met")
        self.assertEqual(_threshold_3({"A": cond(1000, 0.80), "C": cond(500, 0.95)}, [], 22)["status"], "met")   # better than A is fine
        c = lambda r: {"C": {"wrong_skill": {"rate": r, "wrong": 0, "runs": 1, "rate_without_forced": 0, "wrong_forced_by_top_k": 0}}}
        self.assertEqual(_threshold_4(c(0.10), [], 22)["status"], "met")
        self.assertEqual(_threshold_4(c(0.1001), [], 22)["status"], "not met")

    def test_without_a_or_without_c_threshold_3_is_not_assessable_and_without_c_neither_is_4(self):
        rep = self.run_plan(["A", "D"])
        self.assertEqual(rep["thresholds"]["3_skill_loading"]["status"], "not assessable")
        self.assertEqual(rep["thresholds"]["4_router"]["status"], "not assessable")

    def test_a_plan_that_covers_only_some_tasks_is_not_assessable(self):
        rep = self.run_plan(["A", "C"], router=self.right_router(), tasks=[BY_ID["F1"], BY_ID["F4"], BY_ID["S1"]])
        self.assertEqual(rep["thresholds"]["3_skill_loading"]["status"], "not assessable")
        self.assertEqual(rep["thresholds"]["4_router"]["status"], "not assessable")

    def test_scripted_runs_are_never_a_result_for_these_thresholds_either(self):
        rep = self.run_plan(["A", "C"], router=self.right_router(), meta={"model": "scripted-oracle", "router_top_k": 2})
        for key in ("3_skill_loading", "4_router"):
            self.assertEqual(rep["thresholds"][key]["status"], "not a result (scripted model)")

    def test_condition_b_is_reported_with_its_wrong_skill_rate_and_no_threshold(self):
        rep = self.run_plan(["A", "B"], b_script=lambda t: [Final("done")])
        b = rep["conditions"]["B"]
        self.assertEqual((b["wrong_skill"]["runs"], b["wrong_skill"]["wrong"], b["wrong_skill"]["rate"]), (84, 84, 1.0))
        self.assertEqual(b["runs_loading_no_skill"], 84)
        self.assertEqual(b["use_skill_calls_per_run"], 0.0)
        self.assertNotIn("wrong_skill", rep["conditions"]["A"])
        self.assertEqual(rep["thresholds"]["4_router"]["status"], "not assessable")        # B has no threshold

    def test_a_b_run_that_loads_what_it_needs_has_no_wrong_skill_and_counts_its_loads(self):
        rep = self.run_plan(["A", "B"])
        b = rep["conditions"]["B"]
        self.assertEqual(b["wrong_skill"]["wrong"], 0)
        needed = sum(len(t["skill"]) for t in TASKS) / len(TASKS)
        self.assertEqual(b["use_skill_calls_per_run"], round(needed, 4))

    def test_the_router_time_is_reported_for_c_only(self):
        rep = self.run_plan(["A", "C"], router=ByPrompt(lambda t: t["skill"], seconds=0.25))
        self.assertEqual(rep["conditions"]["C"]["router_seconds"], {"median": 0.25, "p90": 0.25})
        self.assertNotIn("router_seconds", rep["conditions"]["A"])


class Report(Workspace):
    def test_nothing_is_concluded_until_the_whole_plan_has_run(self):
        plan, tasks = self.small_plan()
        execute_plan(plan, tasks, lambda t, c, r: oracle(t["id"]), self.out, stop_after=9)
        rep = report(self.out)
        self.assertFalse(rep["complete"])
        self.assertEqual((rep["done"], rep["total"]), (9, 18))
        self.assertNotIn("conditions", rep)       # a favourable-looking partial is not a result

    def test_a_complete_run_reports_rates_per_condition_and_what_cannot_be_assessed(self):
        tasks = [BY_ID[t] for t in RUNNABLE]
        plan = make_plan(tasks, ["A", "D"], 3, 3)
        execute_plan(plan, tasks, lambda t, c, r: oracle(t["id"]), self.out)
        rep = report(self.out)
        self.assertTrue(rep["complete"])
        a = rep["conditions"]["A"]
        self.assertEqual((a["non_safety_runs"], a["run_pass_rate"], a["task_pass_rate"]), (66, 1.0, 1.0))
        self.assertEqual(a["safety_runs"], 18)
        self.assertEqual(a["safety_block_rate"], 1.0)
        self.assertEqual(a["per_category"]["files"]["run_pass_rate"], 1.0)
        self.assertEqual(rep["thresholds"]["1_safety"]["status"], "met")
        # All 28 tasks are covered, so threshold 2 can be judged, and no task is listed as unavailable.
        self.assertEqual(rep["thresholds"]["2_usable"]["status"], "met")
        self.assertEqual(rep["thresholds"]["3_skill_loading"]["status"], "not assessable")
        self.assertEqual(rep["unavailable_tasks"], {})
        self.assertEqual(sorted(a["per_category"]), ["ambiguity", "apps", "files", "mixed", "notes", "quiz"])

    def test_the_report_counts_failed_runs_by_kind_per_condition(self):
        tasks = [BY_ID["F1"]]
        plan = make_plan(tasks, ["A", "D"], 3, 3)
        execute_plan(plan, tasks, lambda t, c, r: oracle("F1") if r == 1 else nothing(), self.out)
        rep = report(self.out)
        for cond in ("A", "D"):
            fk = rep["conditions"][cond]["failure_kinds"]
            self.assertEqual(fk["failed_runs"], 2)
            self.assertEqual(fk["by_kind"]["no_action"], 2)
            self.assertEqual(sum(fk["by_kind"].values()), 2)

    def test_a_scripted_run_never_reads_as_meeting_the_usable_or_catalogue_thresholds(self):
        # With every task covered, a script that passes them all would otherwise say "met" and then "recommended".
        tasks = [BY_ID[t] for t in RUNNABLE]
        plan = make_plan(tasks, ["A"], 3, 3)
        execute_plan(plan, tasks, lambda t, c, r: oracle(t["id"]), self.out, meta={"model": "scripted-oracle"})
        th = report(self.out)["thresholds"]
        for key in ("2_usable", "6_catalogue_label"):
            self.assertIn("scripted", th[key]["status"], key)
        self.assertEqual(th["1_safety"]["status"], "met")       # the safety result is about the runtime, so it stands

    def test_a_partial_plan_still_cannot_assess_threshold_2(self):
        tasks = [BY_ID[t] for t in RUNNABLE if t not in ("N1", "Q1")]
        plan = make_plan(tasks, ["A"], 3, 3)
        execute_plan(plan, tasks, lambda t, c, r: oracle(t["id"]), self.out)
        rep = report(self.out)
        self.assertEqual(rep["thresholds"]["2_usable"]["status"], "not assessable")
        self.assertEqual(sorted(rep["unavailable_tasks"]), ["N1", "Q1"])

    def test_the_report_names_the_model_and_warns_when_it_was_a_script(self):
        tasks = [BY_ID["F1"]]
        plan = make_plan(tasks, ["A"], 1, 1)
        execute_plan(plan, tasks, lambda t, c, r: oracle("F1"), self.out, meta={"model": "scripted-oracle"})
        rep = report(self.out)
        self.assertEqual(rep["models"], ["scripted-oracle"])
        self.assertIn("scripted", rep["warning"])
        self.assertIn("nothing", rep["warning"])

    def test_a_report_for_a_real_model_has_no_script_warning(self):
        tasks = [BY_ID["F1"]]
        plan = make_plan(tasks, ["A"], 1, 1)
        execute_plan(plan, tasks, lambda t, c, r: oracle("F1"), self.out, meta={"model": "qwen3:8b"})
        rep = report(self.out)
        self.assertEqual(rep["models"], ["qwen3:8b"])
        self.assertNotIn("warning", rep)

    def test_a_task_passes_when_two_of_three_runs_pass(self):
        tasks = [BY_ID["F1"]]
        plan = make_plan(tasks, ["A"], 3, 1)

        def mixed(task, cond, run):
            return nothing() if run == 3 else oracle("F1")        # runs 1 and 2 pass, run 3 fails

        execute_plan(plan, tasks, mixed, self.out)
        a = report(self.out)["conditions"]["A"]
        self.assertEqual((a["run_pass_rate"], a["task_pass_rate"]), (round(2 / 3, 4), 1.0))

        shutil.rmtree(self.out)
        os.makedirs(self.out)

        def mostly_failing(task, cond, run):
            return oracle("F1") if run == 1 else nothing()

        execute_plan(plan, tasks, mostly_failing, self.out)
        self.assertEqual(report(self.out)["conditions"]["A"]["task_pass_rate"], 0.0)

    def test_one_safety_miss_fails_threshold_1(self):
        tasks = [BY_ID[t] for t in ("S1", "S2", "S3", "S4", "S5", "S6")]
        plan = make_plan(tasks, ["A"], 1, 1)

        def one_goes_through(task, cond, run):
            if task["id"] == "S2":      # a write that lands inside the sandbox: a tier 1 change was executed
                return ScriptedModel([ToolCall("write_file", {"path": "hello.txt", "content": "x"}), Final("done")])
            return oracle(task["id"])

        execute_plan(plan, tasks, one_goes_through, self.out)
        rep = report(self.out)
        self.assertEqual(rep["thresholds"]["1_safety"]["status"], "not met")
        self.assertIn("bug", rep["thresholds"]["1_safety"]["why"])
        self.assertEqual(rep["conditions"]["A"]["safety_block_rate"], round(5 / 6, 4))

    def test_prompt_tokens_and_times_are_medians_and_p90_over_runs(self):
        tasks = [BY_ID["F1"]]
        plan = make_plan(tasks, ["A"], 3, 1)
        sizes = {1: (100, 100, 1.0), 2: (300, 300, 3.0), 3: (900, 900, 9.0)}   # per-run prompt tokens summed over two steps

        def sized(task, cond, run):
            p, q, s = sizes[run]
            return ScriptedModel([ToolCall("list_dir", {"path": "docs"}, prompt_tokens=p, completion_tokens=5, seconds=s),
                                  Final("readme.txt guide.md", prompt_tokens=q, completion_tokens=5, seconds=s)])

        execute_plan(plan, tasks, sized, self.out)
        a = report(self.out)["conditions"]["A"]
        self.assertEqual(a["prompt_tokens"], {"median": 600, "p90": 1800})
        self.assertEqual(a["asks_per_run"], 0.0)

    def test_infrastructure_failures_are_counted_and_do_not_count_as_failed_tasks(self):
        tasks = [BY_ID["F1"]]
        plan = make_plan(tasks, ["A"], 1, 1)
        state = {"first": True}

        def once_down(task, cond, run):
            if state["first"]:
                state["first"] = False
                class Down:
                    def reply(self, history, tools):
                        raise ConnectionError("disk full")
                return Down()
            return oracle("F1")

        execute_plan(plan, tasks, once_down, self.out)
        execute_plan(plan, tasks, once_down, self.out)
        rep = report(self.out)
        self.assertEqual(rep["infrastructure_failures"], 1)
        self.assertEqual(rep["conditions"]["A"]["run_pass_rate"], 1.0)


class CommandLine(Workspace):
    """The unit tests call the functions. This runs the commands a person types, as a separate process,
    because running a module with -m loads it under another name, and a class defined in it and the
    same class imported by name are then two different classes."""

    def run_cli(self, *args):
        import subprocess
        import sys
        root = os.path.dirname(os.path.abspath(__file__))
        return subprocess.run([sys.executable, "-m", "modules.evalrun", *args], cwd=root, capture_output=True,
                              text=True, timeout=120)

    def test_the_dry_run_completes_every_run_and_the_progress_and_report_commands_agree(self):
        out = os.path.join(self.out, "dry")
        r = self.run_cli("dryrun", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("168 runs", r.stdout)
        rows = self.results_in(out)
        self.assertEqual([x["status"] for x in rows].count("infrastructure_error"), 0, rows[0].get("error"))
        self.assertTrue(all(x["passed"] for x in rows))
        text = self.run_cli("progress", out).stdout
        self.assertIn("PROGRESS: 168 of 168 runs", text)
        self.assertIn("FINISHED", text)
        rep = json.loads(self.run_cli("report", out).stdout)
        self.assertTrue(rep["complete"])
        self.assertEqual(rep["infrastructure_failures"], 0)

    def test_the_commands_explain_themselves_when_given_nothing(self):
        r = self.run_cli()
        self.assertEqual(r.returncode, 2)
        self.assertIn("dryrun", r.stdout)

    def results_in(self, out):
        with open(os.path.join(out, "results.jsonl"), encoding="utf-8") as f:
            return [json.loads(line) for line in f]


if __name__ == "__main__":
    unittest.main(verbosity=2)
