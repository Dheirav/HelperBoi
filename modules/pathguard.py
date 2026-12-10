"""The one place that decides whether a path may be touched.

Source of the rules: docs/THREAT-MODEL.md, "Paths on Windows". Spec: test_windows_paths.py.

Two stages, in this order, because they catch different things:

1. Text rules on the string as typed. These need no filesystem: a stream name or a
   reserved device name is wrong whatever it resolves to, and resolving first would
   let `realpath` quietly turn some of them into something that looks harmless.
2. Resolve, then check containment. `realpath` follows symlinks and junctions and
   returns long names for 8.3 short names, so a link out of a granted folder is judged
   by where it lands.

The rules apply on Linux as well as Windows. A note written here may be synced to a
Windows machine, and a name that is legal on ext4 but means a device or a hidden
stream there is a trap in both places. The cost is that a filename containing a colon
is refused everywhere, for example a timestamp like `10:30`.

Returns a Decision rather than a bool because the reason is needed later, by the
permission broker's prompt and by the audit log. `bool(decision)` is `allowed`.
"""

import json
import os
import re
import tempfile
from dataclasses import dataclass

from modules.platform_compat import IS_WINDOWS, is_foreign_path, normalize_path, to_linux_path

_ROOT = os.path.realpath(os.path.join(os.path.dirname(__file__), ".."))

# Device names Windows reserves in every folder, with or without an extension.
# COM and LPT also exist with superscript digits on Windows 10 and later.
_RESERVED = (
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"COM{d}" for d in "123456789\u00b9\u00b2\u00b3"}
    | {f"LPT{d}" for d in "123456789\u00b9\u00b2\u00b3"}
)
# `C:foo` is "foo in the current folder of drive C", which is not where the caller thinks.
_DRIVE_RELATIVE = re.compile(r"^[A-Za-z]:(?![\\/]|$)")


@dataclass(frozen=True)
class Decision:
    allowed: bool
    rule: str      # short stable code, safe to match on: "ok", "stream", "outside-grant", ...
    reason: str    # one plain sentence for a person

    def __bool__(self):
        return self.allowed


def _no(rule, reason):
    return Decision(False, rule, reason)


def _is_reserved(component):
    # Windows ignores trailing dots and spaces and anything after the first dot, so
    # "NUL", "nul.txt", "NUL.tar.gz", "NUL." and "NUL .md" all name the device.
    base = component.split(".", 1)[0].rstrip(" ")
    return base.upper() in _RESERVED


def _text_rules(raw):
    if not raw or not raw.strip():
        return _no("empty", "The path is empty.")
    if any(ord(c) < 32 for c in raw):
        return _no("control-char", "The path contains a control character.")

    slashed = raw.replace("\\", "/")
    # Covers \\server\share, \\?\C:\x, \\.\pipe\x, //server/x and //?/C:/x in one rule.
    if slashed.startswith("//"):
        return _no("unc-or-device-prefix",
                   "Network (UNC), extended-length (\\\\?\\) and device (\\\\.\\) paths are not allowed.")
    if is_foreign_path(raw):
        return _no("foreign-drive", "That drive does not exist on this machine.")
    if _DRIVE_RELATIVE.match(raw.strip()):
        return _no("drive-relative", "A drive-relative path like C:foo depends on a hidden current folder.")

    # The drive prefix (C:) is the only legitimate colon. Strip it before looking for streams.
    rest = os.path.splitdrive(normalize_path(raw))[1] if IS_WINDOWS else normalize_path(raw)
    for part in re.split(r"[\\/]+", rest):
        if not part:
            continue
        if ":" in part:
            return _no("stream", f"'{part}' names an NTFS alternate data stream, which hides data inside a file.")
        if _is_reserved(part):
            return _no("reserved-name", f"'{part}' is a reserved Windows device name.")
    return None


def _plain(path):
    """realpath can return the \\\\?\\C:\\ form on Windows; compare without it."""
    p = os.path.realpath(path)
    if IS_WINDOWS and p.startswith("\\\\?\\") and not p.startswith("\\\\?\\UNC\\"):
        p = p[4:]
    return os.path.normcase(p)


def _inside(target, root):
    try:
        return os.path.commonpath([target, root]) == root
    except ValueError:  # different drives
        return False


def granted_roots():
    """The folders the assistant may read and write: the project, the temp folder, the vault."""
    roots = [_ROOT, os.path.realpath(tempfile.gettempdir())]
    try:
        cfg_path = os.path.join(_ROOT, "config.json")
        if os.path.exists(cfg_path):
            with open(cfg_path, "r", encoding="utf-8") as f:
                vault = json.load(f).get("obsidian_vault_path")
            if vault:
                roots.append(os.path.realpath(to_linux_path(vault)))
    except Exception:
        pass  # a broken config must not widen access; it just adds no vault
    return [os.path.normcase(r) for r in roots]


def check_path(path, roots=None):
    """Decide whether `path` may be used. Refuses by default: any error is a refusal.

    `roots` replaces the default grants (project, temp folder, vault) with exactly these folders.
    An empty list grants nothing. The evaluation sandbox needs this: it sits under the temp
    folder, so the default grants would also allow its sibling folders."""
    try:
        if not isinstance(path, (str, os.PathLike)):
            return _no("not-a-path", "The path is not text.")
        raw = os.fspath(path)
        refused = _text_rules(raw)
        if refused is not None:  # not `if refused`: a refusal is falsy by design
            return refused
        target = _plain(normalize_path(raw))
        grants = granted_roots() if roots is None else [_plain(r) for r in roots]
        for root in grants:
            if _inside(target, root):
                return Decision(True, "ok", "Inside a granted folder.")
        return _no("outside-grant", "The path resolves outside every granted folder.")
    except Exception as e:  # fail closed
        return _no("error", f"The path could not be checked ({type(e).__name__}).")
