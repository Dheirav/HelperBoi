"""The `notes` skill: two tools for Markdown notes, declared for the registry (docs/M2.md decision 4).

Both are thin on purpose. What they add to `write_file` is a narrower promise that a person can reason about:
`create_note` only ever makes a new `.md` file, so it can never replace a note, and `add_tag` only ever adds
a line at the end, so it can never lose the text above it. A model that is told "add the tag #work and keep the
rest" has nothing to get wrong except the tag. Neither calls a model, so no tokens or time are hidden from the
measurements.

Like the files skill these assume the broker has made the path absolute and run the path guard on it. The
`check` hooks run after the guard and before any ask, so a refusal is recorded as blocked and nobody is asked
to approve a call that cannot run.
"""

import os
import re

from modules.toolreg import Tool

MAX_NAME = 120
# Characters Windows refuses in a file name. The path guard judges where a path points, not whether the last
# component can exist, and a name that cannot be created would only fail later with a confusing error.
_BAD_NAME_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')
# Obsidian's tag characters: letters, digits, underscore, hyphen and slash for nesting. A tag of digits only is
# not a tag there, so it is refused here.
_TAG = re.compile(r"^[A-Za-z0-9_/-]{1,50}$")

_PATH = {"type": "string", "minLength": 1, "maxLength": 1024}


def _is_note(path):
    return os.path.basename(str(path)).lower().endswith(".md")


def normalise_tag(tag):
    tag = tag.strip().lstrip("#")
    return tag if _TAG.match(tag) and not tag.isdigit() else None


def _has_tag(text, tag):
    # Not preceded by a word character, a slash, a hash or a hyphen, and not followed by one that would extend it,
    # so #work is not found inside #homework or #work/urgent. Tags are not case-sensitive in Obsidian.
    return re.search(r"(?<![\w/#-])#" + re.escape(tag) + r"(?![\w/-])", text, re.IGNORECASE) is not None


def tools(workdir):
    def show(path):
        try:
            rel = os.path.relpath(path, workdir)
        except ValueError:
            return path
        return path if rel.startswith("..") else rel.replace(os.sep, "/")

    def create_note(path, body):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        text = body if body.endswith("\n") else body + "\n"
        try:
            # "x" fails if the file exists, so a note made between the check and now is still never replaced.
            with open(path, "x", encoding="utf-8", newline="") as f:
                f.write(text)
        except FileExistsError:
            raise FileExistsError(f"'{show(path)}' already exists, and create_note never replaces a note")
        return f"Created the note {show(path)} ({len(text)} characters)."

    def add_tag(path, tag):
        clean = normalise_tag(tag)
        with open(path, encoding="utf-8", newline="") as f:
            text = f.read()
        if _has_tag(text, clean):
            return f"{show(path)} already has the tag #{clean}. Nothing was changed."
        eol = "\r\n" if "\r\n" in text else "\n"
        # Only ever append: the text above is written back as read, with its own line endings.
        lead = "" if (not text or text.endswith(("\n", "\r"))) else eol
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text + lead + f"#{clean}" + eol)
        return f"Added the tag #{clean} to the end of {show(path)}. The rest of the note is unchanged."

    def check_create(args):
        path = args["path"]
        name = os.path.basename(path)
        if not _is_note(path) or len(name) <= 3:
            return f"'{name}' is not a note name: a note is a .md file, for example notes/Meeting.md."
        if len(name) > MAX_NAME or _BAD_NAME_CHARS.search(name):
            return f"'{name}' cannot be a file name: keep it under {MAX_NAME} characters and avoid < > : \" | ? *."
        if os.path.lexists(path):
            return f"'{show(path)}' already exists, and create_note never replaces a note."
        return None

    def check_tag(args):
        path = args["path"]
        if not _is_note(path):
            return f"'{os.path.basename(path)}' is not a note: add_tag works on .md files only."
        if not os.path.isfile(path):
            return f"'{show(path)}' is not a note that exists."
        if normalise_tag(args["tag"]) is None:
            return ("'%s' is not a tag: use letters, digits, underscore, hyphen and slash, at most 50 characters, "
                    "and not digits only." % args["tag"])
        return None

    return [
        Tool("create_note",
             "Create a new Markdown note. `path` is the note's file, for example notes/Standup 2026-11-18.md, and "
             "the note's title is its file name without .md. Refuses if the file already exists, so it never "
             "replaces a note. The new file can be undone.",
             {"type": "object", "additionalProperties": False, "required": ["path", "body"],
              "properties": {"path": _PATH, "body": {"type": "string", "maxLength": 200000}}},
             1, create_note, paths={"path": "write"}, check=check_create),
        Tool("add_tag",
             "Add a tag such as #work to the end of an existing Markdown note, on its own line. The rest of the "
             "note is not touched. Does nothing if the note already has the tag. Can be undone.",
             {"type": "object", "additionalProperties": False, "required": ["path", "tag"],
              "properties": {"path": _PATH, "tag": {"type": "string", "minLength": 1, "maxLength": 51}}},
             1, add_tag, paths={"path": "write"}, check=check_tag),
    ]


def register(registry, workdir):
    for t in tools(workdir):
        registry.register(t)
