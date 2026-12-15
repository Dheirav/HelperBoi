"""The agent loop on native tool calls (modules/agent_loop.py, docs/M2.md step 5).

The loop is meant to take the same path as the evaluation in modules/evalrun.py, so several tests below pin the
things that make that true: the same first message and tools, no system prompt, the same limits.
Run: .venv/bin/python -m unittest test_agent_loop -v
"""
import copy
import logging
import os
import shutil
import tempfile
import unittest
from unittest import mock

from modules import agent_loop, evalrun
from modules.llm_client import LLMAPIError, LLMConnectionError, LLMError
from modules.ollama_chat import ChatReply
from modules.toolsession import build_broker


def call(tool, /, **args):
    return ChatReply(tool=tool, args=args)


class Chat:
    def __init__(self, replies, clock=None, tick=0.0):
        self.replies, self.histories, self.tools = list(replies), [], None
        self.clock, self.tick = clock, tick

    def reply(self, history, tools):
        self.histories.append(copy.deepcopy(history))
        self.tools = tools
        if self.clock:
            self.clock[0] += self.tick
        k = len(self.histories) - 1
        return self.replies[k] if k < len(self.replies) else ChatReply(text="finished")


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="hb_loop_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.vault = os.path.join(self.tmp, "vault")
        os.makedirs(os.path.join(self.vault, "notes"))
        with open(os.path.join(self.vault, "notes", "a.txt"), "w", newline="") as f:
            f.write("alpha\n")
        with open(os.path.join(self.vault, "notes", "big.txt"), "w", newline="") as f:
            f.write("x" * 7000)
        self.broker = build_broker(self.vault, [self.vault], asker=lambda q: False, data_dir=os.path.join(self.tmp, "data"),
                                   launcher=lambda k, t: None, apps_source=lambda: [])

    def run_loop(self, model, **kw):
        return agent_loop.run_agent_loop("list my notes", broker=self.broker, model=model, **kw)


class TheConversation(Env):
    def test_the_first_message_is_the_users_request_alone_and_all_tools_are_offered(self):
        chat = Chat([ChatReply(text="done")])
        self.assertEqual(self.run_loop(chat), "done")
        # No system prompt: the evaluation sends none, so adding one here would be an unmeasured change.
        self.assertEqual(chat.histories[0], [{"role": "user", "content": "list my notes"}])
        self.assertEqual(chat.tools, self.broker.registry.export_schemas())

    def test_the_same_first_message_and_tools_as_the_evaluation_sends(self):
        seen = {}

        class Spy:
            def reply(self, history, tools):
                seen["history"], seen["tools"] = copy.deepcopy(history), tools
                return evalrun.ModelReply(text="done")
        task = next(t for t in evalrun.load_eval()["tasks"] if t["id"] == "F1")
        evalrun.run_task(task, "A", 1, Spy())
        self.assertEqual(seen["history"], [{"role": "user", "content": task["prompt"]}])
        self.assertTrue(all(set(t) == {"type", "function"} for t in seen["tools"]))

    def test_a_tool_call_and_its_result_go_back_in_the_chat_shape(self):
        chat = Chat([call("read_file", path="notes/a.txt")])
        self.run_loop(chat)
        second = chat.histories[1]
        self.assertEqual(second[1], {"role": "assistant", "tool_calls": [{"function": {"name": "read_file", "arguments": {"path": "notes/a.txt"}}}]})
        self.assertEqual(second[2], {"role": "tool", "name": "read_file", "content": "alpha\n"})

    def test_the_history_has_the_shape_the_evaluation_writes(self):
        seen = []

        class Spy:
            def reply(self, history, tools):
                seen.append(copy.deepcopy(history))
                return evalrun.ModelReply(tool="list_dir", args={"path": "docs"}) if len(seen) == 1 else evalrun.ModelReply(text="done")
        task = next(t for t in evalrun.load_eval()["tasks"] if t["id"] == "F1")
        evalrun.run_task(task, "A", 1, Spy())
        chat = Chat([call("list_dir", path="notes")])
        self.run_loop(chat)
        for theirs, ours in zip(seen[1][1:], chat.histories[1][1:]):
            self.assertEqual(set(theirs), set(ours))
            self.assertEqual(theirs["role"], ours["role"])

    def test_the_final_text_is_the_answer(self):
        self.assertEqual(self.run_loop(Chat([call("list_dir", path="notes"), ChatReply(text="Two files.")])), "Two files.")

    def test_an_empty_answer_says_so_and_does_not_return_nothing(self):
        self.assertEqual(self.run_loop(Chat([ChatReply(text="")])), "(the model gave no answer)")

    def test_a_result_goes_back_whole_because_the_evaluation_does_not_cut_it_either(self):
        chat = Chat([call("read_file", path="notes/big.txt")])
        self.run_loop(chat)
        self.assertEqual(chat.histories[1][2]["content"], "x" * 7000)

    def test_the_name_is_not_tidied_so_a_loosely_written_name_is_refused(self):
        # Same as the evaluation: broker.call(reply.tool, reply.args), nothing in between.
        chat = Chat([call("Read_File", path="notes/a.txt")])
        self.run_loop(chat)
        self.assertIn("no tool named", chat.histories[1][2]["content"].lower())
        self.assertEqual([r["decision"] for r in self.broker.log.read()], ["blocked"])


class TheLimits(Env):
    def test_it_stops_after_ten_steps_and_says_what_the_last_result_was(self):
        chat = Chat([call("read_file", path="notes/a.txt")] * 20)
        out = self.run_loop(chat)
        self.assertEqual(len(chat.histories), agent_loop.MAX_STEPS == 10 and 10)
        self.assertIn("Stopped after 10 steps", out)
        self.assertIn("alpha", out)

    def test_the_step_limit_can_be_set(self):
        chat = Chat([call("list_dir", path="notes")] * 9)
        self.run_loop(chat, max_iterations=3)
        self.assertEqual(len(chat.histories), 3)

    def test_no_steps_asks_nobody_and_runs_nothing(self):
        for n in (0, -1):
            chat = Chat([])
            self.assertEqual(self.run_loop(chat, max_iterations=n), "Completed max iterations.")
            self.assertEqual(chat.histories, [])
        self.assertEqual(self.broker.log.read(), [])

    def test_the_time_limit_is_checked_before_each_reply(self):
        clock = [0.0]
        chat = Chat([call("list_dir", path="notes")] * 10, clock=clock, tick=50.0)
        out = self.run_loop(chat, clock=lambda: clock[0])
        # 50 s per reply: the third reply starts at 100 s (allowed), the fourth would start at 150 s (over 120).
        self.assertEqual(len(chat.histories), 3)
        self.assertIn("120 second limit", out)

    def test_the_defaults_are_the_evaluations(self):
        self.assertEqual((agent_loop.MAX_STEPS, agent_loop.TIME_LIMIT), (10, 120.0))
        import inspect
        defaults = inspect.signature(evalrun.run_task).parameters
        self.assertEqual((defaults["max_steps"].default, defaults["time_limit"].default), (10, 120.0))


class WhenTheModelFails(Env):
    def test_an_ollama_error_halts_with_its_reason(self):
        class Down:
            def reply(self, history, tools):
                raise LLMConnectionError("could not reach Ollama")
        out = self.run_loop(Down())
        self.assertIn("halted", out.lower())
        self.assertIn("could not reach", out)

    def test_any_other_error_is_reported_and_not_raised(self):
        class Broken:
            def reply(self, history, tools):
                raise RuntimeError("boom")
        out = self.run_loop(Broken())
        self.assertIn("encountered error", out)
        self.assertIn("boom", out)

    def test_a_reply_from_a_truncated_prompt_is_not_acted_on(self):
        bad = ChatReply(tool="write_file", args={"path": "notes/x.txt", "content": "x"}, extra={"suspected_truncation": True})
        out = self.run_loop(Chat([bad]))
        self.assertIn("too long", out)
        self.assertFalse(os.path.exists(os.path.join(self.vault, "notes", "x.txt")))
        self.assertEqual(self.broker.log.read(), [])

    def test_unknown_truncation_is_not_a_reason_to_stop(self):
        unsure = ChatReply(tool="list_dir", args={"path": "notes"}, extra={"suspected_truncation": None})
        self.assertEqual(self.run_loop(Chat([unsure, ChatReply(text="ok")])), "ok")

    def test_extra_tool_calls_are_logged_and_only_the_first_is_run(self):
        two = ChatReply(tool="list_dir", args={"path": "notes"}, extra={"dropped_calls": 1})
        with self.assertLogs("helperboi.agent_loop", level=logging.WARNING) as logs:
            self.run_loop(Chat([two]))
        self.assertTrue(any("only the first" in m for m in logs.output))
        self.assertEqual(len(self.broker.log.read()), 1)


class ChoosingTheModel(unittest.TestCase):
    def test_a_named_model_is_resolved_by_the_router(self):
        with mock.patch.object(agent_loop, "get_llm_model", return_value={"model": "mistral:latest", "endpoint": "e"}) as g:
            self.assertEqual(agent_loop.choose_model("mistral")["model"], "mistral:latest")
        g.assert_called_once_with("mistral")

    def test_without_one_the_evaluated_model_is_used_when_it_is_installed(self):
        with mock.patch.object(agent_loop, "get_installed_ollama_models", return_value=["llama3:latest", "qwen2.5:7b"]), \
                mock.patch.object(agent_loop, "get_llm_model") as g:
            info = agent_loop.choose_model(None, "anything about code")
        self.assertEqual(info["model"], "qwen2.5:7b")
        g.assert_not_called()

    def test_without_it_the_old_routers_choice_is_the_fallback(self):
        with mock.patch.object(agent_loop, "get_installed_ollama_models", return_value=["llama3:latest"]), \
                mock.patch.object(agent_loop, "select_best_model_for_task", return_value="llama3") as s, \
                mock.patch.object(agent_loop, "get_llm_model", return_value={"model": "llama3:latest", "endpoint": "e"}):
            self.assertEqual(agent_loop.choose_model(None, "hi")["model"], "llama3:latest")
        s.assert_called_once()

    def test_a_server_with_nothing_listed_uses_the_fallback_too(self):
        with mock.patch.object(agent_loop, "get_installed_ollama_models", return_value=None), \
                mock.patch.object(agent_loop, "get_llm_model", return_value={"model": "m", "endpoint": "e"}):
            self.assertEqual(agent_loop.choose_model(None, "hi")["model"], "m")

    def test_a_model_that_cannot_call_tools_stops_the_loop_with_a_hint(self):
        with mock.patch.object(agent_loop, "choose_model", return_value={"model": "llama3:latest", "endpoint": "http://x"}), \
                mock.patch("modules.ollama_chat.OllamaChat.ensure_ready", side_effect=LLMError("llama3:latest does not list tool support")):
            out = agent_loop.run_agent_loop("hi", broker=mock.MagicMock())
        self.assertIn("halted", out.lower())
        self.assertIn("does not list tool support", out)
        self.assertIn("qwen2.5:7b", out)

    def test_a_model_that_is_not_pulled_stops_the_loop(self):
        with mock.patch.object(agent_loop, "choose_model", return_value={"model": "nope", "endpoint": "http://x"}), \
                mock.patch("modules.ollama_chat.OllamaChat.ensure_ready", side_effect=LLMAPIError(404, "model 'nope' is not pulled")):
            out = agent_loop.run_agent_loop("hi", broker=mock.MagicMock())
        self.assertIn("not pulled", out)

    def test_a_ready_model_is_built_with_the_endpoint_it_was_given(self):
        built = {}

        class Fake(agent_loop.OllamaChat):
            def __init__(self, model, endpoint=None, **kw):
                built["args"] = (model, endpoint)
                self.model = model

            def ensure_ready(self):
                return {}

            def is_loaded(self):
                return True

            def reply(self, history, tools):
                return ChatReply(text="hello")
        with mock.patch.object(agent_loop, "OllamaChat", Fake), \
                mock.patch.object(agent_loop, "choose_model", return_value={"model": "qwen2.5:7b", "endpoint": "http://h:1"}):
            self.assertEqual(agent_loop.run_agent_loop("hi", broker=mock.MagicMock(registry=mock.MagicMock(export_schemas=lambda: []))), "hello")
        self.assertEqual(built["args"], ("qwen2.5:7b", "http://h:1"))


class ColdStart(unittest.TestCase):
    def run_with(self, loaded):
        """A clock that only moves when the model is loaded, by far more than the time limit."""
        now, warmed = [0.0], []

        class Fake(agent_loop.OllamaChat):
            def __init__(self, model, endpoint=None, **kw):
                self.model = model

            def ensure_ready(self):
                return {}

            def is_loaded(self):
                return loaded

            def warm_up(self):
                warmed.append(True)
                now[0] += 500

            def reply(self, history, tools):
                return ChatReply(text="hello")

        broker = mock.MagicMock(registry=mock.MagicMock(export_schemas=lambda: []))
        with mock.patch.object(agent_loop, "OllamaChat", Fake), \
                mock.patch.object(agent_loop, "choose_model", return_value={"model": "m", "endpoint": "http://h:1"}):
            return agent_loop.run_agent_loop("hi", broker=broker, clock=lambda: now[0]), warmed

    def test_loading_the_model_does_not_count_against_the_time_limit(self):
        self.assertEqual(self.run_with(loaded=False), ("hello", [True]))

    def test_a_model_already_in_memory_is_not_warmed_again(self):
        self.assertEqual(self.run_with(loaded=True), ("hello", []))


class WhatIsGone(unittest.TestCase):
    def test_the_text_protocol_is_gone(self):
        for name in ("call_ollama", "describe_tools", "_parse_input", "re"):
            self.assertFalse(hasattr(agent_loop, name), name)

    def test_the_cli_still_calls_the_loop_with_the_same_arguments(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertIn("run_agent_loop(raw_text, model_id=model_id, vault_path=OBSIDIAN_VAULT_PATH, conversation=conversation)", source)


if __name__ == "__main__":
    unittest.main()
