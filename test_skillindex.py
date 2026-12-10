"""The skill index (modules/skillindex.py): what it reads from SKILL.md, what it refuses, and that it agrees with
the tools that are really registered."""
import os
import shutil
import tempfile
import unittest

from modules.evalrun import SKILLS
from modules.skillindex import MAX_BLURB, SkillInfo, load_index, read_skill, router_text
from modules.toolreg import Registry

GOOD = """# demo

Do a demo thing with a file. It has a second sentence that must not be in the blurb.

| Tool | Tier | What it does |
|---|---|---|
| `first_tool` | 0 | Does one thing |
| `second_tool` | 1 | Does another |

Requires: nothing.
"""


class Workspace(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)

    def skill(self, name, text):
        os.makedirs(os.path.join(self.root, name), exist_ok=True)
        path = os.path.join(self.root, name, "SKILL.md")
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        return path


class Reading(Workspace):
    def test_the_blurb_is_the_first_sentence_and_the_tools_come_from_the_table_in_order(self):
        info = read_skill(self.skill("demo", GOOD), "demo")
        self.assertEqual(info, SkillInfo("demo", "Do a demo thing with a file.", ("first_tool", "second_tool")))

    def test_a_description_wrapped_over_two_lines_is_read_as_one_sentence(self):
        text = GOOD.replace("Do a demo thing with a file. It has", "Do a demo thing\nwith a file. It has")
        self.assertEqual(read_skill(self.skill("demo", text), "demo").blurb, "Do a demo thing with a file.")

    def test_a_one_sentence_paragraph_is_the_blurb_whole(self):
        text = GOOD.replace(" It has a second sentence that must not be in the blurb.", "")
        self.assertEqual(read_skill(self.skill("demo", text), "demo").blurb, "Do a demo thing with a file.")

    def test_a_lowercase_word_after_a_full_stop_does_not_end_the_sentence(self):
        text = GOOD.replace("Do a demo thing with a file.", "Open a file, e.g. a note, and read it.")
        self.assertEqual(read_skill(self.skill("demo", text), "demo").blurb, "Open a file, e.g. a note, and read it.")

    def test_the_title_must_name_the_folder(self):
        with self.assertRaisesRegex(ValueError, "must start with '# other'"):
            read_skill(self.skill("other", GOOD), "other")

    def test_a_file_that_does_not_start_with_the_title_is_refused(self):
        with self.assertRaisesRegex(ValueError, "must start with"):
            read_skill(self.skill("demo", "\n" + GOOD), "demo")

    def test_no_description_is_refused(self):
        text = "# demo\n\n| Tool | Tier | What |\n|---|---|---|\n| `a_tool` | 0 | x |\n"
        with self.assertRaisesRegex(ValueError, "no description"):
            read_skill(self.skill("demo", text), "demo")

    def test_a_blurb_that_names_a_file_or_note_of_the_project_is_refused(self):
        for bad in ("Do a thing (see `docs/M2.md`) with a file.", "Do a thing described in docs/M2.md for a file.",
                    "Do a `thing` with a file."):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "router would match"):
                    read_skill(self.skill("demo", GOOD.replace("Do a demo thing with a file.", bad)), "demo")

    def test_a_blurb_over_the_limit_is_refused_and_one_at_the_limit_is_kept(self):
        at_limit = "A" * (MAX_BLURB - 1) + "."
        self.assertEqual(read_skill(self.skill("demo", GOOD.replace("Do a demo thing with a file.", at_limit)), "demo").blurb, at_limit)
        over = "A" * MAX_BLURB + "."
        with self.assertRaisesRegex(ValueError, f"{MAX_BLURB + 1} characters"):
            read_skill(self.skill("demo", GOOD.replace("Do a demo thing with a file.", over)), "demo")

    def test_a_skill_with_no_tool_rows_is_refused(self):
        with self.assertRaisesRegex(ValueError, "no tool rows"):
            read_skill(self.skill("demo", "# demo\n\nDo a thing.\n"), "demo")

    def test_a_tool_listed_twice_is_refused(self):
        with self.assertRaisesRegex(ValueError, "listed twice"):
            read_skill(self.skill("demo", GOOD + "| `first_tool` | 0 | again |\n"), "demo")

    def test_the_header_row_and_prose_are_not_taken_as_tools(self):
        info = read_skill(self.skill("demo", GOOD + "\nSee `not_a_row` for more.\n"), "demo")
        self.assertEqual(info.tools, ("first_tool", "second_tool"))


class Loading(Workspace):
    def test_every_folder_with_a_skill_file_is_loaded_in_name_order(self):
        self.skill("zeta", GOOD.replace("# demo", "# zeta"))
        self.skill("alpha", GOOD.replace("# demo", "# alpha"))
        self.assertEqual(list(load_index(self.root)), ["alpha", "zeta"])

    def test_folders_without_a_skill_file_and_loose_files_are_skipped(self):
        self.skill("alpha", GOOD.replace("# demo", "# alpha"))
        os.makedirs(os.path.join(self.root, "__pycache__"))
        with open(os.path.join(self.root, "notes.txt"), "w") as f:
            f.write("x")
        self.assertEqual(list(load_index(self.root)), ["alpha"])

    def test_an_empty_folder_is_refused(self):
        with self.assertRaisesRegex(ValueError, "no skills found"):
            load_index(self.root)

    def test_one_bad_skill_stops_the_load_and_names_it(self):
        self.skill("alpha", GOOD.replace("# demo", "# alpha"))
        self.skill("beta", "# beta\n")
        with self.assertRaisesRegex(ValueError, "skill beta"):
            load_index(self.root)


class TheRealSkills(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = load_index()

    def test_the_four_skills_are_there(self):
        self.assertEqual(sorted(self.index), ["apps", "files", "notes", "quiz"])

    def test_each_blurb_is_the_first_sentence_of_its_file(self):
        self.assertEqual(self.index["quiz"].blurb, "Quiz the user on one of their notes, and grade an answer against it.")
        self.assertEqual(self.index["apps"].blurb, "Open an installed app, a web address, or a folder.")
        self.assertTrue(self.index["files"].blurb.startswith("Read, search, create, edit"))
        self.assertTrue(self.index["notes"].blurb.startswith("Create a Markdown note"))

    def test_the_index_lists_exactly_the_tools_each_skill_registers(self):
        for name, info in self.index.items():
            with self.subTest(skill=name):
                workdir = tempfile.mkdtemp()
                self.addCleanup(shutil.rmtree, workdir, True)
                reg = Registry()
                SKILLS[name](reg, workdir)
                self.assertEqual(sorted(info.tools), sorted(reg.names()))

    def test_the_router_text_is_the_blurb_then_the_tool_names(self):
        self.assertEqual(router_text(self.index["notes"]),
                         "Create a Markdown note, or add a tag to one, inside the folders the user has granted. "
                         "Tools: create_note, add_tag.")


if __name__ == "__main__":
    unittest.main()
