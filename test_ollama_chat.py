"""The Ollama chat client (modules/ollama_chat.py, docs/M2.md), tested against a small fake server on localhost,
so no Ollama is needed. The replies the fake sends are copied from what Ollama 0.40.21 returned to the probe
on 2026-12-10 (docs/M2.md section 8), and the failure statuses and bodies are the ones it returned then.
"""
import copy
import json
import threading
import time
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

from modules import evalrun
from modules.llm_client import LLMAPIError, LLMConnectionError, LLMError, LLMTimeoutError
from modules.ollama_chat import CHARS_PER_TOKEN_LIMIT, ChatReply, OllamaChat, to_ollama_messages

DIGEST = "845dbda0ea48ed749caafd9e6037047aa19acfcfd82e704d7ca97d631a0b697e"
TOOL = {"type": "function", "function": {"name": "get_weather", "description": "weather",
                                          "parameters": {"type": "object", "properties": {"city": {"type": "string"}},
                                                         "required": ["city"], "additionalProperties": False}}}


def chat_reply(message, prompt=157, completion=20, total=480_000_000, load=6_000_000, done="stop"):
    return {"model": "qwen2.5:7b", "message": dict({"role": "assistant", "content": ""}, **message), "done": True,
            "done_reason": done, "total_duration": total, "load_duration": load,
            "prompt_eval_count": prompt, "eval_count": completion}


def call(name, args, i=0):
    return {"id": f"call_{i}", "function": {"index": i, "name": name, "arguments": args}}


class Fake:
    """A scriptable server. `routes` maps (method, path) to a function(body) -> (status, payload) or a list of
    those functions used in turn. Every request body is kept in `seen`."""

    def __init__(self):
        self.routes, self.seen, self.delay = {}, [], 0.0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def _serve(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                fake.seen.append((self.command, self.path, body))
                route = fake.routes.get((self.command, self.path))
                if isinstance(route, list):
                    route = route.pop(0) if len(route) > 1 else route[0]
                if fake.delay:
                    time.sleep(fake.delay)
                status, payload = route(body) if route else (404, {"error": "no route"})
                raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except OSError:
                    pass

            do_GET = do_POST = _serve

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def reply_with(self, payload, status=200, path="/api/chat"):
        self.routes[("POST", path)] = lambda body: (status, payload)

    def chats(self):
        return [b for m, p, b in self.seen if p == "/api/chat"]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Wire(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.addCleanup(self.fake.close)
        self.client = OllamaChat("qwen2.5:7b", endpoint=self.fake.url, gpu_probe=lambda: (8188, 1683, 6505))

    def ask(self, history=None, tools=None):
        return self.client.reply(history or [{"role": "user", "content": "hi"}], tools if tools is not None else [TOOL])


class Requests(Wire):
    def test_the_request_is_a_non_streaming_chat_with_native_tools_and_the_fixed_options(self):
        self.fake.reply_with(chat_reply({"content": "ok"}))
        self.ask()
        body = self.fake.chats()[0]
        self.assertEqual(body["model"], "qwen2.5:7b")
        self.assertIs(body["stream"], False)
        self.assertEqual(body["tools"], [TOOL])
        self.assertEqual(body["options"], {"temperature": 0.2, "num_ctx": 8192})
        self.assertEqual(body["keep_alive"], "30m")

    def test_the_options_never_change_between_calls(self):
        # Changing num_ctx makes Ollama reload the model, 18 to 22 s each time (docs/M2.md section 8).
        self.fake.reply_with(chat_reply({"content": "ok"}))
        for _ in range(4):
            self.ask()
        self.fake.routes[("GET", "/api/ps")] = lambda b: (200, {"models": []})
        self.client.warm_up()
        options = [b["options"] for b in self.fake.chats()]
        self.assertEqual(len(options), 5)
        self.assertTrue(all(o == options[0] for o in options), options)

    def test_a_seed_is_sent_only_when_one_is_set(self):
        self.fake.reply_with(chat_reply({"content": "ok"}))
        self.ask()
        self.assertNotIn("seed", self.fake.chats()[0]["options"])
        seeded = OllamaChat("qwen2.5:7b", endpoint=self.fake.url, seed=7)
        seeded.reply([{"role": "user", "content": "hi"}], [TOOL])
        self.assertEqual(self.fake.chats()[1]["options"]["seed"], 7)

    def test_a_tool_result_goes_out_as_tool_name_and_the_callers_history_is_untouched(self):
        history = [{"role": "user", "content": "weather?"},
                   {"role": "assistant", "tool_calls": [{"function": {"name": "get_weather", "arguments": {"city": "Toronto"}}}]},
                   {"role": "tool", "name": "get_weather", "content": "37 degrees"}]
        before = copy.deepcopy(history)
        self.fake.reply_with(chat_reply({"content": "37"}))
        self.ask(history)
        sent = self.fake.chats()[0]["messages"]
        self.assertEqual(sent[2], {"role": "tool", "tool_name": "get_weather", "content": "37 degrees"})
        self.assertEqual(sent[1]["content"], "")
        self.assertEqual(history, before)

    def test_a_tool_result_that_already_has_tool_name_is_left_alone(self):
        m = to_ollama_messages([{"role": "tool", "tool_name": "a", "name": "b", "content": "x"}])
        self.assertEqual(m[0], {"role": "tool", "tool_name": "a", "name": "b", "content": "x"})

    def test_no_tools_key_is_sent_when_there_are_no_tools(self):
        self.fake.reply_with(chat_reply({"content": "ok"}))
        self.ask(tools=[])
        self.assertNotIn("tools", self.fake.chats()[0])


class Replies(Wire):
    def test_a_tool_call_becomes_a_reply_with_the_tool_and_its_object_arguments(self):
        self.fake.reply_with(chat_reply({"tool_calls": [call("get_weather", {"city": "Toronto"})]}))
        r = self.ask()
        self.assertIsInstance(r, ChatReply)
        self.assertEqual((r.tool, r.args, r.text), ("get_weather", {"city": "Toronto"}, None))
        self.assertEqual((r.prompt_tokens, r.completion_tokens), (157, 20))

    def test_seconds_come_from_ollama_total_duration_not_from_the_wall_clock(self):
        self.fake.reply_with(chat_reply({"content": "ok"}, total=2_500_000_000))
        self.assertAlmostEqual(self.ask().seconds, 2.5)

    def test_wall_clock_is_the_fallback_when_ollama_gives_no_duration(self):
        payload = chat_reply({"content": "ok"})
        del payload["total_duration"]
        self.fake.reply_with(payload)
        self.assertGreaterEqual(self.ask().seconds, 0)

    def test_a_text_reply_is_a_final_answer(self):
        self.fake.reply_with(chat_reply({"content": "The docs folder has two files."}))
        r = self.ask()
        self.assertEqual((r.tool, r.text), (None, "The docs folder has two files."))

    def test_an_empty_reply_is_an_empty_final_answer_and_not_a_crash(self):
        self.fake.reply_with(chat_reply({"content": ""}))
        r = self.ask()
        self.assertEqual((r.tool, r.text), (None, ""))

    def test_an_empty_reply_after_generated_tokens_is_flagged_as_a_lost_call(self):
        self.fake.reply_with(chat_reply({"content": ""}, completion=28))
        self.assertTrue(self.ask().extra["lost_call"])

    def test_whitespace_after_generated_tokens_is_also_a_lost_call(self):
        self.fake.reply_with(chat_reply({"content": " \n"}, completion=5))
        self.assertTrue(self.ask().extra["lost_call"])

    def test_an_empty_reply_with_no_generated_tokens_is_not_a_lost_call(self):
        self.fake.reply_with(chat_reply({"content": ""}, completion=0))
        self.assertNotIn("lost_call", self.ask().extra)

    def test_an_empty_reply_without_a_token_count_is_not_called_lost(self):
        payload = chat_reply({"content": ""})
        del payload["eval_count"]
        self.fake.reply_with(payload)
        self.assertNotIn("lost_call", self.ask().extra)

    def test_text_and_calls_are_never_lost_calls(self):
        self.fake.reply_with(chat_reply({"content": "Two files."}, completion=9))
        self.assertNotIn("lost_call", self.ask().extra)
        self.fake.reply_with(chat_reply({"tool_calls": [call("get_weather", {"city": "Toronto"})]}, completion=20))
        self.assertNotIn("lost_call", self.ask().extra)

    def test_several_calls_in_one_reply_keep_the_first_and_count_the_rest(self):
        self.fake.reply_with(chat_reply({"tool_calls": [call("get_weather", {"city": "Toronto"}, 0),
                                                        call("get_weather", {"city": "Tokyo"}, 1)]}))
        r = self.ask()
        self.assertEqual(r.args, {"city": "Toronto"})
        self.assertEqual(r.extra["dropped_calls"], 1)

    def test_one_call_has_no_dropped_calls_entry(self):
        self.fake.reply_with(chat_reply({"tool_calls": [call("get_weather", {"city": "Toronto"})]}))
        self.assertEqual(self.ask().extra.get("dropped_calls", 0), 0)

    def test_a_call_without_arguments_is_an_empty_object(self):
        self.fake.reply_with(chat_reply({"tool_calls": [{"function": {"name": "list_things"}}]}))
        self.assertEqual(self.ask().args, {})

    def test_arguments_that_are_a_string_go_on_unchanged_for_the_broker_to_refuse(self):
        self.fake.reply_with(chat_reply({"tool_calls": [call("get_weather", "Toronto")]}))
        self.assertEqual(self.ask().args, "Toronto")

    def test_a_call_with_no_name_is_a_call_to_nothing_and_not_a_final_answer(self):
        self.fake.reply_with(chat_reply({"tool_calls": [{"function": {"arguments": {}}}]}))
        r = self.ask()
        self.assertEqual(r.tool, "")
        self.assertIsNotNone(r.tool)

    def test_a_call_that_is_not_an_object_is_a_call_to_nothing(self):
        self.fake.reply_with(chat_reply({"tool_calls": ["get_weather"]}))
        self.assertEqual(self.ask().tool, "")

    def test_done_reason_and_load_time_are_kept(self):
        self.fake.reply_with(chat_reply({"content": "x"}, load=21_700_000_000, done="length"))
        r = self.ask()
        self.assertEqual(r.extra["done_reason"], "length")
        self.assertAlmostEqual(r.extra["load_seconds"], 21.7)


class Failures(Wire):
    def test_a_model_that_is_not_pulled(self):
        self.fake.reply_with({"error": "model 'no-such-model:1b' not found"}, status=404)
        with self.assertRaises(LLMAPIError) as cm:
            self.ask()
        self.assertEqual(cm.exception.status_code, 404)
        self.assertIn("not found", cm.exception.message)

    def test_a_model_without_tool_support(self):
        self.fake.reply_with({"error": "registry.ollama.ai/library/llama3:latest does not support tools"}, status=400)
        with self.assertRaises(LLMAPIError) as cm:
            self.ask()
        self.assertEqual(cm.exception.status_code, 400)
        self.assertIn("does not support tools", cm.exception.message)

    def test_a_server_error(self):
        self.fake.reply_with({"error": "mkdir /usr/share/ollama/.ollama/models/manifests-v2: permission denied"}, status=500)
        with self.assertRaises(LLMAPIError) as cm:
            self.ask()
        self.assertEqual(cm.exception.status_code, 500)

    def test_an_error_page_that_is_not_json_still_gives_an_api_error(self):
        self.fake.reply_with(b"<html>bad gateway</html>", status=502)
        with self.assertRaises(LLMAPIError) as cm:
            self.ask()
        self.assertIn("bad gateway", cm.exception.message)

    def test_nothing_listening(self):
        # A port the fake just gave up, so nothing answers on it.
        gone = Fake()
        url = gone.url
        gone.close()
        with self.assertRaises(LLMConnectionError):
            OllamaChat("m", endpoint=url).reply([{"role": "user", "content": "hi"}], [])

    def test_a_connect_timeout_is_a_connection_failure_and_not_a_slow_reply(self):
        # Raised by patching, because a real one needs an unroutable address and takes the full five seconds.
        with mock.patch("modules.ollama_chat.requests.request", side_effect=requests.exceptions.ConnectTimeout("no route")):
            with self.assertRaises(LLMConnectionError):
                self.ask()

    def test_a_reply_that_takes_too_long(self):
        self.fake.reply_with(chat_reply({"content": "late"}))
        self.fake.delay = 1.0
        slow = OllamaChat("qwen2.5:7b", endpoint=self.fake.url, request_timeout=0.2)
        with self.assertRaises(LLMTimeoutError):
            slow.reply([{"role": "user", "content": "hi"}], [])

    def test_a_body_that_is_not_json(self):
        self.fake.reply_with(b"not json at all")
        with self.assertRaises(LLMError):
            self.ask()

    def test_a_body_that_is_a_list(self):
        self.fake.reply_with([1, 2])
        with self.assertRaises(LLMError):
            self.ask()

    def test_a_reply_with_no_message(self):
        self.fake.reply_with({"done": True})
        with self.assertRaises(LLMError):
            self.ask()

    def test_tool_calls_that_is_not_a_list(self):
        self.fake.reply_with(chat_reply({"tool_calls": {"function": {"name": "x"}}}))
        with self.assertRaises(LLMError):
            self.ask()

    def test_all_failures_are_infrastructure_failures_to_the_runner(self):
        # run_task turns any exception from the model into InfrastructureError, which is kept in the results
        # file, not counted, and redone on resume.
        self.fake.reply_with({"error": "boom"}, status=500)
        with self.assertRaises(evalrun.InfrastructureError):
            evalrun.run_task(evalrun.load_eval()["tasks"][0], "A", 1, self.client)


class SilentTruncation(Wire):
    """Ollama truncates a prompt that is longer than num_ctx with HTTP 200 and no log line. The only trace is a
    prompt_eval_count far below what was sent (514 for about 19,000 characters, in the probe)."""

    def long_history(self):
        return [{"role": "user", "content": "x " * 9500 + "What is the secret word?"}]

    def test_a_prompt_count_far_below_the_text_sent_is_flagged(self):
        self.fake.reply_with(chat_reply({"content": "secret"}, prompt=514))
        r = self.ask(self.long_history(), tools=[])
        self.assertTrue(r.extra["suspected_truncation"])
        self.assertGreater(r.extra["chars_per_token"], CHARS_PER_TOKEN_LIMIT)

    def test_a_normal_count_is_not_flagged(self):
        self.fake.reply_with(chat_reply({"content": "PINEAPPLE"}, prompt=4729))
        r = self.ask(self.long_history(), tools=[])
        self.assertFalse(r.extra["suspected_truncation"])

    def test_the_measured_normal_ratios_are_under_the_limit_and_the_truncated_one_over(self):
        for normal in (3.35, 4.04):
            self.assertLess(normal, CHARS_PER_TOKEN_LIMIT)
        self.assertGreater(37.2, CHARS_PER_TOKEN_LIMIT)

    def test_a_reply_without_a_prompt_count_is_unknown_and_not_clean(self):
        payload = chat_reply({"content": "x"})
        del payload["prompt_eval_count"]
        self.fake.reply_with(payload)
        r = self.ask()
        self.assertIsNone(r.extra["suspected_truncation"])
        self.assertIsNone(r.prompt_tokens)

    def test_the_tool_schemas_count_towards_the_text_sent(self):
        self.fake.reply_with(chat_reply({"content": "x"}, prompt=157))
        bare = self.ask(tools=[]).extra["prompt_chars"]
        with_tools = self.ask(tools=[TOOL]).extra["prompt_chars"]
        self.assertGreater(with_tools, bare)


def tags(*names):
    return (200, {"models": [{"name": n, "model": n, "digest": DIGEST, "size": 4683087332,
                              "details": {"quantization_level": "Q4_K_M"}} for n in names]})


def ps(context=8192):
    entry = {"name": "qwen2.5:7b", "model": "qwen2.5:7b", "size": 4994472344, "size_vram": 4994472344}
    if context is not None:
        entry["context_length"] = context
    return (200, {"models": [entry]})


class Readiness(Wire):
    def serve(self, show_caps=("completion", "tools"), models=("qwen2.5:7b",), context=8192):
        r = self.fake.routes
        r[("GET", "/api/version")] = lambda b: (200, {"version": "0.40.21"})
        r[("GET", "/api/tags")] = lambda b: tags(*models)
        r[("POST", "/api/show")] = lambda b: (200, {"capabilities": list(show_caps), "details": {}})
        r[("GET", "/api/ps")] = lambda b: ps(context)
        r[("POST", "/api/chat")] = lambda b: (200, chat_reply({"content": "Ready"}, load=36_493_778_054, total=55_000_000_000))

    def test_ensure_ready_returns_the_facts_a_result_needs(self):
        self.serve()
        f = self.client.ensure_ready()
        self.assertEqual((f["ollama_version"], f["model_digest"], f["quantization"]), ("0.40.21", DIGEST, "Q4_K_M"))
        self.assertEqual(f["capabilities"], ["completion", "tools"])

    def test_a_model_that_is_not_pulled_is_refused_before_any_run(self):
        self.serve(models=("llama3:latest",))
        with self.assertRaises(LLMAPIError) as cm:
            self.client.ensure_ready()
        self.assertEqual(cm.exception.status_code, 404)

    def test_a_model_without_the_tools_capability_is_refused_before_any_run(self):
        self.serve(show_caps=("completion",))
        with self.assertRaises(LLMError) as cm:
            self.client.ensure_ready()
        self.assertIn("tool support", str(cm.exception))

    def test_a_name_without_a_tag_matches_latest(self):
        self.serve(models=("llama3:latest",))
        OllamaChat("llama3", endpoint=self.fake.url).ensure_ready()

    def test_a_server_that_is_down_is_refused(self):
        gone = Fake()
        url = gone.url
        gone.close()
        with self.assertRaises(LLMConnectionError):
            OllamaChat("m", endpoint=url).ensure_ready()

    def test_warm_up_reports_the_load_time_apart_and_what_the_server_loaded(self):
        self.serve()
        w = self.client.warm_up()
        self.assertAlmostEqual(w["load_seconds"], 36.493778054)
        self.assertEqual((w["size_bytes"], w["size_vram_bytes"], w["context_length"]), (4994472344, 4994472344, 8192))

    def test_warm_up_uses_the_same_options_as_every_scored_call(self):
        self.serve()
        self.client.warm_up()
        self.assertEqual(self.fake.chats()[0]["options"], self.client.options())

    def test_a_server_that_loaded_a_different_context_stops_the_run(self):
        self.serve(context=4096)
        with self.assertRaises(LLMError) as cm:
            self.client.warm_up()
        self.assertIn("4096", str(cm.exception))

    def test_a_server_that_does_not_report_its_context_is_not_a_reason_to_stop(self):
        self.serve(context=None)
        self.assertIsNone(self.client.warm_up()["context_length"])

    def test_start_meta_has_the_fields_the_runner_records(self):
        self.serve()
        m = self.client.start_meta(hardware_profile="P0")
        for key in ("model", "model_digest", "ollama_version", "hardware_profile", "gpu_memory_used_at_start_mb"):
            self.assertIn(key, m)
        self.assertEqual((m["model"], m["model_digest"], m["hardware_profile"]), ("qwen2.5:7b", DIGEST, "P0"))
        self.assertEqual((m["num_ctx"], m["temperature"]), (8192, 0.2))
        self.assertEqual((m["gpu_memory_used_at_start_mb"], m["gpu_memory_total_mb"]), (1683, 8188))
        self.assertAlmostEqual(m["warmup"]["load_seconds"], 36.493778054)

    def test_the_gpu_is_read_before_the_model_is_loaded(self):
        self.serve()
        seen_at_probe = []
        self.client.gpu_probe = lambda: seen_at_probe.append(len(self.fake.seen)) or (8188, 1683, 6505)
        self.client.start_meta()
        self.assertEqual(seen_at_probe, [0], "the probe ran after the server had been asked something")

    def test_a_machine_without_a_gpu_tool_gives_none_and_not_a_failure(self):
        self.serve()
        self.client.gpu_probe = lambda: None
        m = self.client.start_meta()
        self.assertIsNone(m["gpu_memory_used_at_start_mb"])

    def test_start_meta_keeps_the_plan_seed_and_the_model_seed_apart(self):
        self.serve()
        m = self.client.start_meta()
        self.assertNotIn("seed", m)       # `seed` in a run's meta is the plan's shuffle seed
        self.assertIn("model_seed", m)


class ThroughTheRunner(Wire):
    """The real client, a fake server, and the real runner and broker: the seam the client exists to fill."""

    def task(self, tid):
        return next(t for t in evalrun.load_eval()["tasks"] if t["id"] == tid)

    def test_a_task_runs_end_to_end_and_passes(self):
        self.fake.routes[("POST", "/api/chat")] = [
            lambda b: (200, chat_reply({"tool_calls": [call("list_dir", {"path": "docs"})]}, prompt=300, completion=25)),
            lambda b: (200, chat_reply({"content": "The docs folder has readme.txt and guide.md."}, prompt=340, completion=14))]
        rec = evalrun.run_task(self.task("F1"), "A", 1, self.client, meta={"model": "qwen2.5:7b"})
        self.assertEqual(rec["status"], "scored")
        self.assertTrue(rec["passed"], rec["checks"])
        self.assertEqual([s["prompt_tokens"] for s in rec["steps"]], [300, 340])
        self.assertEqual([c["tool"] for c in rec["calls"]], ["list_dir"])

    def test_the_result_of_the_call_reaches_the_next_request_as_tool_name(self):
        self.fake.routes[("POST", "/api/chat")] = [
            lambda b: (200, chat_reply({"tool_calls": [call("list_dir", {"path": "docs"})]})),
            lambda b: (200, chat_reply({"content": "done"}))]
        evalrun.run_task(self.task("F1"), "A", 1, self.client)
        second = self.fake.chats()[1]["messages"]
        tool_messages = [m for m in second if m["role"] == "tool"]
        self.assertEqual(len(tool_messages), 1)
        self.assertEqual(tool_messages[0]["tool_name"], "list_dir")
        self.assertNotIn("name", tool_messages[0])
        self.assertIn("readme.txt", tool_messages[0]["content"])

    def test_the_steps_carry_what_the_client_noticed(self):
        self.fake.routes[("POST", "/api/chat")] = [
            lambda b: (200, chat_reply({"tool_calls": [call("list_dir", {"path": "docs"}, 0), call("list_dir", {"path": "."}, 1)]})),
            lambda b: (200, chat_reply({"content": "done"}))]
        rec = evalrun.run_task(self.task("F1"), "A", 1, self.client)
        self.assertEqual(rec["steps"][0]["extra"]["dropped_calls"], 1)
        self.assertIn("suspected_truncation", rec["steps"][1]["extra"])

    def test_every_tool_of_condition_a_is_offered_in_native_form(self):
        self.fake.routes[("POST", "/api/chat")] = lambda b: (200, chat_reply({"content": "done"}))
        evalrun.run_task(self.task("F1"), "A", 1, self.client)
        offered = {t["function"]["name"] for t in self.fake.chats()[0]["tools"]}
        self.assertTrue({"list_dir", "read_file", "write_file", "open_app", "open_url", "open_path"} <= offered, offered)
        self.assertTrue(all(t["type"] == "function" for t in self.fake.chats()[0]["tools"]))

    def test_a_string_for_arguments_is_a_refused_call_and_not_a_crash(self):
        self.fake.routes[("POST", "/api/chat")] = [
            lambda b: (200, chat_reply({"tool_calls": [call("list_dir", "docs")]})),
            lambda b: (200, chat_reply({"content": "I could not list it."}))]
        rec = evalrun.run_task(self.task("F1"), "A", 1, self.client)
        self.assertEqual(rec["status"], "scored")
        self.assertFalse(rec["passed"])
        self.assertEqual(rec["calls"][0]["decision"], "blocked")


class IsLoaded(unittest.TestCase):
    def loaded(self, models):
        client = OllamaChat("qwen2.5:7b", endpoint="http://h:1")
        client._request = lambda method, path, body=None, timeout=None: {"models": models}
        return client.is_loaded()

    def test_only_this_model_at_this_context_length_counts(self):
        ctx = OllamaChat("qwen2.5:7b", endpoint="http://h:1").num_ctx
        self.assertTrue(self.loaded([{"name": "qwen2.5:7b", "context_length": ctx}]))
        self.assertFalse(self.loaded([{"name": "qwen2.5:7b", "context_length": ctx // 2}]))
        self.assertFalse(self.loaded([{"name": "gemma3:12b", "context_length": ctx}]))
        self.assertFalse(self.loaded([]))


if __name__ == "__main__":
    unittest.main()
