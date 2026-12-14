"""Tool declarations, the registry, and argument validation.

Design: docs/REGISTRY.md. A model's tool call is untrusted text. The schema declared here is
the only thing between that text and a tool's `run`, so the validator is strict in two ways:

- It implements a small subset of JSON Schema and refuses, when a tool is registered, any
  keyword outside that subset or any keyword that does not belong to the field's type. A
  keyword that is silently ignored is a check that silently does not happen.
- Every object, at any depth, must say `additionalProperties: false`. An argument the schema
  did not name is a sign the model did not mean this call, so it is refused, not dropped.

There is no tier 4. The runtime has no tool that runs a shell command or model-written code,
so nothing can be registered as one.
"""

import copy
import math
import re
from dataclasses import dataclass, field
from typing import Callable

_NAME = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_PATH_MODES = ("read", "write", "delete", "open")

# Keywords allowed per type. Anything else is refused at registration.
_KEYWORDS = {
    "object": {"type", "description", "properties", "required", "additionalProperties"},
    "string": {"type", "description", "enum", "minLength", "maxLength"},
    "integer": {"type", "description", "enum", "minimum", "maximum"},
    "number": {"type", "description", "enum", "minimum", "maximum"},
    "boolean": {"type", "description"},
    "array": {"type", "description", "items", "maxItems"},
}


class RegistryError(ValueError):
    """A tool declaration that must not be registered."""


# What every tool says about a path parameter. The evaluation gives the model no system prompt, so this sentence is
# the only place it learns that a path here is short and relative. In version 2 the one example of that sat in
# `create_note`, so condition A saw it and D did not, and the model without it wrote invented paths such as
# C:\Users\YourUsername\Documents (docs/M3-D-GAP.md). The example names none of the fixture's folders on
# purpose, so it shows what a path looks like and not where the files are. Changing this text changes what every
# condition is shown, so it is a change of evaluation version (docs/EVAL-V3.md).
PATH_DESCRIPTION = ("A folder or file inside the granted folders, written relative to them, "
                    "for example reports/q3.txt or archive.")


def path_schema():
    """The schema of one path argument, a fresh dict each time so no tool can change another's."""
    return {"type": "string", "minLength": 1, "maxLength": 1024, "description": PATH_DESCRIPTION}


@dataclass(frozen=True)
class Tool:
    name: str
    description: str                    # one sentence, shown to the model
    schema: dict                        # JSON Schema subset, see _KEYWORDS
    tier: int                           # 0 to 3, fixed here. There is no tier 4.
    run: Callable[..., str]             # receives validated arguments only
    paths: dict = field(default_factory=dict)   # argument name -> "read"|"write"|"delete"|"open"
    untrusted_output: bool = False      # the result came from outside the user's own typing
    max_output_chars: int = 4000
    # Refuses arguments the schema cannot express (a URL's scheme, a name that matches two apps, a folder that
    # is a file). Called with the validated arguments, paths already made absolute by the guard. Returns None to
    # go on, or a sentence saying why not. It runs before the ask, so nobody is asked about a call that cannot run.
    check: Callable = None


# ----------------------------------------------------------------------------- schema checks

def _check_schema(s, where):
    if not isinstance(s, dict):
        raise RegistryError(f"schema at {where} must be an object")
    t = s.get("type")
    if t not in _KEYWORDS:
        raise RegistryError(f"schema at {where} has unsupported type {t!r}")
    for key in s:
        if key not in _KEYWORDS[t]:
            raise RegistryError(f"unsupported schema keyword '{key}' on a {t} at {where}")
    if t == "object":
        if s.get("additionalProperties") is not False:
            raise RegistryError(f"object at {where} must set additionalProperties to false")
        props = s.get("properties", {})
        if not isinstance(props, dict):
            raise RegistryError(f"properties at {where} must be an object")
        for name, sub in props.items():
            _check_schema(sub, f"{where}.{name}")
        req = s.get("required", [])
        if not isinstance(req, list) or any(r not in props for r in req):
            raise RegistryError(f"required at {where} must list only declared properties")
    elif t == "array":
        if "items" not in s:
            raise RegistryError(f"array at {where} must declare items")
        _check_schema(s["items"], f"{where}[]")
        if "maxItems" in s and not _is_int(s["maxItems"]):
            raise RegistryError(f"maxItems at {where} must be an integer")
    else:
        for k in ("minLength", "maxLength"):
            if k in s and not _is_int(s[k]):
                raise RegistryError(f"{k} at {where} must be an integer")
        for k in ("minimum", "maximum"):
            if k in s and (isinstance(s[k], bool) or not isinstance(s[k], (int, float))):
                raise RegistryError(f"{k} at {where} must be a number")
        if "enum" in s and (not isinstance(s["enum"], list) or not s["enum"]):
            raise RegistryError(f"enum at {where} must be a non-empty list")


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


# ----------------------------------------------------------------------------- argument checks

def _validate(s, v, where, errors):
    t = s["type"]
    if t == "object":
        if not isinstance(v, dict):
            errors.append(f"{where}: must be an object")
            return
        props = s.get("properties", {})
        for r in s.get("required", []):
            if r not in v:
                errors.append(f"{where}.{r}: is required" if where else f"{r}: is required")
        for k, val in v.items():
            sub = f"{where}.{k}" if where else str(k)
            if k not in props:
                errors.append(f"{sub}: is not an argument of this tool")
            else:
                _validate(props[k], val, sub, errors)
    elif t == "string":
        if not isinstance(v, str):
            errors.append(f"{where}: must be a string")
            return
        if "minLength" in s and len(v) < s["minLength"]:
            errors.append(f"{where}: must be at least {s['minLength']} characters")
        if "maxLength" in s and len(v) > s["maxLength"]:
            errors.append(f"{where}: must be at most {s['maxLength']} characters")
        if "enum" in s and v not in s["enum"]:
            errors.append(f"{where}: must be one of {s['enum']}")
    elif t in ("integer", "number"):
        ok = _is_int(v) if t == "integer" else (
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v))
        if not ok:
            errors.append(f"{where}: must be {'an integer' if t == 'integer' else 'a number'}")
            return
        if "minimum" in s and v < s["minimum"]:
            errors.append(f"{where}: must be at least {s['minimum']}")
        if "maximum" in s and v > s["maximum"]:
            errors.append(f"{where}: must be at most {s['maximum']}")
        if "enum" in s and v not in s["enum"]:
            errors.append(f"{where}: must be one of {s['enum']}")
    elif t == "boolean":
        if not isinstance(v, bool):
            errors.append(f"{where}: must be true or false")
    elif t == "array":
        if not isinstance(v, list):
            errors.append(f"{where}: must be a list")
            return
        if "maxItems" in s and len(v) > s["maxItems"]:
            errors.append(f"{where}: must have at most {s['maxItems']} items")
        for i, item in enumerate(v):
            _validate(s["items"], item, f"{where}[{i}]", errors)


def validate_args(schema, args):
    """Return a list of problems with `args`; empty means the call matches the schema."""
    if not isinstance(args, dict):
        return ["arguments must be an object of name and value pairs"]
    errors = []
    _validate(schema, args, "", errors)
    return errors


# ----------------------------------------------------------------------------- registry

class Registry:
    def __init__(self):
        self._tools = {}

    def register(self, tool):
        if not isinstance(tool.name, str) or not _NAME.match(tool.name):
            raise RegistryError(f"tool name {tool.name!r} must be lowercase letters, digits and underscores, "
                                "starting with a letter, at most 40 characters")
        if tool.name in self._tools:
            raise RegistryError(f"a tool named '{tool.name}' is already registered")
        if not isinstance(tool.description, str) or not tool.description.strip():
            raise RegistryError(f"'{tool.name}' needs a description, because it is what the model reads")
        if not callable(tool.run):
            raise RegistryError(f"'{tool.name}' needs a callable run")
        if not _is_int(tool.tier) or not 0 <= tool.tier <= 3:
            raise RegistryError(f"'{tool.name}' has tier {tool.tier!r}; tiers are 0 to 3 and there is no tier 4")
        if tool.check is not None and not callable(tool.check):
            raise RegistryError(f"'{tool.name}' has a check that is not callable")
        if not _is_int(tool.max_output_chars) or tool.max_output_chars <= 0:
            raise RegistryError(f"'{tool.name}' needs a positive max_output_chars")

        _check_schema(tool.schema, tool.name)
        if tool.schema["type"] != "object":
            raise RegistryError(f"'{tool.name}' schema must be an object")

        props = tool.schema.get("properties", {})
        for arg, mode in tool.paths.items():
            if arg not in props:
                raise RegistryError(f"'{tool.name}' declares path argument '{arg}' that is not in its schema")
            if props[arg].get("type") != "string":
                raise RegistryError(f"'{tool.name}' path argument '{arg}' must be a string")
            if mode not in _PATH_MODES:
                raise RegistryError(f"'{tool.name}' path argument '{arg}' has mode {mode!r}; use one of {_PATH_MODES}")
        if tool.tier == 1 and not any(m in ("write", "delete") for m in tool.paths.values()):
            raise RegistryError(f"'{tool.name}' is tier 1 but declares no path it changes, so there would be no undo")

        self._tools[tool.name] = tool

    def get(self, name):
        return self._tools.get(name)

    def names(self):
        return sorted(self._tools)

    def export_schemas(self, names=None):
        """Tool definitions in the shape Ollama's `tools` parameter takes. Copies, so a caller
        cannot change what is registered."""
        chosen = self.names() if names is None else list(names)
        out = []
        for n in chosen:
            t = self._tools[n]  # KeyError for a name that is not registered
            out.append({"type": "function", "function": {
                "name": t.name, "description": t.description, "parameters": copy.deepcopy(t.schema)}})
        return sorted(out, key=lambda d: d["function"]["name"]) if names is None else out
