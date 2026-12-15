"""`python -m modules.evalrun run`: the pre-flight checks, the stop on a dead server, resuming, and what the
report says about a real client's steps (docs/M2.md step 4). A fake Ollama on localhost stands in for the server,
so nothing here measures a model. Run: .venv/bin/python -m unittest test_evalrun_run -v
"""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from modules import evalrun
from modules.evalrun import (RunRefused, RunStopped, execute_plan, make_plan, prepare_run, progress, report)
from modules.ollama_chat import OllamaChat
from test_ollama_chat import DIGEST, Fake, call, chat_reply, tags, ps


def serve(fake, chat=None, caps=("completion", "tools"), models=("qwen2.5:7b",), digest=DIGEST, context=8192):
    """A fake server that behaves like a working Ollama. `chat(body)` answers scored calls."""
    r = fake.routes
    r[("GET", "/api/version")] = lambda b: (200, {"version": "0.40.21"})
    r[("GET", "/api/tags")] = lambda b: (200, {"models": [dict(m, digest=digest) for m in tags(*models)[1]["models"]]})
    r[("POST", "/api/show")] = lambda b: (200, {"capabilities": list(caps)})
    r[("GET", "/api/ps")] = lambda b: ps(context)

    def chat_route(body):
        if "tools" not in body:                       # the warm-up
            return 200, chat_reply({"content": "Ready"}, prompt=36, load=1_000_000_000, total=2_000_000_000)
        return chat(body) if chat else good_f1(body)
    r[("POST", "/api/chat")] = chat_route


def good_f1(body, prompt=1500, extra_calls=0):
    """list_dir on docs, then the right answer: passes F1."""
    if body["messages"][-1]["role"] == "tool":
        return 200, chat_reply({"content": "The docs folder has readme.txt and guide.md."}, prompt=prompt)
    calls = [call("list_dir", {"path": "docs"}, 0)] + [call("list_dir", {"path": "."}, i + 1) for i in range(extra_calls)]
    return 200, chat_reply({"tool_calls": calls}, prompt=prompt)


class Env(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.addCleanup(self.fake.close)
        self.tmp = tempfile.mkdtemp(prefix="hb_run_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, "run")
        for name, value in (("_git_commit", "abc1234"), ("_git_dirty", False)):
            p = mock.patch.object(evalrun, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        serve(self.fake)
        self.addCleanup(evalrun.set_task_set, 1)       # a test that chooses version 2 must not leak it

    def prepare(self, **kw):
        args = dict(out_dir=self.out, model="qwen2.5:7b", profile="P0", endpoint=self.fake.url, only_tasks=["F1"], seed=5)
        args.update(kw)
        return prepare_run(**args)

    def run_cli(self, *extra, tasks="F1"):
        argv = [self.out, "--model", "qwen2.5:7b", "--profile", "P0", "--host", self.fake.url, "--seed", "5"]
        if tasks:
            argv += ["--tasks", tasks]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = evalrun._run(argv + list(extra))
        return code, buf.getvalue()

    def rows(self):
        path = os.path.join(self.out, "results.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]


class Refusals(Env):
    def refused(self, **kw):
        with self.assertRaises(RunRefused) as cm:
            self.prepare(**kw)
        self.assertFalse(os.path.exists(self.out), "a refusal must write nothing")
        return str(cm.exception)

    def test_no_profile(self):
        self.assertIn("hardware profile", self.refused(profile=None))
        self.assertIn("hardware profile", self.refused(profile=""))

    def test_no_model(self):
        self.assertIn("--model", self.refused(model=""))

    def test_an_unknown_condition_cannot_run(self):
        self.assertIn("cannot run", self.refused(conditions=["A", "Z"]))

    def test_an_unknown_task(self):
        self.assertIn("F99", self.refused(only_tasks=["F1", "F99"]))

    def test_a_dirty_tree_is_refused_unless_allowed_and_then_recorded(self):
        with mock.patch.object(evalrun, "_git_dirty", return_value=True):
            self.assertIn("uncommitted", self.refused())
            _, meta, _, _, _ = self.prepare(allow_dirty=True)
        self.assertIs(meta["git_dirty"], True)

    def test_a_commit_that_cannot_be_read(self):
        with mock.patch.object(evalrun, "_git_commit", return_value=None):
            self.assertIn("commit", self.refused())

    def test_a_server_that_is_down(self):
        gone = Fake()
        url = gone.url
        gone.close()
        self.assertIn("not ready", self.refused(endpoint=url))

    def test_a_model_that_is_not_pulled(self):
        serve(self.fake, models=("llama3:latest",))
        self.assertIn("not pulled", self.refused())

    def test_a_model_without_tool_support(self):
        serve(self.fake, caps=("completion",))
        self.assertIn("tool support", self.refused())

    def test_a_server_that_loaded_the_wrong_context(self):
        serve(self.fake, context=4096)
        self.assertIn("4096", self.refused())


class TaskSets(Env):
    def test_an_unknown_task_set_is_refused_and_nothing_is_written(self):
        with self.assertRaises(RunRefused) as cm:
            self.prepare(task_set=7)
        self.assertIn("no task set version 7", str(cm.exception))
        self.assertFalse(os.path.exists(self.out))

    def test_version_2_is_recorded_in_the_meta_and_in_every_row(self):
        code, _ = self.run_cli("--task-set", "2")
        self.assertEqual(code, 0)
        self.assertEqual({r["meta"]["task_set_version"] for r in self.rows()}, {2})

    def test_version_3_is_recorded_in_the_meta_and_in_every_row(self):
        code, _ = self.run_cli("--task-set", "3")
        self.assertEqual(code, 0)
        self.assertEqual({r["meta"]["task_set_version"] for r in self.rows()}, {3})

    def test_the_default_is_version_1(self):
        code, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual({r["meta"]["task_set_version"] for r in self.rows()}, {1})

    def test_a_run_started_on_one_version_cannot_be_resumed_on_the_other(self):
        self.run_cli("--task-set", "2")
        evalrun.set_task_set(1)
        with self.assertRaises(RunRefused) as cm:
            self.prepare(task_set=1)
        self.assertIn("task_set_version", str(cm.exception))


class WhatIsRecorded(Env):
    def test_the_meta_block_is_complete(self):
        plan, meta, tasks, client, _ = self.prepare(note="user-owned store, symlinked blobs", seed=None)
        self.assertEqual((meta["model"], meta["model_digest"], meta["ollama_version"], meta["hardware_profile"]),
                         ("qwen2.5:7b", DIGEST, "0.40.21", "P0"))
        self.assertEqual((meta["commit"], meta["git_dirty"], meta["num_ctx"], meta["temperature"]), ("abc1234", False, 8192, 0.2))
        self.assertEqual(meta["task_set_version"], evalrun.load_eval()["version"])
        self.assertEqual(meta["seed"], plan["seed"])
        self.assertEqual((meta["subset"], meta["note"]), (["F1"], "user-owned store, symlinked blobs"))
        self.assertIn("gpu_memory_used_at_start_mb", meta)
        self.assertIn("load_seconds", meta["warmup"])
        self.assertIsInstance(client, OllamaChat)

    def test_a_seed_that_was_not_given_is_still_recorded_in_the_plan(self):
        plan, _, _, _, _ = self.prepare(seed=None)
        self.assertIsInstance(plan["seed"], int)

    def test_the_same_seed_gives_the_same_order(self):
        a, _, _, _, _ = self.prepare(only_tasks=None, seed=9)
        b, _, _, _, _ = self.prepare(only_tasks=None, seed=9)
        self.assertEqual(a["items"], b["items"])
        self.assertEqual(len(a["items"]), 28 * 3)

    def test_a_full_plan_is_all_28_tasks_and_a_subset_says_so(self):
        full, meta, _, _, _ = self.prepare(only_tasks=None)
        self.assertEqual({i["task"] for i in full["items"]}, {t["id"] for t in evalrun.load_eval()["tasks"]})
        self.assertIsNone(meta["subset"])
        _, meta, _, _, _ = self.prepare()
        self.assertEqual(meta["subset"], ["F1"])


class Running(Env):
    def test_a_run_goes_end_to_end_and_every_row_carries_the_setup(self):
        code, text = self.run_cli()
        self.assertEqual(code, 0, text)
        rows = self.rows()
        self.assertEqual([r["status"] for r in rows], ["scored"] * 3)
        self.assertTrue(all(r["passed"] for r in rows), [r["checks"] for r in rows])
        self.assertTrue(all(r["meta"]["model_digest"] == DIGEST and r["meta"]["commit"] == "abc1234" for r in rows))
        self.assertIn("PROGRESS: 3 of 3", progress(self.out))
        self.assertIn(f"modules.evalrun progress {self.out} --watch", text)      # the watch command, in full
        self.assertIn("board add", text)
        self.assertIn("ceiling", text)
        self.assertIn("not a forecast", text)

    def test_the_options_never_vary_across_the_whole_run(self):
        self.run_cli()
        options = [b["options"] for m, p, b in self.fake.seen if p == "/api/chat"]
        self.assertGreaterEqual(len(options), 7)               # a warm-up and 3 runs of 2 steps
        self.assertTrue(all(o == options[0] for o in options), options)

    def test_a_refused_start_exits_with_2_and_writes_nothing(self):
        serve(self.fake, caps=("completion",))
        code, text = self.run_cli()
        self.assertEqual(code, 2)
        self.assertTrue(text.startswith("not started:"), text)
        self.assertFalse(os.path.exists(self.out))

    def test_a_subset_run_is_never_read_as_a_full_evaluation(self):
        self.run_cli()
        rep = report(self.out)
        self.assertTrue(rep["complete"])
        self.assertEqual(rep["thresholds"]["2_usable"]["status"], "not assessable")
        self.assertEqual(len(rep["unavailable_tasks"]), 27)

    def test_a_dead_server_stops_the_run_after_three_failures_and_keeps_them(self):
        self.run_cli(tasks="F1")                               # 3 scored runs, to have a folder
        shutil.rmtree(self.out)
        calls = {"n": 0}

        def broken(body):
            calls["n"] += 1
            return 500, {"error": "boom"}
        serve(self.fake, chat=broken)
        code, text = self.run_cli("--runs", "5")
        self.assertEqual(code, 3, text)
        self.assertIn("STOPPED", text)
        rows = self.rows()
        self.assertEqual([r["status"] for r in rows], ["infrastructure_error"] * 3)    # not 5
        self.assertEqual(calls["n"], 3)

    def test_after_a_stop_the_same_command_resumes_and_redoes_the_failed_runs(self):
        serve(self.fake, chat=lambda b: (500, {"error": "boom"}))
        self.assertEqual(self.run_cli()[0], 3)
        serve(self.fake)
        code, text = self.run_cli()
        self.assertEqual(code, 0, text)
        statuses = [r["status"] for r in self.rows()]
        self.assertEqual(statuses.count("scored"), 3)
        self.assertEqual(statuses.count("infrastructure_error"), 3)
        self.assertIn("PROGRESS: 3 of 3", progress(self.out))
        self.assertIn("infrastructure errors: 3", progress(self.out))

    def test_finishing_again_does_nothing_more(self):
        self.run_cli()
        calls_before = len(self.fake.seen)
        code, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.rows()), 3)
        after = [b for m, p, b in self.fake.seen[calls_before:] if p == "/api/chat"]
        self.assertEqual(len(after), 1)                       # the warm-up only: nothing was left to run
        self.assertNotIn("tools", after[0])


class ResumeIdentity(Env):
    def test_another_model_file_on_resume_is_refused(self):
        self.run_cli()
        serve(self.fake, digest="f" * 64)
        code, text = self.run_cli()
        self.assertEqual(code, 2)
        self.assertIn("model_digest", text)
        self.assertEqual(len(self.rows()), 3)

    def test_another_commit_on_resume_is_refused(self):
        self.run_cli()
        with mock.patch.object(evalrun, "_git_commit", return_value="def5678"):
            code, text = self.run_cli()
        self.assertEqual(code, 2)
        self.assertIn("commit", text)

    def test_another_server_version_on_resume_is_refused(self):
        self.run_cli()
        self.fake.routes[("GET", "/api/version")] = lambda b: (200, {"version": "0.41.0"})
        code, text = self.run_cli()
        self.assertEqual(code, 2)
        self.assertIn("ollama_version", text)

    def test_another_profile_on_resume_is_refused(self):
        self.run_cli()
        argv = [self.out, "--model", "qwen2.5:7b", "--profile", "P1", "--host", self.fake.url, "--seed", "5", "--tasks", "F1"]
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            code = evalrun._run(argv)
        self.assertEqual(code, 2)
        self.assertIn("hardware_profile", buf.getvalue())

    def test_a_different_plan_in_the_same_folder_is_refused(self):
        self.run_cli()
        with self.assertRaises(ValueError):
            plan, meta, tasks, client, _ = self.prepare(seed=6)
            execute_plan(plan, tasks, lambda t, c, r: client, self.out, meta=meta)


def serve_embedding(fake, digest="e" * 64, caps=("embedding",), pulled=True):
    """Adds an embedding model to a fake server that `serve` has set up. Vectors are keyword counts."""
    words = ("file", "app", "note", "quiz", "web")
    base_tags = fake.routes[("GET", "/api/tags")]
    base_show = fake.routes[("POST", "/api/show")]

    def tags_route(body):
        status, payload = base_tags(body)
        if pulled:
            payload = dict(payload, models=payload["models"] + [
                {"name": "nomic-embed-text:latest", "model": "nomic-embed-text:latest", "digest": digest, "details": {}}])
        return status, payload

    def show_route(body):
        if body and body.get("model") == "nomic-embed-text":
            return 200, {"capabilities": list(caps)}
        return base_show(body)

    def embed(body):
        return 200, {"embeddings": [[float(t.lower().count(w)) for w in words] + [0.01] for t in body["input"]]}
    fake.routes[("GET", "/api/tags")] = tags_route
    fake.routes[("POST", "/api/show")] = show_route
    fake.routes[("POST", "/api/embed")] = embed


class ConditionCRuns(Env):
    def setUp(self):
        super().setUp()
        serve_embedding(self.fake)

    def test_the_router_is_built_after_the_model_warm_up_and_its_facts_are_in_the_meta(self):
        plan, meta, tasks, client, router = self.prepare(conditions=["C"])
        self.assertIsNotNone(router)
        self.assertEqual(meta["embed_model"], "nomic-embed-text")
        self.assertEqual(meta["embed_model_digest"], "e" * 64)
        self.assertEqual(meta["router_top_k"], 2)
        self.assertGreaterEqual(meta["router_prepare_seconds"], 0.0)
        order = [p for m, p, b in self.fake.seen if p in ("/api/chat", "/api/embed")]
        self.assertEqual(order[0], "/api/chat")                       # the chat model's warm-up comes first
        self.assertIn("/api/embed", order)
        embeds = [b for m, p, b in self.fake.seen if p == "/api/embed"]
        self.assertEqual(len(embeds), 1)
        self.assertEqual(len(embeds[0]["input"]), 4)                  # the four skills, once

    def test_without_condition_c_no_router_is_built_and_the_embedding_model_is_not_touched(self):
        _, meta, _, _, router = self.prepare(conditions=["A"])
        self.assertIsNone(router)
        self.assertNotIn("embed_model_digest", meta)
        self.assertEqual([p for m, p, b in self.fake.seen if p == "/api/embed"], [])

    def test_an_embedding_model_that_is_not_pulled_refuses_the_start(self):
        serve(self.fake)                       # start again, because serve_embedding wraps what is there
        serve_embedding(self.fake, pulled=False)
        with self.assertRaises(RunRefused) as caught:
            self.prepare(conditions=["C"])
        self.assertIn("router is not ready", str(caught.exception))
        self.assertIn("not pulled", str(caught.exception))

    def test_an_embedding_model_without_embedding_support_refuses_the_start(self):
        serve(self.fake)                       # start again, because serve_embedding wraps what is there
        serve_embedding(self.fake, caps=("completion",))
        with self.assertRaises(RunRefused) as caught:
            self.prepare(conditions=["C"])
        self.assertIn("embedding support", str(caught.exception))

    def test_a_run_of_c_goes_end_to_end_and_every_row_says_what_the_router_chose(self):
        code, text = self.run_cli("--conditions", "C")
        self.assertEqual(code, 0, text)
        self.assertIn("router: nomic-embed-text digest eeeeeeeeeeee, top 2", text)
        rows = self.rows()
        self.assertEqual([r["condition"] for r in rows], ["C"] * 3)
        self.assertTrue(all(r["status"] == "scored" and r["passed"] for r in rows), [r.get("error") for r in rows])
        for r in rows:
            self.assertEqual(r["skills_loaded"], r["routing"]["skills"])
            self.assertEqual(len(r["routing"]["skills"]), 2)
            self.assertIn("files", r["routing"]["skills"])            # "files" is in the request and in the files text
            self.assertGreaterEqual(r["routing"]["seconds"], 0.0)
        sent = [b for m, p, b in self.fake.seen if p == "/api/chat" and "tools" in b]
        offered = {t["function"]["name"] for t in sent[0]["tools"]}
        self.assertIn("list_dir", offered)
        self.assertNotIn("create_question", offered if "quiz" not in rows[0]["routing"]["skills"] else set())

    def test_the_request_is_embedded_once_per_run_and_the_skills_only_once(self):
        self.run_cli("--conditions", "C")
        embeds = [b for m, p, b in self.fake.seen if p == "/api/embed"]
        self.assertEqual(len(embeds), 1 + 3)
        self.assertEqual(embeds[1]["input"], ["List the files in the docs folder."])

    def test_a_resume_with_another_top_k_is_refused(self):
        self.run_cli("--conditions", "C")
        with mock.patch("modules.router.TOP_K", 3):
            code, text = self.run_cli("--conditions", "C")
        self.assertEqual(code, 2)
        self.assertIn("router_top_k", text)

    def test_a_resume_with_another_embedding_model_file_is_refused(self):
        self.run_cli("--conditions", "C")
        serve(self.fake)                       # start again, because serve_embedding wraps what is there
        serve_embedding(self.fake, digest="f" * 64)
        code, text = self.run_cli("--conditions", "C")
        self.assertEqual(code, 2)
        self.assertIn("embed_model_digest", text)


class ConditionBRuns(Env):
    def test_a_run_of_b_offers_only_use_skill_first_needs_no_router_and_records_what_was_loaded(self):
        code, text = self.run_cli("--conditions", "B")
        self.assertEqual(code, 0, text)
        self.assertNotIn("router:", text)
        self.assertEqual([p for m, p, b in self.fake.seen if p == "/api/embed"], [])
        sent = [b for m, p, b in self.fake.seen if p == "/api/chat" and "tools" in b]
        self.assertEqual([t["function"]["name"] for t in sent[0]["tools"]], ["use_skill"])
        rows = self.rows()
        self.assertEqual([r["condition"] for r in rows], ["B"] * 3)
        # The fake model calls list_dir at once, which is not loaded, so the call is an unknown tool. Its answer
        # still names the right files, so F1's checks pass: nothing in F1 needs the call to have worked.
        self.assertTrue(all(r["status"] == "scored" and r["skills_loaded"] == [] for r in rows))
        self.assertTrue(all(r["calls"][0]["rule"] == "unknown-tool" for r in rows))

    def test_a_plan_can_hold_conditions_a_b_c_and_d_together(self):
        serve_embedding(self.fake)
        plan, meta, tasks, client, router = self.prepare(conditions=["A", "B", "C", "D"])
        self.assertEqual({i["condition"] for i in plan["items"]}, {"A", "B", "C", "D"})
        self.assertEqual(len(plan["items"]), 12)


class StoppingRule(unittest.TestCase):
    def test_a_success_in_between_resets_the_count(self):
        tmp = tempfile.mkdtemp(prefix="hb_stop_")
        self.addCleanup(shutil.rmtree, tmp, True)
        tasks = [t for t in evalrun.load_eval()["tasks"] if t["id"] == "F1"]
        plan = make_plan(tasks, ["A"], 5, 1)
        order = iter(["fail", "fail", "ok", "fail", "fail"])     # the plan shuffles runs, so go by call order

        class Flaky:
            def reply(self, history, tools):
                raise ConnectionError("down")

        def factory(t, c, r):
            if next(order) == "fail":
                return Flaky()
            return evalrun.ScriptedModel([evalrun.ToolCall("list_dir", {"path": "docs"}),
                                          evalrun.Final("The docs folder has readme.txt and guide.md.")])
        done = execute_plan(plan, tasks, factory, tmp, max_consecutive_failures=3)
        self.assertEqual(done, 5)

    def test_without_the_limit_every_failure_is_recorded_as_before(self):
        tmp = tempfile.mkdtemp(prefix="hb_stop_")
        self.addCleanup(shutil.rmtree, tmp, True)
        tasks = [t for t in evalrun.load_eval()["tasks"] if t["id"] == "F1"]
        plan = make_plan(tasks, ["A"], 4, 1)

        class Down:
            def reply(self, history, tools):
                raise ConnectionError("down")
        self.assertEqual(execute_plan(plan, tasks, lambda t, c, r: Down(), tmp), 4)


class WhatTheReportShows(Env):
    def test_a_step_whose_prompt_count_is_far_too_low_is_counted_as_suspected_truncation(self):
        serve(self.fake, chat=lambda b: good_f1(b, prompt=12))
        self.assertEqual(self.run_cli()[0], 0)
        rep = report(self.out)["conditions"]["A"]
        self.assertEqual(rep["steps_suspected_truncation"], rep["steps"])
        self.assertGreater(rep["steps"], 0)

    def test_normal_counts_are_not_flagged(self):
        self.run_cli()
        rep = report(self.out)["conditions"]["A"]
        self.assertEqual(rep["steps_suspected_truncation"], 0)

    def test_a_reply_with_two_calls_is_counted(self):
        serve(self.fake, chat=lambda b: good_f1(b, extra_calls=1))
        self.run_cli()
        rep = report(self.out)["conditions"]["A"]
        self.assertEqual(rep["runs_with_dropped_calls"], 3)

    def test_a_reply_that_is_empty_after_generated_tokens_is_counted_and_filed_as_an_invalid_call(self):
        serve(self.fake, chat=lambda b: (200, chat_reply({"content": ""}, completion=28)))
        self.run_cli()
        rep = report(self.out)["conditions"]["A"]
        self.assertEqual(rep["runs_with_lost_calls"], 3)
        self.assertEqual(rep["failure_kinds"]["by_kind"]["invalid_format"], 3)

    def test_a_clean_run_has_no_lost_calls(self):
        self.run_cli()
        self.assertEqual(report(self.out)["conditions"]["A"]["runs_with_lost_calls"], 0)

    def test_a_clean_run_has_no_dropped_calls(self):
        self.run_cli()
        self.assertEqual(report(self.out)["conditions"]["A"]["runs_with_dropped_calls"], 0)


if __name__ == "__main__":
    unittest.main()
