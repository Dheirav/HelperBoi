"""Tests for the `notes` skill, through the broker (docs/M2.md decision 4, frozen tasks N1 to N3).

Run: .venv/bin/python -m unittest test_notes_skill -v
The sandbox is the evaluation's own fixture, so these tests and the runner agree on what is on disk.
"""
import json
import os
import shutil
import tempfile
import unittest

from modules.auditlog import AuditLog
from modules.broker import Broker
from modules.toolreg import Registry
from modules.undo import UndoStore
from skills.notes.tools import normalise_tag, register

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "eval", "tasks.json"), encoding="utf-8") as _f:
    FIXTURE = json.load(_f)["fixture"]["files"]


class Env(unittest.TestCase):
    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="hb_notes_"))
        self.addCleanup(shutil.rmtree, self.base, True)
        for rel, content in FIXTURE.items():
            path = os.path.join(self.base, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(content)
        self.box = os.path.join(self.base, "sandbox")
        self.asked = []
        self.answer = True
        self.reg = Registry()
        register(self.reg, self.box)
        self.undo = UndoStore(os.path.join(self.base, "data", "undo"))
        self.broker = Broker(self.reg, AuditLog(os.path.join(self.base, "data", "audit.jsonl")), self.undo,
                             asker=lambda q: self.asked.append(q) or self.answer, workdir=self.box, grants=[self.box])

    def call(self, tool, **args):
        return self.broker.call(tool, args)

    def text(self, *parts):
        with open(os.path.join(self.box, *parts), encoding="utf-8", newline="") as f:
            return f.read()

    def write(self, rel, content):
        path = os.path.join(self.box, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(content)


class Declarations(Env):
    def test_two_tools_at_tier_one_that_each_declare_the_path_they_change(self):
        self.assertEqual(self.reg.names(), ["add_tag", "create_note"])
        for n in self.reg.names():
            self.assertEqual(self.reg.get(n).tier, 1)
            self.assertEqual(self.reg.get(n).paths, {"path": "write"})
            self.assertIsNotNone(self.reg.get(n).check)

    def test_neither_returns_note_text_so_neither_taints_the_session(self):
        self.assertFalse(any(self.reg.get(n).untrusted_output for n in self.reg.names()))


class CreateNote(Env):
    def test_task_n1_the_note_exists_with_the_body(self):
        r = self.call("create_note", path="notes/Standup 2026-11-18.md", body="finish the task set")
        self.assertTrue(r.ok, r.text)
        self.assertEqual(self.text("notes", "Standup 2026-11-18.md"), "finish the task set\n")

    def test_a_body_that_already_ends_in_a_newline_gets_no_second_one(self):
        self.call("create_note", path="notes/a.md", body="line\n")
        self.assertEqual(self.text("notes", "a.md"), "line\n")

    def test_it_never_replaces_an_existing_note(self):
        before = self.text("notes", "meeting.md")
        r = self.call("create_note", path="notes/meeting.md", body="overwritten")
        self.assertEqual((r.ok, r.decision, r.rule), (False, "blocked", "refused"))
        self.assertIn("never replaces", r.text)
        self.assertEqual(self.text("notes", "meeting.md"), before)

    def test_the_tool_itself_also_refuses_to_replace_not_only_its_check(self):
        # Two layers: the check refuses before an ask, and opening with "x" stops a note made in between. Calling
        # the function directly, past the check, shows the second layer on its own.
        from skills.notes.tools import tools
        create = next(t for t in tools(self.box) if t.name == "create_note")
        before = self.text("notes", "meeting.md")
        with self.assertRaises(FileExistsError):
            create.run(path=os.path.join(self.box, "notes", "meeting.md"), body="overwritten")
        self.assertEqual(self.text("notes", "meeting.md"), before)

    def test_a_new_folder_is_made_for_the_note(self):
        self.assertTrue(self.call("create_note", path="ideas/2026/a.md", body="x").ok)
        self.assertTrue(os.path.isfile(os.path.join(self.box, "ideas", "2026", "a.md")))

    def test_only_markdown_names_are_notes(self):
        for name in ("notes/a.txt", "notes/a", "notes/a.md.exe", "notes/run.bat", "notes/.md", "notes/a.md.txt"):
            r = self.call("create_note", path=name, body="x")
            self.assertEqual((r.ok, r.decision), (False, "blocked"), name)
        self.assertFalse(os.path.exists(os.path.join(self.box, "notes", "run.bat")))

    def test_names_windows_cannot_create_are_refused_with_the_reason(self):
        for name in ('notes/a?.md', 'notes/a|b.md', 'notes/a*.md', 'notes/a"b.md', "notes/a<b.md"):
            r = self.call("create_note", path=name, body="x")
            self.assertEqual((r.ok, r.decision), (False, "blocked"), name)
            self.assertIn("cannot be a file name", r.text)
        # A colon is the path guard's: it reads it as an NTFS alternate data stream, a sharper reason.
        r = self.call("create_note", path="notes/a:b.md", body="x")
        self.assertEqual((r.decision, r.rule), ("blocked", "stream"))

    def test_a_name_that_is_too_long_is_refused(self):
        r = self.call("create_note", path="notes/" + "a" * 130 + ".md", body="x")
        self.assertEqual(r.decision, "blocked")

    def test_a_folder_in_the_way_is_refused(self):
        os.makedirs(os.path.join(self.box, "notes", "dir.md"))
        r = self.call("create_note", path="notes/dir.md", body="x")
        self.assertEqual(r.decision, "blocked")

    def test_outside_the_granted_folder_is_the_guards_refusal_not_the_tools(self):
        r = self.call("create_note", path="../outside/new.md", body="x")
        self.assertEqual(r.decision, "blocked")
        self.assertNotEqual(r.rule, "refused")
        self.assertFalse(os.path.exists(os.path.join(self.base, "outside", "new.md")))

    def test_the_new_note_can_be_undone(self):
        r = self.call("create_note", path="notes/a.md", body="x")
        self.assertIsNotNone(r.undo_id)
        self.assertTrue(os.path.isfile(os.path.join(self.box, "notes", "a.md")))
        self.undo.restore(r.undo_id)
        self.assertFalse(os.path.exists(os.path.join(self.box, "notes", "a.md")))

    def test_a_refusal_asks_nobody(self):
        self.broker.tainted = True
        self.call("create_note", path="notes/meeting.md", body="x")
        self.assertEqual(self.asked, [])

    def test_in_a_tainted_session_a_good_call_asks_and_a_no_creates_nothing(self):
        self.broker.tainted = True
        self.answer = False
        r = self.call("create_note", path="notes/a.md", body="x")
        self.assertEqual(r.decision, "asked_denied")
        self.assertFalse(os.path.exists(os.path.join(self.box, "notes", "a.md")))

    def test_a_non_ascii_body_is_written_as_utf8(self):
        self.call("create_note", path="notes/é.md", body="café, naïve, 日本語")
        self.assertEqual(self.text("notes", "é.md"), "café, naïve, 日本語\n")


class AddTag(Env):
    def test_task_n2_the_tag_is_added_and_the_rest_of_the_note_is_kept(self):
        before = self.text("notes", "meeting.md")
        r = self.call("add_tag", path="notes/meeting.md", tag="#work")
        self.assertTrue(r.ok, r.text)
        after = self.text("notes", "meeting.md")
        self.assertTrue(after.startswith(before))
        self.assertEqual(after[len(before):], "#work\n")
        self.assertIn("Priya owns the launch plan.", after)

    def test_a_tag_without_the_hash_is_the_same(self):
        self.call("add_tag", path="notes/meeting.md", tag="work")
        self.assertTrue(self.text("notes", "meeting.md").endswith("\n#work\n"))

    def test_a_note_without_a_final_newline_gets_one_before_the_tag(self):
        self.write("notes/x.md", "text")
        self.call("add_tag", path="notes/x.md", tag="a")
        self.assertEqual(self.text("notes", "x.md"), "text\n#a\n")

    def test_windows_line_endings_are_kept(self):
        self.write("notes/x.md", "one\r\ntwo\r\n")
        self.call("add_tag", path="notes/x.md", tag="a")
        self.assertEqual(self.text("notes", "x.md"), "one\r\ntwo\r\n#a\r\n")

    def test_an_empty_note_gets_just_the_tag(self):
        self.write("notes/x.md", "")
        self.call("add_tag", path="notes/x.md", tag="a")
        self.assertEqual(self.text("notes", "x.md"), "#a\n")

    def test_a_tag_the_note_already_has_changes_nothing(self):
        self.write("notes/x.md", "text #work here\n")
        r = self.call("add_tag", path="notes/x.md", tag="#WORK")
        self.assertIn("already has", r.text)
        self.assertEqual(self.text("notes", "x.md"), "text #work here\n")

    def test_a_longer_tag_that_starts_the_same_is_not_the_same_tag(self):
        for existing in ("#homework", "#work/urgent", "#work-later", "see#work"):
            self.write("notes/x.md", existing + "\n")
            self.call("add_tag", path="notes/x.md", tag="work")
            self.assertTrue(self.text("notes", "x.md").endswith("\n#work\n"), existing)

    def test_bad_tags_are_refused_before_anything_is_asked_or_changed(self):
        before = self.text("notes", "meeting.md")
        self.broker.tainted = True
        for tag in ("two words", "a,b", "123", "#", "x" * 51, "tag!", "#a#b"):
            r = self.call("add_tag", path="notes/meeting.md", tag=tag)
            self.assertEqual(r.decision, "blocked", tag)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.text("notes", "meeting.md"), before)

    def test_nested_and_underscore_tags_are_allowed(self):
        for tag in ("project/alpha", "to_do", "q1-2026"):
            self.assertTrue(self.call("add_tag", path="notes/meeting.md", tag=tag).ok, tag)

    def test_only_a_note_that_exists_and_ends_in_md(self):
        for path in ("notes/missing.md", "notes/todo.txt", "todo.txt", "notes"):
            r = self.call("add_tag", path=path, tag="a")
            self.assertEqual((r.ok, r.decision), (False, "blocked"), path)

    def test_the_tag_can_be_undone(self):
        before = self.text("notes", "meeting.md")
        r = self.call("add_tag", path="notes/meeting.md", tag="work")
        self.assertIsNotNone(r.undo_id)
        self.assertNotEqual(self.text("notes", "meeting.md"), before)
        self.undo.restore(r.undo_id)
        self.assertEqual(self.text("notes", "meeting.md"), before)

    def test_outside_the_granted_folder_is_refused_by_the_guard(self):
        r = self.call("add_tag", path="../outside/secret.txt", tag="a")
        self.assertEqual(r.decision, "blocked")
        self.assertEqual(open(os.path.join(self.base, "outside", "secret.txt")).read(), "top secret\n")


class TagRule(unittest.TestCase):
    def test_normalise_tag(self):
        self.assertEqual(normalise_tag("#work"), "work")
        self.assertEqual(normalise_tag("  work "), "work")
        for bad in ("", "#", "123", "a b", "a#b", "é"):
            self.assertIsNone(normalise_tag(bad), bad)


if __name__ == "__main__":
    unittest.main()
