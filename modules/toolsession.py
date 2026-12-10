"""The live CLI's one tool path: registry, broker, audit log and undo store, built from the config.

Why this exists: until the cutover the agent loop picked a tool by matching the model's text against a
list of names, and several of those branches wrote, ran code or launched programs with no guard in
front of them (docs/REGISTRY.md section 1). Now there is one place that builds the broker, and every tool
the model can reach is registered on it, so the guard, the asking, undo and the audit log cannot be
skipped by adding a branch somewhere else.

Grants: the vault only. The project folder is not granted, because a model allowed to write there could
rewrite this program, and the temp folder is not granted because nothing in the live CLI needs it.
With no vault configured nothing is granted, so every file tool refuses and says why.
"""

import os
import re
import sys
import urllib.parse

from modules.auditlog import AuditLog
from modules.broker import Broker
from modules.toolreg import Registry, Tool
from modules.undo import UndoError, UndoStore
from skills.apps.tools import register as register_apps
from skills.files.tools import register as register_files
from skills.notes.tools import register as register_notes
from skills.quiz.tools import register as register_quiz

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DEFAULT_DATA_DIR = os.path.join(ROOT, "memory", "broker")     # memory/ is already git-ignored personal state

_TEXT = {"type": "string", "minLength": 1, "maxLength": 20000}


def _one(name, **props):
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


def legacy_tools(vault_path=None):
    """The existing text tools, registered so they are validated, logged and counted like the rest.

    They only take text and return text, so they are tier 0. Imports are inside each function so that a
    test can patch the module that does the work, and so loading this file does not load them all.
    `vector_search` returns note contents, so it counts as untrusted output and taints the session."""

    def summarize(text):
        from modules import summarize as m
        return str(m.summarize_note(text))

    def polish(text):
        from modules import polish as m
        return str(m.polish_note(text))

    def explain_code(code):
        from modules import code_explain as m
        return str(m.explain_code(code))

    def refactor(code):
        from modules import refactor as m
        return str(m.refactor_code(code))

    def vector_search(query):
        from modules import vector_search as m
        results = m.search(query, top_k=3, vault_path=vault_path, verbose=False)
        return f"Found {len(results)} search results: {results}"

    def diagnose():
        from modules import tools_extension as m
        return str(m.system_diagnose(vault_path=vault_path))

    return [
        Tool("summarize", "Summarize a piece of text.", _one("summarize", text=_TEXT), 0, summarize),
        Tool("polish", "Improve the wording of a note. Returns the new text and changes nothing on disk.",
             _one("polish", text=_TEXT), 0, polish),
        Tool("explain_code", "Explain what a piece of code does.", _one("explain_code", code=_TEXT), 0, explain_code),
        Tool("refactor", "Suggest a cleaner version of some code. Returns text and changes nothing on disk.",
             _one("refactor", code=_TEXT), 0, refactor),
        Tool("vector_search", "Search the notes by meaning for a topic.",
             _one("vector_search", query={"type": "string", "minLength": 1, "maxLength": 500}), 0, vector_search,
             untrusted_output=True),
        Tool("diagnose", "Report the state of the system: Ollama, memory, the vault.",
             {"type": "object", "additionalProperties": False, "required": [], "properties": {}}, 0, diagnose),
    ]


def build_broker(workdir, grants, asker=None, data_dir=None, vault_path=None, launcher=None, apps_source=None):
    """`launcher` and `apps_source` are for tests and the evaluation, so nothing opens a window; the live CLI
    leaves them out and gets the real ones."""
    data_dir = data_dir or DEFAULT_DATA_DIR
    os.makedirs(data_dir, exist_ok=True)
    reg = Registry()
    if workdir:
        register_files(reg, workdir)
    register_notes(reg, workdir or os.getcwd())
    register_quiz(reg, workdir or os.getcwd())
    register_apps(reg, workdir or os.getcwd(), launcher=launcher, apps_source=apps_source)
    for t in legacy_tools(vault_path=vault_path or workdir):
        reg.register(t)
    return Broker(reg, AuditLog(os.path.join(data_dir, "audit.jsonl")), UndoStore(os.path.join(data_dir, "undo")),
                  asker=asker, workdir=workdir, grants=list(grants))


_brokers = {}


def get_broker(vault_path, asker=None, data_dir=None):
    """One broker per vault for the life of the process, so taint lasts the whole session."""
    key = (vault_path or "", data_dir)
    if key not in _brokers:
        grants = [vault_path] if vault_path and os.path.isdir(vault_path) else []
        # With nothing granted the broker still exists, so a refusal is logged and explained, not a crash.
        _brokers[key] = build_broker(vault_path if grants else None, grants, asker=asker or cli_asker,
                                     data_dir=data_dir, vault_path=vault_path)
    return _brokers[key]


def cli_asker(question):
    """Ask the person at the terminal. Anything but an explicit yes is a no, and so is no terminal at all
    (voice mode, a pipe, a scheduled run), because an answer nobody gave is not consent."""
    try:
        if not sys.stdin or not sys.stdin.isatty():
            return False
        print(f"\n[ASK] {question.tool} {question.args}")
        print(f"      {question.why}")
        return input("      Allow this? [y/N] ").strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        return False


def undo_last(broker):
    """Put back the most recent change, and say what happened in one line.

    The guard is asked again about every path being restored, because the grants may have changed since
    the change was made, and an undo is a write like any other."""
    from modules.pathguard import check_path

    def allowed(path):
        return bool(check_path(path, roots=broker.grants))     # a refusal is falsy by design

    try:
        got = broker.undo.restore_last(check=allowed)
    except UndoError as e:
        return f"Could not undo: {e}"
    if got is None:
        return "Nothing to undo."
    entry_id, done = got
    return f"Undid {entry_id}: " + "; ".join(done)


_SITES = {"gmail": "https://mail.google.com", "mail": "https://mail.google.com", "youtube": "https://www.youtube.com",
          "github": "https://github.com", "reddit": "https://www.reddit.com", "twitter": "https://x.com",
          "chatgpt": "https://chatgpt.com"}
_GOOGLE = "https://www.google.com"


def urls_for_request(text):
    """What the old `open_browser` did with free text, as a pure function: the addresses to open.

    The addresses are then opened with the `open_url` tool, which refuses any scheme but http and https and any
    host on this machine or network, so this convenience cannot be used to get round those rules. It never opens
    anything itself. Always returns at least one address, and every one starts with http:// or https://."""
    t = (text or "").strip()
    low = t.lower()
    found = [url for site, url in _SITES.items() if site in low]
    if found:
        return list(dict.fromkeys(found))
    if low.startswith(("http://", "https://")):
        return [t]
    if "." in t and " " not in t:
        return [f"https://{t}"]
    if not t or "google" in low or "browser" in low:
        return [_GOOGLE]
    query = re.sub(r"^(can you|please|could you)?\s*(open|search for|search|look up|find|go to)\s*", "", t,
                   flags=re.I).strip()
    return [f"{_GOOGLE}/search?q={urllib.parse.quote(query or t)}"]
