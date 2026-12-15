"""
Follow-up requests: what the agent loop remembers between requests at the prompt (docs/CONVERSATION.md).

The first request of a session must be exactly what the evaluation measures, so most of what is checked here is what
is NOT carried over: tool results, harness sentences, anything past the limits.
"""

import copy
import io
import os
import shutil
import tempfile
import unittest
from unittest import mock

from rich.console import Console

import main
from modules import agent_loop, conversation as conv
from modules.conversation import Conversation
from modules.ollama_chat import ChatReply
from modules.toolsession import build_broker


class Chat:
    def __init__(self, replies):
        self.replies, self.histories = list(replies), []

    def reply(self, history, tools):
        self.histories.append(copy.deepcopy(history))
        k = len(self.histories) - 1
        return self.replies[k] if k < len(self.replies) else ChatReply(text="finished")


class TheMemory(unittest.TestCase):
    def test_exchanges_come_back_as_user_and_assistant_messages_in_order(self):
        c = Conversation()
        c.remember("make a note", "Created notes/a.md")
        c.remember("add a heading", "Done")
        self.assertEqual(c.messages(), [
            {"role": "user", "content": "make a note"}, {"role": "assistant", "content": "Created notes/a.md"},
            {"role": "user", "content": "add a heading"}, {"role": "assistant", "content": "Done"}])

    def test_it_starts_empty_and_new_empties_it(self):
        c = Conversation()
        self.assertEqual((len(c), c.messages()), (0, []))
        c.remember("a", "b")
        c.clear()
        self.assertEqual((len(c), c.messages()), (0, []))

    def test_only_the_last_few_exchanges_are_kept(self):
        c = Conversation()
        for i in range(conv.MAX_EXCHANGES + 3):
            c.remember(f"q{i}", f"a{i}")
        self.assertEqual(len(c), conv.MAX_EXCHANGES)
        self.assertEqual(c.messages()[0]["content"], "q3")

    def test_a_long_answer_is_cut_and_says_so(self):
        c = Conversation()
        c.remember("list", "x" * 10000)
        kept = c.messages()[1]["content"]
        self.assertEqual(len(kept), conv.MAX_ANSWER_CHARS)
        self.assertTrue(kept.endswith(conv.CUT))

    def test_the_oldest_go_first_when_the_total_is_too_long_and_the_newest_always_stays(self):
        c = Conversation()
        for i in range(5):
            c.remember(f"q{i}", str(i) * 1400)
        total = sum(len(m["content"]) for m in c.messages())
        self.assertLessEqual(total, conv.MAX_CHARS + 1)
        self.assertEqual(c.messages()[-2]["content"], "q4")
        one = Conversation()
        one.remember("q", "a" * 5000)
        self.assertEqual(len(one), 1)


class InTheLoop(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="hb_conv_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.vault = os.path.join(self.tmp, "vault")
        os.makedirs(os.path.join(self.vault, "notes"))
        with open(os.path.join(self.vault, "notes", "a.txt"), "w", newline="") as f:
            f.write("SECRET-FILE-TEXT\n")
        self.broker = build_broker(self.vault, [self.vault], asker=lambda q: False, data_dir=os.path.join(self.tmp, "data"),
                                   launcher=lambda k, t: None, apps_source=lambda: [])

    def run_loop(self, text, model, conversation=None):
        return agent_loop.run_agent_loop(text, broker=self.broker, model=model, conversation=conversation)

    def test_without_a_conversation_the_first_message_is_the_request_alone(self):
        chat = Chat([ChatReply(text="ok")])
        self.run_loop("list my notes", chat)
        self.assertEqual(chat.histories[0], [{"role": "user", "content": "list my notes"}])

    def test_the_first_request_of_a_session_is_the_same_as_without_a_conversation(self):
        chat = Chat([ChatReply(text="ok")])
        self.run_loop("list my notes", chat, Conversation())
        self.assertEqual(chat.histories[0], [{"role": "user", "content": "list my notes"}])

    def test_a_follow_up_sees_the_earlier_request_and_answer_in_front_of_it(self):
        c = Conversation()
        self.run_loop("create notes/ideas.md", Chat([ChatReply(text="Created notes/ideas.md")]), c)
        second = Chat([ChatReply(text="Added")])
        self.run_loop("now add a heading to it", second, c)
        self.assertEqual(second.histories[0], [
            {"role": "user", "content": "create notes/ideas.md"},
            {"role": "assistant", "content": "Created notes/ideas.md"},
            {"role": "user", "content": "now add a heading to it"}])

    def test_tool_calls_and_their_results_are_not_carried_over(self):
        c = Conversation()
        first = Chat([ChatReply(tool="read_file", args={"path": "notes/a.txt"}), ChatReply(text="It says hello")])
        self.run_loop("read a.txt", first, c)
        self.assertIn("SECRET-FILE-TEXT", str(first.histories[1]))          # the first request did see the file
        second = Chat([ChatReply(text="ok")])
        self.run_loop("and now?", second, c)
        self.assertNotIn("SECRET-FILE-TEXT", str(second.histories[0]))
        self.assertEqual([m["role"] for m in second.histories[0]], ["user", "assistant", "user"])

    def test_a_request_that_ended_without_an_answer_is_not_remembered(self):
        c = Conversation()
        looping = Chat([ChatReply(tool="list_dir", args={"path": "notes"})] * 5)
        out = agent_loop.run_agent_loop("list notes", broker=self.broker, model=looping, conversation=c, max_iterations=3)
        self.assertTrue(out.startswith("Stopped after 3 steps"))
        self.assertEqual(len(c), 0)

    def test_an_empty_reply_is_not_remembered(self):
        c = Conversation()
        self.run_loop("hello", Chat([ChatReply(text="")]), c)
        self.assertEqual(len(c), 0)

    def test_a_halted_loop_is_not_remembered(self):
        from modules.llm_client import LLMConnectionError

        class Down:
            def reply(self, history, tools):
                raise LLMConnectionError("down")
        c = Conversation()
        self.assertIn("halted", self.run_loop("hi", Down(), c))
        self.assertEqual(len(c), 0)


class InTheCli(unittest.TestCase):
    def setUp(self):
        self.vault = tempfile.mkdtemp(prefix="hb_convcli_")
        self.addCleanup(shutil.rmtree, self.vault, True)

    def run_cli(self, *lines):
        out, seen = io.StringIO(), []

        def fake_loop(text, model_id=None, vault_path=None, conversation=None):
            seen.append((text, len(conversation)))
            conversation.remember(text, f"answer {len(seen)}")
            return f"answer {len(seen)}"
        patches = [
            mock.patch("builtins.input", side_effect=list(lines) + ["exit"]),
            mock.patch.object(main, "OllamaServerManager"),
            mock.patch.object(main, "console", Console(file=out, width=300)),
            mock.patch.object(main, "OBSIDIAN_VAULT_PATH", self.vault),
            mock.patch.object(main, "load_config", return_value={}),
            mock.patch.object(main, "load_features", return_value={}),
            mock.patch.object(main.mem, "get_mode", return_value="default"),
            mock.patch.object(main.mem, "get_enabled_features", return_value=[]),
            mock.patch.object(main, "get_installed_ollama_models", return_value=["qwen2.5:7b"]),
            mock.patch("modules.agent_loop.run_agent_loop", side_effect=fake_loop),
        ]
        started = [p.start() for p in patches]
        started[1].return_value.start.return_value = True
        try:
            main.main()
        finally:
            for p in reversed(patches):
                p.stop()
        return out.getvalue(), seen

    def test_requests_share_one_conversation(self):
        _, seen = self.run_cli("first request", "second request", "third request")
        self.assertEqual(seen, [("first request", 0), ("second request", 1), ("third request", 2)])

    def test_new_starts_over(self):
        out, seen = self.run_cli("first request", "second request", "new", "third request")
        self.assertEqual([n for _, n in seen], [0, 1, 0])
        self.assertIn("Started a new conversation", out)

    def test_commands_are_not_part_of_the_conversation(self):
        _, seen = self.run_cli("first request", "help", "second request")
        self.assertEqual([n for _, n in seen], [0, 1])

    def test_granting_a_new_folder_starts_over(self):
        other = tempfile.mkdtemp(prefix="hb_convother_")
        self.addCleanup(shutil.rmtree, other, True)
        here, tmp = os.getcwd(), tempfile.mkdtemp(prefix="hb_convcfg_")
        self.addCleanup(shutil.rmtree, tmp, True)
        os.chdir(tmp)                                            # config.json is written to the working folder
        self.addCleanup(os.chdir, here)
        _, seen = self.run_cli("first request", f"grant {other}", "second request")
        self.assertEqual([n for _, n in seen], [0, 0])


if __name__ == "__main__":
    unittest.main()
