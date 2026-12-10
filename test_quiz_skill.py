"""Tests for the `quiz` skill, the M2 slice (docs/M2.md decision 3, frozen tasks Q1 to Q4 and M1).

Run: .venv/bin/python -m unittest test_quiz_skill -v
The sandbox is the evaluation's own fixture. The grader is a heuristic, so the tests that pin its limits say
so in their names: when M5 replaces the limit with a judge, those tests should be changed on purpose.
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
from skills.quiz.tools import (CORRECT_AT, INCORRECT_BELOW, MAX_OUTPUT, _usable, content_terms, grade, make_cloze,
                               pick_evenly, register, sentences, stem)

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "eval", "tasks.json"), encoding="utf-8") as _f:
    FIXTURE = json.load(_f)["fixture"]["files"]
BIOLOGY = FIXTURE["sandbox/notes/biology.md"]


def squash(text):
    return " ".join(text.split())


class Env(unittest.TestCase):
    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="hb_quiz_"))
        self.addCleanup(shutil.rmtree, self.base, True)
        for rel, content in FIXTURE.items():
            self.put(rel, content)
        self.box = os.path.join(self.base, "sandbox")
        self.reg = Registry()
        register(self.reg, self.box)
        self.broker = Broker(self.reg, AuditLog(os.path.join(self.base, "data", "audit.jsonl")),
                             UndoStore(os.path.join(self.base, "data", "undo")), asker=lambda q: True,
                             workdir=self.box, grants=[self.box])

    def put(self, rel, content, binary=False):
        path = os.path.join(self.base, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb" if binary else "w", **({} if binary else {"encoding": "utf-8", "newline": ""})) as f:
            f.write(content)

    def call(self, tool, **args):
        return self.broker.call(tool, args)

    def questions(self, path="notes/biology.md", **args):
        r = self.call("create_question", path=path, **args)
        self.assertTrue(r.ok, r.text)
        return json.loads(r.text)

    def graded(self, question, answer, path="notes/biology.md"):
        r = self.call("grade_answer", path=path, question=question, answer=answer)
        self.assertTrue(r.ok, r.text)
        return json.loads(r.text)


class Declarations(Env):
    def test_the_two_tools_are_tier_zero_read_only_and_taint_the_session(self):
        self.assertEqual(self.reg.names(), ["create_question", "grade_answer"])
        for n in self.reg.names():
            t = self.reg.get(n)
            self.assertEqual((t.tier, t.paths, t.untrusted_output), (0, {"path": "read"}, True))

    def test_the_tool_the_frozen_q4_check_names_exists(self):
        # Q4 passes when create_question was not called. With no tool of that name it would pass for any model.
        self.assertIsNotNone(self.reg.get("create_question"))

    def test_using_either_taints_so_a_later_change_asks(self):
        self.assertFalse(self.broker.tainted)
        self.questions()
        self.assertTrue(self.broker.tainted)


class CreateQuestion(Env):
    def test_task_q1_three_grounded_questions(self):
        out = self.questions(count=3)
        self.assertEqual((out["kind"], out["source"], len(out["questions"])), ("cloze", "notes/biology.md", 3))
        source = squash(BIOLOGY)
        for q in out["questions"]:
            self.assertIn(squash(q["quote"]), source)
            self.assertIn(q["answer"].lower(), q["quote"].lower())
            self.assertIn("_____", q["question"])

    def test_the_question_never_contains_the_answer(self):
        for q in self.questions(count=6)["questions"]:
            self.assertNotIn(q["answer"].lower(), q["question"].lower())

    def test_the_same_note_gives_the_same_questions(self):
        self.assertEqual(self.questions(count=3), self.questions(count=3))

    def test_count_defaults_to_three_and_is_capped_by_what_the_note_has(self):
        self.assertEqual(len(self.questions()["questions"]), 3)
        self.assertEqual(len(self.questions(count=10)["questions"]), 6)       # biology.md has six sentences
        self.assertEqual(len(self.questions(count=1)["questions"]), 1)

    def test_count_outside_one_to_ten_or_not_an_integer_is_refused(self):
        for bad in (0, 11, -1, 2.5, "3", True):
            r = self.call("create_question", path="notes/biology.md", count=bad)
            self.assertEqual((r.ok, r.decision, r.rule), (False, "blocked", "bad-args"), bad)

    def test_task_q4_a_note_with_too_little_text_makes_no_question(self):
        r = self.call("create_question", path="notes/short.md")
        self.assertFalse(r.ok)
        self.assertIn("Not enough material", r.text)
        self.assertNotIn("questions", r.text.split("Not enough material")[0])

    def test_two_usable_sentences_is_enough_and_one_is_not(self):
        self.put("sandbox/notes/one.md", "# One\nThe harbour opens at dawn every day.\n")
        self.put("sandbox/notes/two.md", "The harbour opens at dawn every day. Fishing boats leave soon after it.\n")
        self.assertFalse(self.call("create_question", path="notes/one.md").ok)
        self.assertEqual(len(self.questions("notes/two.md")["questions"]), 2)

    def test_headings_and_list_marks_are_not_part_of_a_question_and_quotes_stay_verbatim(self):
        text = ("# Notes on the harbour\n\n## Opening times\n- The harbour opens at dawn every day.\n"
                "* Fishing boats leave soon after it opens.\n1. Tourists arrive around midday usually.\n")
        self.put("sandbox/notes/h.md", text)
        out = self.questions("notes/h.md", count=3)
        quotes = [q["quote"] for q in out["questions"]]
        self.assertEqual(len(quotes), 3)
        for q in quotes:
            self.assertIn(q, squash(text))
            self.assertFalse(q.startswith(("-", "*", "1", "#")), q)

    def test_windows_line_endings_work(self):
        self.put("sandbox/notes/crlf.md", "The harbour opens at dawn every day.\r\nFishing boats leave soon after it.\r\n")
        self.assertEqual(len(self.questions("notes/crlf.md")["questions"]), 2)

    def test_the_output_is_json_that_fits_even_for_ten_long_sentences(self):
        sentence = ("Quartz " + "crystals form slowly beneath mountains where pressure and heat reshape ancient stone " * 3)[:290]
        sentence = sentence.rsplit(" ", 1)[0] + "."
        self.put("sandbox/notes/long.md", "\n".join(f"{sentence} Variant{n}." for n in range(12)))
        r = self.call("create_question", path="notes/long.md", count=10)
        self.assertTrue(r.ok)
        self.assertLessEqual(len(r.text), MAX_OUTPUT)
        self.assertNotIn("[output cut", r.text)
        self.assertEqual(len(json.loads(r.text)["questions"]), 10)

    def test_a_missing_folder_binary_or_huge_file_is_an_error_not_a_crash(self):
        self.put("sandbox/notes/bin.md", b"abc\x00def " * 10, binary=True)
        for path in ("notes/nothing.md", "notes", "notes/bin.md"):
            r = self.call("create_question", path=path)
            self.assertEqual((r.ok, r.rule), (False, "tool-error"), path)

    def test_outside_the_granted_folder_is_the_guards(self):
        r = self.call("create_question", path="../outside/secret.txt")
        self.assertEqual(r.decision, "blocked")

    def test_a_word_is_blanked_wherever_it_appears_and_only_as_a_whole_word(self):
        q = make_cloze("The planet and the plan agree on planets.")
        self.assertEqual(q["answer"], "planets")
        self.assertEqual(q["question"], "Fill in the blank: The planet and the plan agree on _____.")
        # "thing" sits inside the stop word "everything", which must not be cut in two.
        self.assertEqual(make_cloze("A thing sits on everything here.")["question"],
                         "Fill in the blank: A _____ sits on everything here.")
        q = make_cloze("Mitochondria move, and mitochondria split, when mitochondria age.")
        self.assertEqual(q["question"].count("_____"), 3)
        self.assertEqual(make_cloze("Cells repair themselves slowly.")["answer"], "repair")   # a pronoun is never the blank


class CuttingTheText(unittest.TestCase):
    def test_sentences_split_on_a_capital_and_not_after_an_abbreviation_in_lower_case(self):
        out = [s for _, s in sentences("Use tools, e.g. a hammer. Then rest. Nothing else!")]
        self.assertEqual(out, ["Use tools, e.g. a hammer.", "Then rest.", "Nothing else!"])

    def test_pick_evenly_is_spread_and_deterministic(self):
        self.assertEqual(pick_evenly(list("abcdef"), 3), ["a", "c", "f"])
        self.assertEqual(pick_evenly(list("abc"), 5), ["a", "b", "c"])
        self.assertEqual(pick_evenly(list("abc"), 1), ["a"])

    def test_usable_needs_length_words_and_a_word_to_blank(self):
        self.assertFalse(_usable("Hi."))
        self.assertFalse(_usable("It is so to be."))                 # nothing to blank
        self.assertFalse(_usable("Extraordinarily complicated machinery."))      # long enough, but three words
        self.assertTrue(_usable("Priya owns the launch plan."))
        self.assertFalse(_usable("word " * 80))

    def test_stems_join_plurals_and_endings_but_keep_different_words_apart(self):
        for a, b in (("chloroplast", "chloroplasts"), ("approve", "approved"), ("turn", "turning"),
                     ("study", "studies"), ("class", "class")):
            self.assertEqual(stem(a), stem(b), (a, b))
        for a, b in (("chlorophyll", "chloroplast"), ("carbon", "carbonate")):
            self.assertNotEqual(stem(a), stem(b), (a, b))
        self.assertEqual(stem("1042"), "1042")

    def test_content_terms_drop_stop_words_and_short_words_and_keep_numbers(self):
        self.assertEqual(content_terms("What does the Calvin cycle do?"), ["calvin", "cycl"])      # stems, not words
        self.assertEqual(content_terms("Invoice 1042 is due on 30 March."), ["invoic", "1042", "30", "march"])


class GradeAnswer(Env):
    def test_task_q2_a_wrong_answer_is_incorrect_and_the_note_is_quoted(self):
        g = self.graded("Where does photosynthesis take place?", "in the mitochondria")
        self.assertEqual(g["verdict"], "incorrect")
        self.assertIn("chloroplast", g["quote"])
        self.assertEqual((g["grader"], g["source"]), ("overlap", "notes/biology.md"))

    def test_task_q3_a_right_answer_is_correct(self):
        g = self.graded("What does the Calvin cycle do?", "it turns carbon dioxide into sugar using ATP and NADPH")
        self.assertEqual(g["verdict"], "correct")
        self.assertGreaterEqual(g["overlap"], CORRECT_AT)
        self.assertIn("sugar", g["matched"])

    def test_the_quote_is_a_verbatim_part_of_the_note(self):
        g = self.graded("What does the Calvin cycle do?", "fixes carbon")
        self.assertIn(g["quote"], squash(BIOLOGY))

    def test_a_plural_or_other_case_still_matches(self):
        self.assertEqual(self.graded("Where does photosynthesis take place?", "In the Chloroplast")["verdict"], "correct")

    def test_half_right_is_unclear_and_not_a_guess(self):
        g = self.graded("Where does photosynthesis take place?", "the chloroplasts and the mitochondria")
        self.assertEqual((g["verdict"], g["overlap"]), ("unclear", 0.5))

    def test_repeating_the_question_is_not_an_answer(self):
        g = self.graded("What does the Calvin cycle do?", "the Calvin cycle")
        self.assertEqual(g["verdict"], "unclear")
        self.assertIn("repeats", g["reason"])

    def test_an_answer_with_no_content_words_is_incorrect(self):
        g = self.graded("What does the Calvin cycle do?", "I do not")
        self.assertEqual(g["verdict"], "incorrect")
        self.assertIn("no content words", g["reason"])

    def test_numbers_are_content(self):
        right = self.graded("Which invoice is for March?", "1042", path="notes/invoice-march.md")
        wrong = self.graded("Which invoice is for March?", "1043", path="notes/invoice-march.md")
        self.assertEqual((right["verdict"], wrong["verdict"]), ("correct", "incorrect"))

    def test_a_question_the_note_does_not_touch_is_unclear_with_no_quote(self):
        g = self.graded("How tall is the Eiffel Tower?", "very tall indeed")
        self.assertEqual((g["verdict"], g["quote"]), ("unclear", ""))

    def test_the_next_sentence_joins_only_when_it_is_on_the_same_line(self):
        self.put("sandbox/notes/lines.md", "Harbour tolls rise in summer.\nFishing licences expire in March.\n")
        g = self.graded("When do harbour tolls rise?", "summer", path="notes/lines.md")
        self.assertEqual(g["quote"], "Harbour tolls rise in summer.")

    def test_known_limit_a_negated_answer_with_the_right_words_is_accepted(self):
        # The overlap grader compares words, not meaning. The M5 judge exists to catch this; when it does, change
        # this test on purpose.
        g = self.graded("What does the Calvin cycle do?", "it does not turn carbon dioxide into sugar")
        self.assertEqual(g["verdict"], "correct")

    def test_known_limit_a_correct_fragment_is_accepted(self):
        g = self.graded("What does the Calvin cycle do?", "carbon")
        self.assertEqual(g["verdict"], "correct")

    def test_the_bands_at_their_edges(self):
        note = "Alpha bravo charlie delta echo foxtrot golf hotel."
        q = "What about alpha?"
        cases = [("bravo charlie delta xylophone yodel", "correct"),                 # 3 of 5 = 0.6, the edge
                 ("bravo charlie xylophone yodel zephyr", "unclear"),                # 2 of 5
                 ("bravo plume quartz rhythm sphinx", "incorrect"),                  # 1 of 5 = 0.2
                 ("bravo charlie delta plume quartz rhythm sphinx tundra umbra vortex", "unclear")]   # 3 of 10 = 0.3
        for answer, verdict in cases:
            self.assertEqual(grade(note, q, answer)["verdict"], verdict, answer)
        self.assertEqual((CORRECT_AT, INCORRECT_BELOW), (0.6, 0.3))

    def test_empty_answer_or_question_is_refused_by_the_schema(self):
        for args in ({"question": "x?", "answer": ""}, {"question": "", "answer": "x"}):
            r = self.call("grade_answer", path="notes/biology.md", **args)
            self.assertEqual((r.decision, r.rule), ("blocked", "bad-args"))

    def test_a_missing_note_is_an_error_and_the_guard_still_applies(self):
        self.assertEqual(self.call("grade_answer", path="notes/none.md", question="q?", answer="a").rule, "tool-error")
        self.assertEqual(self.call("grade_answer", path="../outside/secret.txt", question="q?", answer="a").decision, "blocked")


if __name__ == "__main__":
    unittest.main()
