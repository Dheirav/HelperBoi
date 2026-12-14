"""The CLI side of the apps skill (docs/APPS.md section 4): the intents go through the broker, `in_app_action`
has lost its two holes, and the old open functions are gone.

Nothing here opens a window: the broker gets a stub launcher and a fixed app list, and `open_target` and
`subprocess.Popen` are patched wherever the old code could have reached them.
"""

import os
import shutil
import tempfile
import unittest
from unittest import mock

from modules import tools_extension
from modules.toolsession import build_broker, get_broker, urls_for_request
from skills.apps.tools import AppEntry

APPS = [AppEntry("Calculator", "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"),
        AppEntry("Discord", "com.squirrel.Discord.Discord"),
        AppEntry("Notion", "notion.id"),
        AppEntry("Zoom", "zoom.id")]


class Env(unittest.TestCase):
    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="hb_acli_"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.vault = os.path.join(self.base, "vault")
        self.elsewhere = os.path.join(self.base, "elsewhere")
        os.makedirs(os.path.join(self.vault, "notes"))
        os.makedirs(os.path.join(self.elsewhere, "sub"))
        with open(os.path.join(self.vault, "notes", "a.md"), "w") as f:
            f.write("x")
        with open(os.path.join(self.elsewhere, "tool.exe"), "w") as f:
            f.write("MZ")
        self.launched = []
        self.broker = build_broker(self.vault, [self.vault], data_dir=os.path.join(self.base, "data"),
                                   launcher=lambda k, t: self.launched.append((k, t)), apps_source=lambda: list(APPS))


class BrowserShortcuts(unittest.TestCase):
    """What the old open_browser did with free text, kept as a pure function that only produces addresses.
    The address is then opened by the tool, which applies the scheme and host rules, so a shortcut cannot get
    round them."""

    def test_known_sites_by_name(self):
        self.assertEqual(urls_for_request("open gmail"), ["https://mail.google.com"])
        self.assertEqual(urls_for_request("github"), ["https://github.com"])

    def test_several_sites_in_one_request_give_several_addresses(self):
        self.assertEqual(sorted(urls_for_request("gmail and youtube")),
                         ["https://mail.google.com", "https://www.youtube.com"])

    def test_a_full_address_is_passed_on_unchanged_including_its_case(self):
        self.assertEqual(urls_for_request("https://example.com/a?b=1"), ["https://example.com/a?b=1"])
        self.assertEqual(urls_for_request("https://Example.com/Path/CaseMatters?Q=A"), ["https://Example.com/Path/CaseMatters?Q=A"])

    def test_a_bare_domain_gets_https(self):
        self.assertEqual(urls_for_request("example.com"), ["https://example.com"])

    def test_google_or_nothing_opens_the_search_page(self):
        for t in ("google", "", "  ", "browser"):
            self.assertEqual(urls_for_request(t), ["https://www.google.com"], repr(t))

    def test_a_phrase_becomes_a_search_with_the_polite_prefix_removed(self):
        self.assertEqual(urls_for_request("can you search for ollama windows install"),
                         ["https://www.google.com/search?q=ollama%20windows%20install"])
        self.assertEqual(urls_for_request("look up cats & dogs"), ["https://www.google.com/search?q=cats%20%26%20dogs"])

    def test_whatever_it_returns_is_only_ever_a_web_address(self):
        # The text is user input, so try the things that must not turn into a launch.
        from skills.apps.tools import validate_url
        hostile = ["file:///C:/Windows/win.ini", "javascript:alert(1)", "ms-settings:", "steam://run/1",
                   "whatsapp://send?phone=1", "C:\\Windows\\System32\\cmd.exe", "calc.exe", "\\\\server\\share",
                   "localhost:11434", "127.0.0.1", "http://localhost", "a b.c"]
        for t in hostile:
            for url in urls_for_request(t):
                self.assertTrue(url.startswith(("http://", "https://")), (t, url))
        # And the tool refuses the dangerous ones even though they are shaped like addresses.
        self.assertIsNotNone(validate_url(urls_for_request("127.0.0.1")[0]))
        self.assertIsNotNone(validate_url(urls_for_request("http://localhost")[0]))


class TheLiveBrokerHasTheAppsTools(Env):
    def test_registered_with_the_broker_the_loop_and_the_cli_share(self):
        for name in ("open_app", "open_url", "open_path"):
            self.assertIn(name, self.broker.registry.names())

    def test_the_cli_intent_path_is_a_broker_call_so_it_is_guarded_logged_and_refuses_shells(self):
        ok = self.broker.call("open_app", {"name": "calculator"})
        self.assertEqual(ok.decision, "ran")
        no = self.broker.call("open_app", {"name": "powershell"})
        self.assertEqual(no.decision, "blocked")
        self.assertEqual(self.launched, [("app", APPS[0].appid)])
        self.assertEqual([r["decision"] for r in self.broker.log.read()], ["ran", "blocked"])

    def test_a_name_that_is_not_installed_gives_no_hint_to_generate_a_skill(self):
        r = self.broker.call("open_app", {"name": "frobnicator"})
        self.assertNotIn("CAPABILITY_GAP", r.text)

    def test_the_default_broker_for_a_vault_registers_them_too(self):
        tmp = tempfile.mkdtemp(prefix="hb_acli_")
        self.addCleanup(shutil.rmtree, tmp, True)
        b = get_broker(tmp, data_dir=os.path.join(tmp, "d"))
        self.assertIn("open_url", b.registry.names())


class InAppActionHoles(Env):
    """The VS Code branch used shell=True with text from the person, and the Explorer branch passed any existing
    path to os.startfile, which runs an .exe."""

    def run_action(self, app, action, target, home=None, **kw):
        # to_windows_path shells out to wslpath, which is not under test and would trip the Popen patch below.
        with mock.patch.object(tools_extension, "open_target") as ot, mock.patch("subprocess.Popen") as popen, \
                mock.patch.object(tools_extension, "to_windows_path", side_effect=lambda p: p), \
                mock.patch.object(tools_extension, "windows_home", return_value=home or os.path.join(self.base, "nohome")), \
                mock.patch.object(tools_extension, "configured_vault_path", return_value=self.vault):
            out = tools_extension.handle_in_app_action(app, action, target, launch=self.fake_launch, **kw)
        return out, ot, popen

    def fake_launch(self, name):
        self.launched.append(("launch", name))
        return True, f"Asked Windows to open {name}."

    # ------------------------------------------------------------------ VS Code
    def test_vscode_never_starts_a_process_whatever_the_text_says(self):
        for target in ("x & calc", "a.md && whoami", "$(whoami)", "`calc`", "notes/a.md", os.path.join(self.vault, "notes", "a.md"),
                       "C:\\Windows\\System32\\cmd.exe", "..\\..\\x"):
            _, _, popen = self.run_action("vscode", "open", target)
            popen.assert_not_called()

    def test_vscode_opens_a_file_inside_the_vault_through_a_uri(self):
        out, ot, _ = self.run_action("vscode", "open", os.path.join(self.vault, "notes", "a.md"))
        ot.assert_called_once()
        uri = ot.call_args[0][0]
        self.assertTrue(uri.startswith("vscode://file/"), uri)
        self.assertIn("a.md", uri)
        self.assertNotIn("\\", uri)

    def test_vscode_resolves_a_relative_path_inside_the_vault_and_links_to_the_checked_path(self):
        import urllib.parse
        _, ot, _ = self.run_action("vscode", "open", "notes/a.md")
        ot.assert_called_once()
        real = os.path.realpath(os.path.join(self.vault, "notes", "a.md")).replace("\\", "/")
        self.assertEqual(ot.call_args[0][0], "vscode://file/" + urllib.parse.quote(real, safe="/:"))

    def test_vscode_refuses_what_is_outside_the_vault_and_what_is_not_a_path(self):
        for target in (os.path.join(self.elsewhere, "tool.exe"), "C:\\Windows\\System32\\cmd.exe", "../elsewhere/tool.exe",
                       "x & calc", "\\\\server\\share\\a", ""):
            out, ot, _ = self.run_action("vscode", "open", target)
            ot.assert_not_called()
            self.assertIn("BLOCKED", out, target)

    # ------------------------------------------------------------------ Explorer
    def test_explorer_never_opens_a_file_so_an_exe_cannot_be_run(self):
        for target in (os.path.join(self.elsewhere, "tool.exe"), os.path.join(self.vault, "notes", "a.md"),
                       "C:\\Windows\\System32\\cmd.exe"):
            out, ot, popen = self.run_action("explorer", "open", target)
            ot.assert_not_called()
            popen.assert_not_called()
            self.assertIn("BLOCKED", out, target)

    def test_explorer_opens_a_folder_inside_the_vault_by_its_real_path(self):
        out, ot, _ = self.run_action("explorer", "open", os.path.join(self.vault, "notes"))
        ot.assert_called_once_with(os.path.realpath(os.path.join(self.vault, "notes")))

    def test_explorer_refuses_a_folder_outside_the_vault(self):
        out, ot, _ = self.run_action("explorer", "open", os.path.join(self.elsewhere, "sub"))
        ot.assert_not_called()
        self.assertIn("BLOCKED", out)

    def test_explorer_still_opens_the_named_user_folders(self):
        home = os.path.join(self.base, "home")
        os.makedirs(os.path.join(home, "Downloads"))
        out, ot, _ = self.run_action("explorer", "open", "downloads", home=home)
        ot.assert_called_once_with(os.path.realpath(os.path.join(home, "Downloads")))

    def test_a_named_folder_that_does_not_exist_is_not_opened(self):
        out, ot, _ = self.run_action("explorer", "open", "downloads", home=os.path.join(self.base, "nohome"))
        ot.assert_not_called()

    # ------------------------------------------------------------------ the fallbacks
    def test_discord_and_notion_fall_back_to_the_broker_not_to_a_function_of_their_own(self):
        with mock.patch.object(tools_extension, "open_target", side_effect=OSError("no handler")):
            for app, name in (("discord", "discord"), ("notion", "notion")):
                with mock.patch.object(tools_extension, "configured_vault_path", return_value=self.vault):
                    out = tools_extension.handle_in_app_action(app, "open", "", launch=self.fake_launch)
                self.assertIn(("launch", name), self.launched)

    def test_an_unknown_app_goes_through_the_launcher_and_says_what_it_cannot_do(self):
        with mock.patch.object(tools_extension, "configured_vault_path", return_value=self.vault):
            out = tools_extension.handle_in_app_action("zoom", "join", "room 5", launch=self.fake_launch)
        self.assertIn(("launch", "zoom"), self.launched)
        self.assertIn("CAPABILITY LIMIT", out)

    def test_when_the_launcher_refuses_the_reason_is_returned_and_no_limit_is_claimed(self):
        out = tools_extension.handle_in_app_action("zoom", "join", "x", launch=lambda n: (False, "No installed app is named 'zoom'."))
        self.assertIn("No installed app", out)
        self.assertNotIn("CAPABILITY LIMIT", out)

    def test_a_telegram_name_cannot_add_parameters_to_the_link(self):
        out, ot, _ = self.run_action("telegram", "open", "bob&start=evil#frag")
        uri = ot.call_args[0][0]
        self.assertEqual(uri, "tg://resolve?domain=bob%26start%3Devil%23frag")


class TheDefaultLauncher(Env):
    """in_app_action opens apps through the broker unless a test hands it something else, so this is the path
    that runs for real."""

    def run_default(self, name):
        with mock.patch("modules.toolsession.get_broker", return_value=self.broker), \
                mock.patch.object(tools_extension, "configured_vault_path", return_value=self.vault):
            return tools_extension._launch_through_broker(name)

    def test_an_app_that_opens_is_reported_as_opened(self):
        opened, text = self.run_default("calculator")
        self.assertTrue(opened)
        self.assertEqual(self.launched, [("app", APPS[0].appid)])

    def test_a_refusal_is_reported_as_not_opened_with_the_reason(self):
        for name in ("powershell", "frobnicator", "cmd.exe"):
            opened, text = self.run_default(name)
            self.assertFalse(opened, name)
            self.assertTrue(text)
        self.assertEqual(self.launched, [])

    def test_a_denied_ask_is_not_opened(self):
        self.broker.tainted = True
        self.broker.asker = lambda q: False
        opened, _ = self.run_default("calculator")
        self.assertFalse(opened)
        self.assertEqual(self.launched, [])

    def test_the_whole_default_path_for_an_unknown_app_goes_through_in_app_action(self):
        with mock.patch("modules.toolsession.get_broker", return_value=self.broker), \
                mock.patch.object(tools_extension, "configured_vault_path", return_value=self.vault):
            out = tools_extension.handle_in_app_action("calculator", "add", "2+2")
        self.assertIn("CAPABILITY LIMIT", out)
        self.assertEqual(self.launched, [("app", APPS[0].appid)])


class TheOldFunctionsAreGone(unittest.TestCase):
    def test_none_of_them_exists_any_more(self):
        for name in ("open_app", "open_browser", "_open_url", "find_windows_app_path", "is_valid_win_uri"):
            self.assertFalse(hasattr(tools_extension, name), name)

    def test_the_cli_source_no_longer_imports_them_or_hands_a_gap_to_the_skill_builder(self):
        root = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(root, "main.py"), encoding="utf-8") as f:
            text = f.read()
        for needle in ("tools_extension import open_app", "tools_extension import open_browser", "CAPABILITY_GAP"):
            self.assertNotIn(needle, text)
        # The CLI does not open anything itself any more: these requests reach the agent (modules/cli_route.py),
        # whose only way to open is the broker's two tools.
        with tempfile.TemporaryDirectory() as d:
            names = [t["function"]["name"] for t in build_broker(d, [d], data_dir=d).registry.export_schemas()]
        self.assertIn("open_app", names)
        self.assertIn("open_url", names)
        with open(os.path.join(root, "modules", "tools_extension.py"), encoding="utf-8") as f:
            self.assertNotIn("shell=IS_WINDOWS", f.read())


if __name__ == "__main__":
    unittest.main()
