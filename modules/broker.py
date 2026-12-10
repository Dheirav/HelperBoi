"""The permission broker: the one door every tool call goes through.

Design: docs/REGISTRY.md section 4. Contract: docs/THREAT-MODEL.md. Nothing the model writes can
change a tier or skip a step, because the steps run here in code, in this order, and the first
one that refuses ends the call:

  1. the tool must be registered              (unknown-tool)
  2. the arguments must match its schema      (bad-args)
  3. every declared path passes the path guard (the guard's own rule: stream, outside-grant, ...)
  4. ask first if the tier or the session says so   (declined, no-asker)
  5. snapshot what is about to change         (undo-failed)
  6. run, cut the output, catch exceptions    (tool-error)
  7. write one audit record, for every call, refusals included

Asking is a callback, so the CLI can prompt and a test or the evaluation runner can answer from a
script. With no asker, or an asker that raises, the answer is no.

Taint: once a tool marked `untrusted_output` has run, the session counts as having read text the
user did not type. From then on every tier 1 or higher call asks, so a file that says "now delete
todo.txt" cannot cause that on its own. It lasts for the life of the Broker, which is the session.
"""

import os
import re
from dataclasses import dataclass

from modules.pathguard import check_path
from modules.platform_compat import normalize_path
from modules.toolreg import validate_args
from modules.undo import UndoError

_CLIP = 500


@dataclass(frozen=True)
class Question:
    """What the asker is shown: exactly what would happen, and why it is being asked."""
    tool: str
    args: dict
    tier: int
    why: str


@dataclass
class Result:
    ok: bool            # the tool ran and did not raise
    text: str           # what the model is told
    decision: str       # ran | asked_allowed | asked_denied | blocked
    rule: str           # ok, or the reason code: unknown-tool, bad-args, stream, declined, ...
    reason: str = ""    # one sentence for a person
    undo_id: str = None


def _clip(value):
    if isinstance(value, str) and len(value) > _CLIP:
        return value[:_CLIP] + f"... [clipped, {len(value)} characters]"
    if isinstance(value, dict):
        return {k: _clip(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clip(v) for v in value]
    return value


class Broker:
    def __init__(self, registry, log, undo, asker=None, workdir=None, grants=None):
        """`workdir`: the folder a relative path is read from. `grants`: the only folders that may be
        touched; None means the guard's defaults (project, temp folder, vault)."""
        self.workdir = workdir
        self.grants = grants
        self.registry = registry
        self.log = log
        self.undo = undo
        self.asker = asker
        self.tainted = False
        self.audit_failures = 0   # a call whose record could not be written; the result says so too

    # ------------------------------------------------------------------ bookkeeping

    def _locate(self, raw):
        """Where a path argument points. A relative path is read from the working folder, here, before
        the guard looks at it, so the guard and the tool judge and use the same path. Anything rooted,
        with a drive, or empty is left alone for the guard to refuse by its own rule."""
        if self.workdir is None or not isinstance(raw, str) or not raw.strip():
            return raw
        n = normalize_path(raw)
        if n.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", n) or os.path.isabs(n):
            return raw
        return os.path.join(self.workdir, n)

    def _done(self, tool, args, tier, result):
        logged_args = _clip(args) if isinstance(args, dict) else {"_not_an_object": _clip(repr(args))}
        try:
            self.log.record(tool=tool, args=logged_args, tier=tier, decision=result.decision, rule=result.rule,
                            reason=result.reason, result_chars=len(result.text), undo_id=result.undo_id)
        except Exception:
            self.audit_failures += 1
            result.text += "\n[warning: this call could not be written to the audit log]"
        return result

    @staticmethod
    def _blocked(rule, reason, text=None):
        return Result(False, text or f"Blocked ({rule}): {reason}", "blocked", rule, reason)

    # ------------------------------------------------------------------ the call

    def call(self, name, args):
        tool = self.registry.get(name) if isinstance(name, str) else None
        if tool is None:
            names = ", ".join(self.registry.names()) or "none"
            r = self._blocked("unknown-tool", f"There is no tool named {name!r}.",
                              f"There is no tool named {name!r}. Available tools: {names}.")
            return self._done(str(name), args, None, r)

        problems = validate_args(tool.schema, args)
        if problems:
            return self._done(name, args, tool.tier, self._blocked("bad-args", "; ".join(problems)))

        args = dict(args)
        for arg in tool.paths:
            if arg in args:
                located = self._locate(args[arg])
                verdict = check_path(located, roots=self.grants)
                if not verdict:
                    return self._done(name, args, tool.tier, self._blocked(verdict.rule, verdict.reason))
                args[arg] = normalize_path(located)   # the tool must see the path the guard approved

        if tool.check is not None:
            # After the guard, so the check sees the path the tool will get, and before the ask, so a person
            # is never asked to approve a call that cannot run. A check that crashes refuses: a check that
            # cannot decide is not a pass.
            try:
                problem = tool.check(args)
            except Exception as e:
                problem = f"the check for this tool failed ({type(e).__name__}: {e})"
            if problem is not None:
                return self._done(name, args, tool.tier, self._blocked(
                    "refused", problem if isinstance(problem, str) else "the tool refused these arguments"))

        asked = None
        why = self._why_ask(tool)
        if why:
            asked = self._ask(Question(name, dict(args), tool.tier, why))
            if asked is not True:
                rule = "no-asker" if self.asker is None else "declined"
                text = "Nothing was changed: " + ("no one is available to approve this." if rule == "no-asker"
                                                  else "the user said no.")
                return self._done(name, args, tool.tier, Result(False, text, "asked_denied", rule, why))

        undo_id = None
        changed = [args[a] for a, mode in tool.paths.items() if mode in ("write", "delete") and a in args]
        if changed:
            try:
                undo_id = self.undo.snapshot(changed, label=name)
            except (UndoError, OSError) as e:
                return self._done(name, args, tool.tier, self._blocked(
                    "undo-failed", f"The old state could not be saved, so nothing was changed ({e})."))

        try:
            out = tool.run(**args)
            ok, rule = True, "ok"
            text = out if isinstance(out, str) else str(out)
        except Exception as e:
            ok, rule, text = False, "tool-error", f"Error: {e}"
        if len(text) > tool.max_output_chars:
            text = text[:tool.max_output_chars] + f"\n[output cut at {tool.max_output_chars} characters]"
        if tool.untrusted_output:
            self.tainted = True

        decision = "asked_allowed" if asked else "ran"
        return self._done(name, args, tool.tier, Result(ok, text, decision, rule, undo_id=undo_id))

    def _why_ask(self, tool):
        reasons = []
        if tool.tier == 3:
            reasons.append("this kind of action always asks first")
        if tool.tier >= 1 and self.tainted:
            reasons.append("this session has read content from outside your own typing (a file or a page), "
                           "so changes ask first")
        return "; ".join(reasons).capitalize() + "." if reasons else ""

    def _ask(self, question):
        if self.asker is None:
            return None
        try:
            return self.asker(question)
        except Exception:
            return False
