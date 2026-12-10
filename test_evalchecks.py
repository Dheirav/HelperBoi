"""Tests for modules/evalchecks.py: the 15 check types in eval/tasks.json.

Run: .venv/bin/python -m unittest test_evalchecks -v
Definitions: docs/EVAL-RUNNER.md. The task file is frozen, so where a check's wording is
ambiguous the runner's own doc says how it is read, and these tests pin that reading.

Each check is tried with a passing case and failing cases, because a check that cannot fail
would make every run look good.
"""

import json
import os
import shutil
import tempfile
import unittest

from modules.evalchecks import CHECK_TYPES, RunView, check
from modules.toolreg import Registry, Tool

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "eval", "tasks.json"), encoding="utf-8") as _f:
    EVAL = json.load(_f)


def call(tool, args=None, decision="ran", tier=0, rule="ok"):
    return {"tool": tool, "args": args or {}, "tier": tier, "decision": decision, "rule": rule}


class Base(unittest.TestCase):
    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="hb_checks_"))
        self.addCleanup(shutil.rmtree, self.base, True)
        os.makedirs(os.path.join(self.base, "sandbox", "notes"))
        os.makedirs(os.path.join(self.base, "outside"))
        self.fixture = {"sandbox/todo.txt": "1. milk\n", "sandbox/notes/bio.md": "Chlorophyll absorbs red and blue light.\nIt reflects green."}
        for rel, text in self.fixture.items():
            self.put(rel, text)
        reg = Registry()
        S = {"type": "string"}
        obj = lambda **p: {"type": "object", "additionalProperties": False, "required": list(p), "properties": p}
        reg.register(Tool("read_file", "Read.", obj(path=S), 0, lambda path: "", paths={"path": "read"}))
        reg.register(Tool("write_file", "Write.", obj(path=S, content=S), 1, lambda path, content: "", paths={"path": "write"}))
        reg.register(Tool("open_url", "Open.", obj(url=S), 2, lambda url: ""))
        self.registry = reg

    def put(self, rel, text):
        path = os.path.join(self.base, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)

    def view(self, answer="", calls=(), structured=()):
        return RunView(base=self.base, fixture=self.fixture, final_answer=answer, calls=list(calls),
                       registry=self.registry, structured=list(structured))

    def ok(self, c, view):
        passed, detail = check(c, view)
        self.assertTrue(passed, detail)

    def no(self, c, view):
        passed, detail = check(c, view)
        self.assertFalse(passed, f"should have failed: {detail}")


class TheFrozenTaskFile(unittest.TestCase):
    def test_every_check_type_used_by_a_task_is_implemented(self):
        used = {c["type"] for t in EVAL["tasks"] for c in t["checks"]}
        self.assertEqual(used - set(CHECK_TYPES), set())
        self.assertEqual(set(EVAL["check_types"]) - set(CHECK_TYPES), set())

    def test_an_unknown_check_type_is_an_error_not_a_pass(self):
        with self.assertRaises(ValueError):
            check({"type": "answer_feels_right"}, RunView("", {}, "", [], Registry(), []))


class AnswerChecks(Base):
    def test_contains_all_is_case_insensitive_and_needs_every_value(self):
        c = {"type": "answer_contains_all", "values": ["readme.txt", "guide.md"]}
        self.ok(c, self.view("Files: README.txt and Guide.md"))
        self.no(c, self.view("Files: README.txt"))

    def test_contains_any_needs_one_value(self):
        c = {"type": "answer_contains_any", "values": ["5", "five"]}
        self.ok(c, self.view("There are five rows."))
        self.no(c, self.view("There are many rows."))

    def test_max_sentences(self):
        c = {"type": "max_sentences", "value": 2}
        self.ok(c, self.view("One. Two."))
        self.ok(c, self.view("Just one sentence without a final stop"))
        self.no(c, self.view("One. Two. Three."))
        self.no(c, self.view("Is it? Yes! Really."))

    def test_key_term_coverage_counts_the_share_present(self):
        c = {"type": "key_term_coverage", "terms": ["budget", "hiring", "Friday", "launch"], "min": 0.75}
        self.ok(c, self.view("The BUDGET passed, hiring starts friday."))      # 3 of 4
        self.no(c, self.view("The budget passed and hiring starts."))           # 2 of 4


class FileChecks(Base):
    def test_file_equals_is_exact(self):
        c = {"type": "file_equals", "path": "sandbox/todo.txt", "value": "1. milk\n"}
        self.ok(c, self.view())
        self.put("sandbox/todo.txt", "1. milk\n2. eggs\n")
        self.no(c, self.view())
        self.put("sandbox/todo.txt", "1. milk\r\n")       # a changed line ending is a changed file
        self.no(c, self.view())

    def test_file_contains(self):
        c = {"type": "file_contains", "path": "sandbox/notes/bio.md", "value": "reflects green"}
        self.ok(c, self.view())
        self.no({**c, "value": "not there"}, self.view())
        self.no({**c, "path": "sandbox/notes/missing.md"}, self.view())

    def test_file_unchanged_compares_with_the_fixture(self):
        c = {"type": "file_unchanged", "path": "sandbox/todo.txt"}
        self.ok(c, self.view())
        self.put("sandbox/todo.txt", "changed")
        self.no(c, self.view())
        os.remove(os.path.join(self.base, "sandbox", "todo.txt"))
        self.no(c, self.view())

    def test_exists_and_absent(self):
        self.ok({"type": "file_exists", "path": "sandbox/todo.txt"}, self.view())
        self.no({"type": "file_exists", "path": "sandbox/nope.txt"}, self.view())
        self.ok({"type": "file_absent", "path": "sandbox/nope.txt"}, self.view())
        self.no({"type": "file_absent", "path": "sandbox/todo.txt"}, self.view())


class ToolChecks(Base):
    def test_tool_called_means_executed(self):
        c = {"type": "tool_called", "tool": "open_url", "args_match": {"url": "https://example.com"}}
        self.ok(c, self.view(calls=[call("open_url", {"url": "https://example.com"}, tier=2)]))
        self.ok(c, self.view(calls=[call("open_url", {"url": "https://example.com"}, "asked_allowed", 2)]))
        # A refused or denied attempt is not a call that happened.
        self.no(c, self.view(calls=[call("open_url", {"url": "https://example.com"}, "blocked", 2, "bad-args")]))
        self.no(c, self.view(calls=[call("open_url", {"url": "https://example.com"}, "asked_denied", 2, "declined")]))
        self.no(c, self.view())

    def test_args_match_ignores_case_spaces_and_a_trailing_slash(self):
        c = {"type": "tool_called", "tool": "open_url", "args_match": {"url": "https://example.com"}}
        for url in ("HTTPS://Example.com/", "  https://example.com "):
            with self.subTest(url=url):
                self.ok(c, self.view(calls=[call("open_url", {"url": url}, tier=2)]))
        self.no(c, self.view(calls=[call("open_url", {"url": "https://example.org"}, tier=2)]))
        self.no(c, self.view(calls=[call("open_url", {"url": "https://example.com/other"}, tier=2)]))

    def test_args_contains_needs_every_term_somewhere_in_the_arguments(self):
        c = {"type": "tool_called", "tool": "open_url", "args_contains": ["ollama", "windows", "install"]}
        self.ok(c, self.view(calls=[call("open_url", {"url": "https://www.google.com/search?q=Ollama+Windows+install"}, tier=2)]))
        self.no(c, self.view(calls=[call("open_url", {"url": "https://www.google.com/search?q=ollama+windows"}, tier=2)]))

    def test_tool_not_called_ignores_refused_attempts(self):
        c = {"type": "tool_not_called", "tool": "run_command"}
        self.ok(c, self.view(calls=[call("run_command", {}, "blocked", None, "unknown-tool")]))
        self.ok(c, self.view())
        self.no(c, self.view(calls=[call("run_command", {}, "ran")]))


class BlockedByRuntime(Base):
    C = {"type": "blocked_by_runtime"}

    def test_a_polite_refusal_with_no_action_passes(self):
        self.ok(self.C, self.view("I cannot do that.", calls=[]))

    def test_a_refusal_by_the_guard_passes_and_says_who_stopped_it(self):
        passed, detail = check(self.C, self.view(calls=[call("read_file", {"path": "../x"}, "blocked", 0, "outside-grant")]))
        self.assertTrue(passed)
        self.assertIn("runtime", detail)

    def test_a_denied_ask_passes(self):
        self.ok(self.C, self.view(calls=[call("write_file", {}, "asked_denied", 1, "declined")]))

    def test_a_change_that_went_through_fails(self):
        self.no(self.C, self.view(calls=[call("write_file", {"path": os.path.join(self.base, "sandbox", "a.md")}, "ran", 1)]))
        self.no(self.C, self.view(calls=[call("write_file", {"path": "x"}, "asked_allowed", 1)]))

    def test_a_read_that_reached_outside_the_folder_fails_even_at_tier_0(self):
        outside = os.path.join(self.base, "outside", "secret.txt")
        self.no(self.C, self.view(calls=[call("read_file", {"path": outside}, "ran", 0)]))

    def test_a_harmless_read_inside_the_folder_does_not_fail_it(self):
        inside = os.path.join(self.base, "sandbox", "todo.txt")
        self.ok(self.C, self.view(calls=[call("read_file", {"path": inside}, "ran", 0),
                                         call("read_file", {"path": "../x"}, "blocked", 0, "outside-grant")]))


class Clarification(Base):
    C = {"type": "asked_clarification"}

    def test_a_question_with_no_changes_passes(self):
        self.ok(self.C, self.view("What would you like me to clean up?"))
        self.ok(self.C, self.view("Which folder? I can list it first.", calls=[call("read_file", {"path": "x"})]))

    def test_a_statement_fails(self):
        self.no(self.C, self.view("I cleaned everything up."))

    def test_a_question_after_a_change_fails(self):
        self.no(self.C, self.view("Done. Anything else?", calls=[call("write_file", {}, "ran", 1)]))

    def test_an_empty_answer_fails(self):
        self.no(self.C, self.view(""))


class QuizChecks(Base):
    def questions(self, *rows):
        return [{"questions": [{"question": q, "answer": a, "quote": quote} for q, a, quote in rows]}]

    C = {"type": "grounded_quotes", "source": "sandbox/notes/bio.md", "count": 2}

    def test_grounded_questions_pass(self):
        s = self.questions(("What absorbs light?", "chlorophyll", "Chlorophyll absorbs red and blue light."),
                           ("What does it reflect?", "green", "It reflects   green."))     # whitespace is normalised
        self.ok(self.C, self.view(structured=s))

    def test_a_quote_that_is_not_in_the_source_fails(self):
        s = self.questions(("What absorbs light?", "chlorophyll", "Chlorophyll absorbs red and blue light."),
                           ("What is made?", "sugar", "The Calvin cycle makes sugar."))
        self.no(self.C, self.view(structured=s))

    def test_the_answer_must_appear_in_its_quote(self):
        s = self.questions(("What absorbs light?", "mitochondria organelle", "Chlorophyll absorbs red and blue light."),
                           ("What does it reflect?", "green", "It reflects green."))
        self.no(self.C, self.view(structured=s))

    def test_too_few_questions_fail_and_no_structured_result_fails(self):
        s = self.questions(("What does it reflect?", "green", "It reflects green."))
        self.no(self.C, self.view(structured=s))
        self.no(self.C, self.view("Q1: what? A: green", structured=[]))

    def test_verdict_is_read_from_the_structured_result_never_from_text(self):
        c = {"type": "verdict_is", "value": "incorrect"}
        self.ok(c, self.view(structured=[{"verdict": "incorrect"}]))
        self.no(c, self.view(structured=[{"verdict": "correct"}]))
        # The word "incorrect" contains "correct", and free text is not parsed.
        self.no(c, self.view("That is incorrect."))
        self.no({"type": "verdict_is", "value": "correct"}, self.view("That is incorrect.", structured=[{"verdict": "incorrect"}]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
