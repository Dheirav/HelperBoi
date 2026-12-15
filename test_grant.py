"""
`grant <folder>`: the person chooses the one folder file requests work in, from the prompt.

The grant is the boundary every file tool is checked against, so the tests cover what must not happen as much as what
should: a missing folder, a drive root or the home folder, a sentence mistaken for the command, a config that is not
ours to overwrite, and the model reaching the command through the agent.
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
from modules import grant


class SaveGrant(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hb_grant_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.folder = os.path.join(self.tmp, "My Notes")          # a space, as real folders have
        os.mkdir(self.folder)
        self.config = os.path.join(self.tmp, "config.json")

    def read(self):
        with open(self.config, encoding="utf-8") as f:
            return json.load(f)

    def test_a_folder_is_saved_and_other_settings_are_kept(self):
        with open(self.config, "w", encoding="utf-8") as f:
            json.dump({"mode": "study", "profiles": {"a": 1}}, f)
        ok, message, resolved = grant.save_grant(self.folder, self.config)
        self.assertTrue(ok, message)
        self.assertEqual(resolved, os.path.abspath(self.folder))
        self.assertEqual(self.read(), {"mode": "study", "profiles": {"a": 1}, "obsidian_vault_path": self.folder.replace("\\", "/")})

    def test_no_config_yet_is_fine_and_quotes_around_a_pasted_path_are_dropped(self):
        ok, message, _ = grant.save_grant(f'"{self.folder}"', self.config)
        self.assertTrue(ok, message)
        self.assertEqual(self.read()["obsidian_vault_path"], self.folder.replace("\\", "/"))

    def test_a_missing_folder_changes_nothing(self):
        ok, message, resolved = grant.save_grant(os.path.join(self.tmp, "nope"), self.config)
        self.assertFalse(ok)
        self.assertIn("no folder", message.lower())
        self.assertEqual(resolved, "")
        self.assertFalse(os.path.exists(self.config))

    def test_a_file_is_not_a_folder(self):
        path = os.path.join(self.tmp, "a.txt")
        open(path, "w").close()
        self.assertFalse(grant.save_grant(path, self.config)[0])

    def test_the_top_of_a_drive_and_the_home_folder_are_refused_with_the_reason(self):
        for text in (os.path.abspath(os.sep), os.path.expanduser("~")):
            with self.subTest(text=text):
                ok, message, _ = grant.save_grant(text, self.config)
                self.assertFalse(ok)
                self.assertIn("Pick a folder inside it", message)
        self.assertFalse(os.path.exists(self.config))

    def test_an_empty_answer_is_refused(self):
        self.assertFalse(grant.save_grant("   ", self.config)[0])

    def test_a_config_that_cannot_be_read_is_not_overwritten(self):
        with open(self.config, "w", encoding="utf-8") as f:
            f.write("{ this is not json")
        ok, message, _ = grant.save_grant(self.folder, self.config)
        self.assertFalse(ok)
        self.assertIn("could not be read", message)
        with open(self.config, encoding="utf-8") as f:
            self.assertEqual(f.read(), "{ this is not json")

    def test_a_failed_write_leaves_the_old_config_and_no_temporary_file(self):
        with open(self.config, "w", encoding="utf-8") as f:
            json.dump({"mode": "study"}, f)
        with mock.patch("modules.grant.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                grant.save_grant(self.folder, self.config)
        self.assertEqual(self.read(), {"mode": "study"})
        self.assertEqual(sorted(os.listdir(self.tmp)), ["My Notes", "config.json"])


class PathOrSentence(unittest.TestCase):
    def test_a_path_starts_like_one_and_a_sentence_does_not(self):
        for text in ("C:\\Users\\me\\My Notes", "D:/notes", "~/notes", "/home/me/notes", "\\\\server\\share", '"C:\\a b"'):
            self.assertTrue(main.looks_like_path(text), text)
        for text in ("access to reports/q3", "me access to my notes", "the notes folder", "", "  "):
            self.assertFalse(main.looks_like_path(text), text)


class InTheCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hb_grantcli_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.folder = os.path.join(self.tmp, "vault")
        os.mkdir(self.folder)
        self.here = os.getcwd()
        os.chdir(self.tmp)                         # the config is written to ./config.json
        self.addCleanup(os.chdir, self.here)

    def run_cli(self, *lines, vault=""):
        out = io.StringIO()
        patches = [
            mock.patch("builtins.input", side_effect=list(lines) + ["exit"]),
            mock.patch.object(main, "OllamaServerManager"),
            mock.patch.object(main, "console", Console(file=out, width=300)),
            mock.patch.object(main, "OBSIDIAN_VAULT_PATH", vault),
            mock.patch.object(main, "load_config", return_value={}),
            mock.patch.object(main, "load_features", return_value={}),
            mock.patch.object(main.mem, "get_mode", return_value="default"),
            mock.patch.object(main.mem, "get_enabled_features", return_value=[]),
            mock.patch.object(main, "get_installed_ollama_models", return_value=["qwen2.5:7b"]),
            mock.patch("modules.agent_loop.run_agent_loop", return_value="THE-ANSWER"),
        ]
        started = [p.start() for p in patches]
        started[1].return_value.start.return_value = True
        try:
            main.main()
        finally:
            for p in reversed(patches):
                p.stop()
        return out.getvalue(), started[9]

    def test_typing_grant_saves_the_folder_and_the_next_request_uses_it(self):
        out, agent = self.run_cli(f"grant {self.folder}", "list my notes")
        self.assertIn("Granted", out)
        with open("config.json", encoding="utf-8") as f:
            self.assertEqual(json.load(f)["obsidian_vault_path"], self.folder.replace("\\", "/"))
        agent.assert_called_once_with("list my notes", model_id=None, vault_path=os.path.abspath(self.folder), conversation=mock.ANY)

    def test_grant_alone_asks_for_the_folder(self):
        out, _ = self.run_cli("grant", self.folder)
        self.assertIn("Granted", out)

    def test_a_refused_folder_leaves_the_grant_as_it_was(self):
        out, agent = self.run_cli("grant /no/such/folder", "list my notes", vault=self.folder)
        self.assertIn("There is no folder", out)
        self.assertFalse(os.path.exists("config.json"))
        agent.assert_called_once_with("list my notes", model_id=None, vault_path=self.folder, conversation=mock.ANY)

    def test_a_sentence_that_starts_with_grant_goes_to_the_model_and_changes_nothing(self):
        out, agent = self.run_cli("grant access to reports/q3", vault=self.folder)
        agent.assert_called_once_with("grant access to reports/q3", model_id=None, vault_path=self.folder, conversation=mock.ANY)
        self.assertFalse(os.path.exists("config.json"))

    def test_the_model_has_no_tool_that_can_change_the_grant(self):
        from modules.toolsession import get_broker
        names = get_broker(self.folder).registry.names()
        self.assertTrue(names)                                     # a vacuous pass would prove nothing
        self.assertEqual([n for n in names if "grant" in n.lower() or "config" in n.lower()], [])

    def test_the_startup_note_tells_a_first_run_how_to_grant(self):
        with mock.patch.object(main, "OBSIDIAN_VAULT_PATH", ""):
            notes = main.startup_notes(True)
        self.assertTrue(any("grant <full path" in n for n in notes), notes)


if __name__ == "__main__":
    unittest.main()
