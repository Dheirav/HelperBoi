"""Choose the one folder the assistant may work in, from the prompt, so a first run does not need a hand-edited config.

Why a typed command and not a tool: the grant is the boundary every file tool is checked against (modules/pathguard.py),
so it has to come from the person typing, never from the model. This module is reached only from main.py's own command
loop, and the agent loop has no tool that calls it.

The config file keeps every other key it had, and is replaced in one step, so a crash while writing cannot leave half
a config behind.
"""
import json
import os
import tempfile

from modules.platform_compat import to_linux_path

CONFIG = "config.json"


def _is_root(path):
    """A filesystem or drive root, which would grant the whole disk."""
    path = os.path.abspath(path)
    return os.path.dirname(path) == path


def check_folder(typed):
    """Return (ok, message, resolved). `resolved` is the path this OS can open, `message` says why when not ok."""
    text = (typed or "").strip().strip('"').strip("'")
    if not text:
        return False, "No folder given.", ""
    resolved = os.path.expanduser(to_linux_path(text))
    if not os.path.isdir(resolved):
        return False, f"There is no folder at {text}. Nothing was changed.", ""
    resolved = os.path.abspath(resolved)
    if _is_root(resolved):
        return False, "That is the top of a drive, which would let every file request reach the whole disk. Pick a folder inside it.", ""
    if os.path.normcase(resolved) == os.path.normcase(os.path.abspath(os.path.expanduser("~"))):
        return False, "That is your whole home folder, with keys and settings in it. Pick a folder inside it.", ""
    return True, "", resolved


def save_grant(typed, config_path=CONFIG):
    """Check the folder and, if it is acceptable, write it to config.json as `obsidian_vault_path`.
    Returns (ok, message, resolved). The path is stored as typed (with slashes forward), so one config still works from
    Windows and from WSL."""
    ok, message, resolved = check_folder(typed)
    if not ok:
        return False, message, ""
    data = {}
    if os.path.exists(config_path):
        try:
            with open(config_path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            # A config we cannot read is not ours to overwrite: it may hold profiles the person set up by hand.
            return False, f"{config_path} exists but could not be read ({e}). Fix or move it, then try again.", ""
    data["obsidian_vault_path"] = (typed or "").strip().strip('"').strip("'").replace("\\", "/")
    folder = os.path.dirname(os.path.abspath(config_path))
    fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, config_path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return True, f"Granted: {resolved}\nFile requests now work inside this folder and nowhere else.", resolved
