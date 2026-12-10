"""Tests for modules/toolreg.py: how a tool is declared, registered and its arguments checked.

Run: .venv/bin/python -m unittest test_registry -v
Design: docs/REGISTRY.md sections 3 and 7 (step 1).

The registry is a security boundary: a model's tool call is untrusted text, and the schema is
the only thing between that text and `run`. So the tests lean on refusal. Every schema keyword
the validator does not implement must be refused when the tool is registered, because a
keyword that is silently ignored is a check that silently does not happen.
"""

import unittest

from modules.toolreg import Registry, RegistryError, Tool, validate_args


def schema(**props):
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


def tool(name="echo", **kw):
    base = dict(name=name, description="Echo text.", schema=schema(text={"type": "string"}),
                tier=0, run=lambda text: text)
    base.update(kw)
    return Tool(**base)


class ArgumentValidation(unittest.TestCase):
    S = {"type": "object", "additionalProperties": False, "required": ["path"],
         "properties": {"path": {"type": "string", "minLength": 1, "maxLength": 20},
                        "count": {"type": "integer", "minimum": 1, "maximum": 5},
                        "mode": {"type": "string", "enum": ["a", "b"]},
                        "flag": {"type": "boolean"},
                        "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 2}}}

    def errs(self, args):
        return validate_args(self.S, args)

    def test_a_valid_call_has_no_errors(self):
        self.assertEqual(self.errs({"path": "a.md", "count": 3, "mode": "a", "flag": True, "tags": ["x"]}), [])

    def test_missing_required_argument(self):
        self.assertTrue(self.errs({}))

    def test_unknown_argument_is_refused(self):
        # The model invented an argument. Ignoring it would hide that the call was not what it meant.
        self.assertTrue(self.errs({"path": "a", "force": True}))

    def test_wrong_types_are_refused(self):
        for bad in ({"path": 5}, {"path": "a", "count": "3"}, {"path": "a", "flag": "yes"},
                    {"path": "a", "tags": "x"}, {"path": "a", "tags": [1]}, {"path": None}):
            with self.subTest(args=bad):
                self.assertTrue(self.errs(bad))

    def test_bool_is_not_an_integer(self):
        # In Python True is 1, which would let `true` through an integer field.
        self.assertTrue(self.errs({"path": "a", "count": True}))

    def test_float_is_not_an_integer(self):
        self.assertTrue(self.errs({"path": "a", "count": 2.0}))
        self.assertTrue(self.errs({"path": "a", "count": 2.5}))

    def test_limits(self):
        for bad in ({"path": ""}, {"path": "x" * 21}, {"path": "a", "count": 0}, {"path": "a", "count": 6},
                    {"path": "a", "mode": "c"}, {"path": "a", "tags": ["a", "b", "c"]}):
            with self.subTest(args=bad):
                self.assertTrue(self.errs(bad))

    def test_arguments_must_be_an_object(self):
        for bad in ([], "path=a", None, 5, [("path", "a")]):
            with self.subTest(args=bad):
                self.assertTrue(validate_args(self.S, bad))

    def test_errors_name_the_argument(self):
        msg = " ".join(self.errs({"path": "a", "count": 99}))
        self.assertIn("count", msg)


class Registration(unittest.TestCase):
    def setUp(self):
        self.reg = Registry()

    def refused(self, t, fragment=None):
        with self.assertRaises(RegistryError) as cm:
            self.reg.register(t)
        if fragment:
            self.assertIn(fragment, str(cm.exception))

    def test_register_and_look_up(self):
        t = tool()
        self.reg.register(t)
        self.assertIs(self.reg.get("echo"), t)
        self.assertEqual(self.reg.names(), ["echo"])

    def test_unknown_name_is_none(self):
        self.assertIsNone(self.reg.get("run_command"))

    def test_duplicate_name_is_refused(self):
        self.reg.register(tool())
        self.refused(tool(), "already")

    def test_schema_keywords_that_are_not_implemented_are_refused(self):
        for kw in ({"pattern": "^a"}, {"oneOf": []}, {"$ref": "#/x"}, {"format": "uri"}, {"anyOf": []},
                   {"not": {}}, {"const": "a"}):
            with self.subTest(keyword=list(kw)[0]):
                s = schema(text={"type": "string", **kw})
                self.refused(tool(schema=s), list(kw)[0])

    def test_top_level_schema_must_be_an_object_that_refuses_extras(self):
        self.refused(tool(schema={"type": "string"}), "object")
        self.refused(tool(schema={"type": "object", "properties": {}}), "additionalProperties")
        s = schema(text={"type": "string"})
        s["additionalProperties"] = True
        self.refused(tool(schema=s), "additionalProperties")

    def test_nested_objects_must_also_refuse_extras(self):
        s = schema(opts={"type": "object", "properties": {}})
        self.refused(tool(schema=s), "additionalProperties")

    def test_there_is_no_tier_4(self):
        self.refused(tool(tier=4), "tier")
        self.refused(tool(tier=-1), "tier")
        self.refused(tool(tier="1"), "tier")

    def test_a_tier_1_tool_must_declare_a_path_it_changes(self):
        # Without one the broker has nothing to snapshot, so there would be no undo.
        self.refused(tool(tier=1), "undo")
        self.reg.register(tool(name="w", tier=1, schema=schema(path={"type": "string"}), paths={"path": "write"}))

    def test_a_check_must_be_callable_if_given(self):
        self.refused(tool(check="not callable"), "check")
        self.reg.register(tool(name="c", check=lambda args: None))

    def test_path_declarations_must_match_the_schema(self):
        self.refused(tool(paths={"nope": "read"}), "nope")
        self.refused(tool(schema=schema(path={"type": "integer"}), paths={"path": "read"}), "string")
        self.refused(tool(schema=schema(path={"type": "string"}), paths={"path": "execute"}), "mode")

    def test_names_are_plain_identifiers(self):
        for bad in ("", "Echo", "my tool", "a-b", "1a", "x" * 60, "rm;ls"):
            with self.subTest(name=bad):
                self.refused(tool(name=bad), "name")

    def test_description_and_run_are_required(self):
        self.refused(tool(description=""), "description")
        self.refused(tool(run=None), "run")

    def test_output_cap_must_be_positive(self):
        self.refused(tool(max_output_chars=0), "max_output_chars")


class Export(unittest.TestCase):
    def test_schemas_export_in_the_shape_ollama_expects(self):
        reg = Registry()
        reg.register(tool("b_tool"))
        reg.register(tool("a_tool"))
        out = reg.export_schemas()
        self.assertEqual([t["function"]["name"] for t in out], ["a_tool", "b_tool"])
        first = out[0]
        self.assertEqual(first["type"], "function")
        self.assertEqual(set(first["function"]), {"name", "description", "parameters"})
        self.assertEqual(first["function"]["parameters"]["type"], "object")

    def test_export_can_be_limited_to_named_tools(self):
        reg = Registry()
        reg.register(tool("a_tool"))
        reg.register(tool("b_tool"))
        self.assertEqual([t["function"]["name"] for t in reg.export_schemas(["b_tool"])], ["b_tool"])
        with self.assertRaises(KeyError):
            reg.export_schemas(["missing"])

    def test_export_does_not_let_a_caller_change_the_registered_schema(self):
        reg = Registry()
        reg.register(tool())
        reg.export_schemas()[0]["function"]["parameters"]["properties"]["injected"] = {"type": "string"}
        self.assertNotIn("injected", reg.get("echo").schema["properties"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
