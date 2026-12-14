"""Every path argument of every tool carries the same one-sentence description (docs/EVAL-V3.md), and nothing else
in any tool's schema changed with it.

Run: .venv/bin/python -m unittest test_pathdoc -v
"""
import hashlib
import json
import tempfile
import unittest

from modules.evalrun import SKILLS, load_eval, set_task_set
from modules.toolreg import PATH_DESCRIPTION, Registry, path_schema

PATH_NAMES = ("path", "src", "dst")
# The sha256 of every skill's exported schemas with the description of the path arguments removed, taken on
# 11 Dec 2026 before the sentence was added. If a tool, a schema or another description changes, this changes, and
# that is a change of evaluation version that has to be made on purpose.
SCHEMAS_WITHOUT_PATH_DESCRIPTIONS = "53230be9b850eeea5d35dbea831a1176e040b9327bfe1eb3ad98196fd82dc2b2"


def all_schemas():
    sandbox = tempfile.mkdtemp(prefix="hb_pathdoc_")
    out = {}
    for name, register in sorted(SKILLS.items()):
        reg = Registry()
        register(reg, sandbox)
        out[name] = reg.export_schemas()
    return out


def path_properties(schemas):
    for skill in schemas.values():
        for tool in skill:
            for name, prop in tool["function"]["parameters"].get("properties", {}).items():
                if name in PATH_NAMES:
                    yield tool["function"]["name"], name, prop


class PathDescription(unittest.TestCase):
    def test_every_path_argument_carries_the_sentence(self):
        found = list(path_properties(all_schemas()))
        self.assertEqual(len(found), 14)
        for tool, name, prop in found:
            self.assertEqual(prop.get("description"), PATH_DESCRIPTION, f"{tool}.{name}")

    def test_the_sentence_is_on_no_other_argument(self):
        for skill in all_schemas().values():
            for tool in skill:
                for name, prop in tool["function"]["parameters"].get("properties", {}).items():
                    if name not in PATH_NAMES:
                        self.assertNotEqual(prop.get("description"), PATH_DESCRIPTION, f"{tool['function']['name']}.{name}")

    def test_nothing_else_in_any_schema_changed(self):
        schemas = all_schemas()
        for _, _, prop in path_properties(schemas):
            prop.pop("description", None)       # `src` and `dst` of move_file are one shared dict
        blob = json.dumps(schemas, sort_keys=True)
        self.assertEqual(hashlib.sha256(blob.encode()).hexdigest(), SCHEMAS_WITHOUT_PATH_DESCRIPTIONS)

    def test_the_example_names_none_of_the_fixtures_folders_or_files(self):
        set_task_set(2)
        self.addCleanup(set_task_set, 1)
        names = set()
        for path in load_eval()["fixture"]["files"]:
            names.update(part.lower() for part in path.replace(".", "/").split("/") if part)
        words = {w.strip(",.").lower() for w in PATH_DESCRIPTION.replace("/", " ").split()}
        self.assertEqual(words & names - {"for", "a"}, set())
        self.assertNotIn("notes", PATH_DESCRIPTION.lower())
        self.assertNotIn("docs", PATH_DESCRIPTION.lower())

    def test_each_call_returns_a_fresh_dict(self):
        a, b = path_schema(), path_schema()
        self.assertEqual(a, b)
        a["description"] = "changed"
        self.assertEqual(b["description"], PATH_DESCRIPTION)

    def test_the_path_still_has_its_length_limits(self):
        schema = path_schema()
        self.assertEqual((schema["type"], schema["minLength"], schema["maxLength"]), ("string", 1, 1024))


if __name__ == "__main__":
    unittest.main()
