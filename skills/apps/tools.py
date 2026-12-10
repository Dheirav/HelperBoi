"""The `apps` skill: open_app, open_url, open_path.

Design: docs/APPS.md. The point of the skill is what it will not do. The old `open_app` ran any executable
it found on PATH and built a URI scheme out of the name it was given. Here the model supplies a name, an
address or a folder, and never a command, a scheme or an executable path:

- an app is found by name in the list Windows itself reports for the Start menu, and what is launched is the
  identifier from that list, so nothing the model wrote reaches the launcher;
- an address must be http or https, must not hide its real host, and must not point at this machine or network;
- only a folder inside a granted folder is opened, because opening a file runs it, and `write_file` can
  create the file.

The launcher and the app list are arguments, so tests and the evaluation never open a window.
"""

import difflib
import ipaddress
import json
import os
import re
import shutil
import subprocess
import time
import unicodedata
from collections import namedtuple
from urllib.parse import urlsplit

from modules.platform_compat import IS_WINDOWS, open_target
from modules.toolreg import Tool

AppEntry = namedtuple("AppEntry", "name appid")

MAX_URL = 2048
LIST_TTL = 600          # seconds the Start menu list is kept
MAX_CANDIDATES = 5

# Shells and script hosts. Opening one gives the person a window and the tool cannot type into it, so the risk
# is small. They are left out anyway because the threat model says no tool runs a command. A list of names is
# never complete, so this is a courtesy to that rule and not a boundary (docs/APPS.md decision 1).
REFUSED_NAMES = ("cmd", "command prompt", "powershell", "pwsh", "terminal", "windows terminal",
                 "wsl", "wscript", "cscript", "mshta")
_REFUSED_WORDS = {"cmd", "powershell", "pwsh", "terminal", "wsl", "wscript", "cscript", "mshta"}
_REFUSED_IDS = ("cmd.exe", "powershell", "pwsh", "windowsterminal", "wsl.exe", "wscript", "cscript", "mshta")


class AppListError(Exception):
    """The Start menu list could not be read. The message is shown to the model."""


# ----------------------------------------------------------------------------- addresses

def _bad_char(c):
    return unicodedata.category(c) in ("Cc", "Cf", "Zs", "Zl", "Zp") or c in '\\"<>'


_NUMERIC_LABEL = re.compile(r"^(0[xX][0-9a-fA-F]*|[0-9]+)$")
_HOST = re.compile(r"^[a-z0-9_-]+(\.[a-z0-9_-]+)*$")
_LOCAL = "this machine or network"


def _ipv4_number(part):
    """One dotted part the way a browser reads it: 0x for hex, a leading 0 for octal, else decimal."""
    if len(part) >= 2 and part[:2].lower() == "0x":
        digits, base = part[2:], 16
    elif len(part) >= 2 and part[0] == "0":
        digits, base = part[1:], 8
    else:
        digits, base = part, 10
    if digits == "":
        return 0
    try:
        return int(digits, base) if re.fullmatch(r"[0-9a-fA-F]+", digits) else None
    except ValueError:
        return None


def _browser_ipv4(labels):
    """The address a browser would read from a host whose last label is a number, or None if it is not one.
    A browser reads `127.1`, `0x7f.0.0.1` and `2130706433` as 127.0.0.1, so the check has to as well."""
    if len(labels) > 4:
        return None
    nums = [_ipv4_number(p) for p in labels]
    if any(n is None for n in nums):
        return None
    if any(n > 255 for n in nums[:-1]) or nums[-1] >= 256 ** (5 - len(labels)):
        return None
    value = 0
    for n in nums[:-1]:
        value = value * 256 + n
    value = value * 256 ** (5 - len(labels)) + nums[-1]
    return ipaddress.IPv4Address(value)


def _host_problem(host):
    if ":" in host:                                        # an IPv6 address, which urlsplit gave without brackets
        try:
            ip = ipaddress.IPv6Address(host)
        except ValueError:
            return "The host is not a valid address."
        # An IPv4 address written inside an IPv6 one (::ffff:127.0.0.1) is refused outright. Whether is_global
        # follows the inner address depends on the Python version, and nothing here needs one.
        if ip.ipv4_mapped is not None or not ip.is_global:
            return f"The address points at {_LOCAL}, which is not opened from here."
        return None
    try:
        host = host.encode("idna").decode("ascii").lower()  # the form a browser would use, fullwidth digits included
    except UnicodeError:
        return "The host name is not valid."
    host = host[:-1] if host.endswith(".") else host
    if not _HOST.match(host):
        return "The host name is not valid."
    if host == "localhost" or host.endswith(".localhost"):
        return f"The address points at {_LOCAL}, which is not opened from here."
    labels = host.split(".")
    if _NUMERIC_LABEL.match(labels[-1]):
        ip = _browser_ipv4(labels)
        if ip is None:
            return "The host looks like a number but is not a valid address."
        if not ip.is_global:
            return f"The address points at {_LOCAL}, which is not opened from here."
    return None


def validate_url(url):
    """None if the address may be opened, else one sentence saying why not."""
    if not isinstance(url, str):
        return "The address must be text."
    if len(url) > MAX_URL:
        return f"The address is longer than {MAX_URL} characters."
    if any(_bad_char(c) for c in url):
        return "The address contains a space, a control character or one of \\ \" < >."
    try:
        parts = urlsplit(url)
        port = parts.port
        host = parts.hostname
    except ValueError:
        return "The address is not a valid web address (check the host and the port)."
    if parts.scheme.lower() not in ("http", "https"):
        return f"Only http and https addresses are opened, and this one is {parts.scheme or 'missing a scheme'!s}."
    if "@" in parts.netloc:
        return ("The address has a name or password in front of the host (the part before @), which can make "
                "one site look like another.")
    if not host:
        return "The address has no host."
    if "%" in host:
        return "The host contains % escapes, which hide where the address goes."
    if port is not None and not 1 <= port <= 65535:
        return "The port is not valid."
    return _host_problem(host)


# ----------------------------------------------------------------------------- the app list

def _clean_text(s, limit):
    return isinstance(s, str) and 0 < len(s.strip()) <= limit and not any(unicodedata.category(c) == "Cc" for c in s)


def parse_start_apps(text):
    """The Get-StartApps output (JSON) as entries. Malformed entries are dropped. Nothing at all is an error,
    because an empty list would make every app look uninstalled."""
    text = (text or "").lstrip("﻿").strip()
    if not text:
        raise AppListError("The Start menu list came back empty.")
    try:
        data = json.loads(text)
    except ValueError:
        raise AppListError("The Start menu list could not be read.")
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise AppListError("The Start menu list could not be read.")
    out = []
    for item in data:
        if isinstance(item, dict) and _clean_text(item.get("Name"), 200) and _clean_text(item.get("AppID"), 512):
            out.append(AppEntry(item["Name"].strip(), item["AppID"].strip()))
    if not out:
        raise AppListError("The Start menu list had no usable entries.")
    return out


def powershell_source(timeout=20):
    """The Start menu as Windows reports it. The command is a constant: no input from the model reaches it."""
    exe = shutil.which("powershell.exe") or shutil.which("powershell")
    if not exe:
        raise AppListError("PowerShell was not found, so the Start menu cannot be listed (opening apps needs Windows).")
    command = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"
    try:
        r = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", command], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        raise AppListError(f"The Start menu could not be listed ({type(e).__name__}).")
    if r.returncode != 0:
        raise AppListError(f"The Start menu could not be listed: {r.stderr.strip()[:200] or 'PowerShell failed'}")
    return parse_start_apps(r.stdout)


def _norm(s):
    return " ".join(s.casefold().split())


def _is_refused(entry):
    name, ident = _norm(entry.name), entry.appid.casefold()
    words = set(re.findall(r"[a-z0-9]+", name))
    return ("command prompt" in name or bool(words & _REFUSED_WORDS)
            or any(s in ident for s in _REFUSED_IDS))


_FORBIDDEN = set('\\/:%"*?<>|')
_EXECUTABLE_ENDINGS = (".exe", ".lnk", ".bat", ".cmd", ".com", ".msi", ".ps1", ".vbs", ".js")
_HOW_TO_NAME = "Give the app's name as the Start menu shows it, for example the word on its icon."


def _query_problem(query):
    if not isinstance(query, str):
        return "The name must be text."
    q = _norm(query)
    if len(q) < 2:
        return "Give at least 2 characters of the app's name."
    if len(q) > 100:
        return "That name is too long to be an app's name."
    if any(c in _FORBIDDEN or unicodedata.category(c) in ("Cc", "Cf") for c in q) or q.endswith(_EXECUTABLE_ENDINGS):
        return "That is not an app name (no paths, schemes, wildcards or file names). " + _HOW_TO_NAME
    return None


def _resolve(query, entries):
    """(entry, message, why). `why` is found, invalid, refused, ambiguous or none."""
    problem = _query_problem(query)
    if problem:
        return None, problem, "invalid"
    q = _norm(query)
    visible = [e for e in entries if not _is_refused(e)]
    exact = [e for e in visible if _norm(e.name) == q]
    if len(exact) == 1:
        return exact[0], None, "found"
    if len(exact) > 1:
        return None, f"More than one app is named '{query.strip()}', so it is not clear which one is meant.", "ambiguous"
    if q in REFUSED_NAMES or any(_norm(e.name) == q for e in entries if _is_refused(e)):
        return (None, f"'{query.strip()}' is not opened by this tool (shells and script hosts are left out). "
                      "The person can open it themselves.", "refused")
    starts = re.compile(r"(?<![a-z0-9])" + re.escape(q))
    matches = [e for e in visible if starts.search(_norm(e.name))]
    if len(matches) == 1:
        return matches[0], None, "found"
    if len(matches) > 1:
        shown = ", ".join(sorted(e.name for e in matches)[:MAX_CANDIDATES])
        return None, f"More than one app starts with '{query.strip()}': {shown}. Ask which one is meant.", "ambiguous"
    close = difflib.get_close_matches(q, [_norm(e.name) for e in visible], n=MAX_CANDIDATES, cutoff=0.6)
    names = [e.name for e in visible if _norm(e.name) in close]
    hint = f" Did you mean: {', '.join(names)}?" if names else ""
    return None, f"No installed app is named '{query.strip()}' in the Start menu.{hint}", "none"


def resolve_app(query, entries):
    entry, message, _ = _resolve(query, entries)
    return entry, message


class AppIndex:
    """The list, kept for a few minutes, and read again once when a name is not found (an app installed a
    moment ago). A refused or malformed name never causes a read."""

    def __init__(self, source, ttl=LIST_TTL, clock=time.monotonic):
        self._source, self._ttl, self._clock = source, ttl, clock
        self._entries, self._at = None, None

    def entries(self, refresh=False):
        if refresh or self._at is None or self._clock() - self._at > self._ttl:
            self._entries, self._at = list(self._source()), self._clock()
            return self._entries, True
        return self._entries, False

    def find(self, query):
        entries, fresh = self.entries()
        entry, message, why = _resolve(query, entries)
        if why == "none" and not fresh:
            entries, _ = self.entries(refresh=True)
            entry, message, why = _resolve(query, entries)
        return entry, message


# ----------------------------------------------------------------------------- launching

def default_launcher(kind, target):
    """Hand one thing to the desktop. Raises if nothing could open it, so a failure is never reported as a success."""
    if kind == "app":
        open_target("shell:AppsFolder\\" + target)       # an identifier from the Start menu list, never a path we built
    elif kind == "folder":
        open_target(target)
    elif kind == "url":
        if IS_WINDOWS:
            import webbrowser
            if not webbrowser.open(target):              # webbrowser returns False, and does not raise, with no browser
                raise RuntimeError("no web browser available")
        else:
            open_target(target)
    else:
        raise ValueError(f"unknown launch kind {kind!r}")


# ----------------------------------------------------------------------------- the tools

_NAME = {"type": "string", "minLength": 1, "maxLength": 200}
_URL = {"type": "string", "minLength": 1, "maxLength": 4000}
_PATH = {"type": "string", "minLength": 1, "maxLength": 1024}


def _obj(**props):
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


def tools(workdir, launcher, index):
    def show(path):
        try:
            rel = os.path.relpath(path, workdir)
        except ValueError:
            return path
        return path if rel.startswith("..") else rel.replace(os.sep, "/")

    def find(name):
        try:
            return index.find(name)
        except AppListError as e:
            return None, str(e)

    def check_app(args):
        entry, message = find(args["name"])
        return None if entry else message

    def open_app(name):
        entry, message = find(name)
        if entry is None:
            raise RuntimeError(message)
        launcher("app", entry.appid)
        return f"Asked Windows to open {entry.name}. It cannot confirm that a window appeared."

    def open_url(url):
        launcher("url", url)
        return f"Asked the browser to open {url}. It cannot confirm that the page loaded."

    def check_folder(args):
        if not os.path.isdir(os.path.realpath(args["path"])):
            return f"open_path opens folders only, and '{show(args['path'])}' is a file or does not exist."
        return None

    def open_path(path):
        real = os.path.realpath(path)        # what the guard judged, not a path that could change underneath
        launcher("folder", real)
        return f"Asked the file explorer to open {show(path)}. It cannot confirm that a window appeared."

    return [
        Tool("open_app", "Open an installed app by the name the Start menu shows, for example Calculator.",
             _obj(name=_NAME), 2, open_app, check=check_app),
        Tool("open_url", "Open an http or https address in the default browser. To search the web, open a search address.",
             _obj(url=_URL), 2, open_url, check=lambda args: validate_url(args["url"])),
        Tool("open_path", "Open a folder in the file explorer. Opens folders only, never files.",
             _obj(path=_PATH), 0, open_path, paths={"path": "open"}, check=check_folder),
    ]


def register(registry, workdir, launcher=None, apps_source=None):
    index = AppIndex(apps_source or powershell_source)
    for t in tools(workdir, launcher or default_launcher, index):
        registry.register(t)
