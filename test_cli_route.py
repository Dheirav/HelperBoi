"""
The CLI's routing and startup: which requests reach the agent, and what is started to serve them.

`main()` is run for real with scripted keyboard input. The agent, the server, the voice and the deep links are
stand-ins, so nothing is opened, started or sent to a model.
"""

import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from rich.console import Console

import main
from modules.cli_route import route
from modules.ollama_server import OllamaServerManager

HERE = os.path.dirname(os.path.abspath(__file__))


def eval_prompts():
    with open(os.path.join(HERE, "eval", "tasks.v2.json"), encoding="utf-8") as f:
        return [t["prompt"] for t in json.load(f)["tasks"]]


class Routing(unittest.TestCase):
    def test_every_evaluation_prompt_goes_to_the_agent_as_typed(self):
        for prompt in eval_prompts():
            got = route(prompt)
            self.assertEqual((got.kind, got.text), ("agent", prompt.strip()), prompt)

    def test_a_command_word_is_a_command_only_when_it_is_the_whole_request(self):
        self.assertEqual(route("status").kind, "status")
        self.assertEqual(route("  History ").kind, "history")
        for sentence in ("what is the status of the plan in notes", "backup the notes folder", "model of the data"):
            self.assertEqual(route(sentence).kind, "agent", sentence)

    def test_an_action_in_a_known_app_keeps_the_names_capitals(self):
        got = route("please send a message to Nivedita on WhatsApp")
        self.assertEqual(got.kind, "in_app")
        self.assertEqual(got.params["app_name"], "whatsapp")
        self.assertIn("Nivedita", got.params["target"])
        self.assertEqual(route("play Blinding Lights on Spotify").params["app_name"], "spotify")

    def test_a_request_about_files_is_not_taken_for_an_app_action(self):
        for sentence in ("Find the note that mentions hiring in notes",
                         "search for TODO in code",
                         "find the report in folder",
                         "Create a note that says call mom on whatsapp"):
            self.assertEqual(route(sentence).kind, "agent", sentence)

    def test_skills_and_contacts_have_to_be_asked_for_by_name(self):
        self.assertEqual(route("create_skill a dice roller").kind, "create_skill")
        self.assertEqual(route("learn about Rust ownership").kind, "agent")
        self.assertEqual(route("import contacts My Contacts.vcf").params["file_path"], "My Contacts.vcf")
        self.assertEqual(route("import_contacts a.vcf").params["file_path"], "a.vcf")
        got = route("skill dice Two D6", skills={"dice"})
        self.assertEqual(got.params, {"name": "dice", "input_text": "Two D6"})
        self.assertEqual(route("skill issue in my notes", skills={"dice"}).kind, "agent")


class Cli(unittest.TestCase):
    def setUp(self):
        self.vault = tempfile.mkdtemp(prefix="hb_cli_")
        self.addCleanup(shutil.rmtree, self.vault, True)

    def run_cli(self, *lines, server_up=True, installed=("qwen2.5:7b",), vault=None, extra=()):
        out = io.StringIO()
        patches = [
            mock.patch("builtins.input", side_effect=list(lines) + ["exit"]),
            mock.patch.object(main, "OllamaServerManager"),
            mock.patch.object(main, "console", Console(file=out, width=300)),
            mock.patch.object(main, "OBSIDIAN_VAULT_PATH", self.vault if vault is None else vault),
            mock.patch.object(main, "load_config", return_value={}),
            mock.patch.object(main, "load_features", return_value={}),
            mock.patch.object(main.mem, "get_mode", return_value="default"),
            mock.patch.object(main.mem, "get_enabled_features", return_value=[]),
            mock.patch.object(main, "get_installed_ollama_models", return_value=list(installed)),
            mock.patch("modules.agent_loop.run_agent_loop", return_value="THE-ANSWER"),
        ] + list(extra)
        started = [p.start() for p in patches]
        try:
            started[1].return_value.start.return_value = server_up
            main.main()
        finally:
            for p in reversed(patches):
                p.stop()
        self.manager = started[1]
        return out.getvalue(), started[9]

    def test_a_fresh_clone_has_no_config_file_and_still_loads(self):
        here = os.getcwd()
        os.chdir(self.vault)                       # an empty folder, so there is no config.json to find
        try:
            self.assertEqual(main.load_config(), {})
        finally:
            os.chdir(here)

    def test_a_typed_sentence_reaches_the_agent_with_its_capitals(self):
        typed = "Create notes/Ideas.md containing the text: Ship The Wizard"
        out, agent = self.run_cli(typed)
        agent.assert_called_once_with(typed, model_id=None, vault_path=self.vault, conversation=mock.ANY)
        self.assertEqual(out.count("THE-ANSWER"), 1)

    def test_an_answer_with_square_brackets_is_printed_as_it_is(self):
        out, _ = self.run_cli("what is in todo.txt",
                              extra=[mock.patch("modules.agent_loop.run_agent_loop", return_value="- [ ] buy [bold]milk")])
        self.assertIn("- [ ] buy [bold]milk", out)

    def test_command_words_and_blank_lines_do_not_reach_the_agent(self):
        out, agent = self.run_cli("HELP", "", "   ", "history",
                                  extra=[mock.patch.object(main.mem, "get_history", return_value=[])])
        agent.assert_not_called()
        self.assertIn("Command Reference", out)

    def test_a_sentence_starting_like_a_command_is_still_a_request(self):
        _, agent = self.run_cli("daemons are in which note?")
        agent.assert_called_once()

    def test_an_app_action_goes_to_the_deep_link_and_not_to_the_model(self):
        with mock.patch("modules.tools_extension.handle_in_app_action", return_value="LINKED") as link:
            out, agent = self.run_cli("Play Blinding Lights on Spotify")
        agent.assert_not_called()
        self.assertEqual(link.call_args.kwargs["app_name"], "spotify")
        self.assertIn("LINKED", out)

    def test_a_spoken_sentence_reaches_the_agent_too(self):
        heard = {}

        def speak_once(on_command_callback):
            heard["result"] = on_command_callback("List the files in the docs folder.")

        voice = [mock.patch("modules.voice_activation.start_voice_mode", side_effect=speak_once),
                 mock.patch("modules.voice_activation.speak")]
        out, agent = self.run_cli("voice", extra=voice)
        agent.assert_called_once()
        self.assertIn("THE-ANSWER", heard["result"])
        self.assertIn("THE-ANSWER", out)

    def test_what_is_missing_is_said_at_the_start(self):
        out, _ = self.run_cli(server_up=False, vault="")
        self.assertIn("could not be started", out)
        self.assertIn("No folder is granted", out)
        out, _ = self.run_cli(installed=("mistral:latest",))
        self.assertIn("ollama pull qwen2.5:7b", out)
        self.assertNotIn("No folder is granted", out)
        out, _ = self.run_cli()
        self.assertNotIn("ollama pull", out)

    def test_the_server_is_stopped_on_the_way_out(self):
        self.run_cli()
        self.manager.return_value.stop.assert_called_once_with()


class Server(unittest.TestCase):
    def manager(self, answers):
        """`answers` is what each successive reachability check returns."""
        m = OllamaServerManager(endpoint="http://127.0.0.1:1", timeout=5, clock=iter(range(100)).__next__,
                                sleep=lambda s: None)
        m.reachable = mock.Mock(side_effect=answers)
        return m

    def test_a_running_server_is_used_and_never_stopped(self):
        with mock.patch("subprocess.Popen") as popen:
            m = self.manager([True])
            self.assertTrue(m.start())
            m.stop()
        popen.assert_not_called()

    def test_otherwise_only_serve_is_started_without_the_terminal_and_then_stopped(self):
        with mock.patch("subprocess.Popen") as popen:
            popen.return_value.poll.return_value = None
            m = self.manager([False, False, True])
            self.assertTrue(m.start())
            m.stop()
        popen.assert_called_once()
        self.assertEqual(popen.call_args[0][0], ["ollama", "serve"])
        self.assertEqual(popen.call_args.kwargs["stdin"], -3)           # subprocess.DEVNULL
        popen.return_value.terminate.assert_called_once_with()

    def test_ollama_not_installed_is_an_answer_and_not_a_crash(self):
        with mock.patch("subprocess.Popen", side_effect=FileNotFoundError):
            self.assertFalse(self.manager([False]).start())

    def test_a_server_that_exits_or_never_answers_is_given_up_on_and_cleaned_up(self):
        for exit_code in (1, None):
            with mock.patch("subprocess.Popen") as popen:
                popen.return_value.poll.return_value = exit_code
                m = self.manager([False] * 50)
                self.assertFalse(m.start())
            popen.return_value.terminate.assert_called_once_with()
            self.assertIsNone(m.serve_proc)


if __name__ == "__main__":
    unittest.main()
