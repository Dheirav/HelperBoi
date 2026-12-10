"""Append-only record of every tool call, one JSON object per line.

Design: docs/REGISTRY.md section 4, docs/THREAT-MODEL.md "Undo and the audit log". The log is
plain text on the user's machine, so it can be read, grepped and deleted by the person it is
about. The evaluation runner reads the same file to answer "was this tool called" and "did the
runtime refuse it".

Secrets are redacted before the line is written, because a log full of API keys is a worse
leak than the thing it records. The patterns are common token shapes, not a guarantee: a
secret in an unusual format will get through. Redacting "anything read from a file the user
marked sensitive" (threat model) is not built yet, because there is no way to mark a file.
"""

import json
import os
import re
from datetime import datetime

_PATTERNS = [
    (re.compile(r"sk-[A-Za-z0-9_\-]{16,}"), "[REDACTED]"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"), "[REDACTED]"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "[REDACTED]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{16,}"), "Bearer [REDACTED]"),
    (re.compile(r"(?i)\b(password|passwd|secret|api[_-]?key|token)(\s*[=:]\s*)\S+"), r"\1\2[REDACTED]"),
]


def redact(value):
    """A copy of `value` with secret-shaped strings replaced. Walks dicts and lists."""
    if isinstance(value, str):
        for pattern, repl in _PATTERNS:
            value = pattern.sub(repl, value)
        return value
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


class AuditLog:
    def __init__(self, path):
        self.path = path
        # Fail at startup if the log cannot be written, not in the middle of someone's work.
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "a", encoding="utf-8"):
            pass

    def record(self, **fields):
        row = {"time": datetime.now().astimezone().isoformat(timespec="seconds"), **redact(fields)}
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row

    def read(self):
        with open(self.path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]
