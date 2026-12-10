"""The `files` skill: eight file tools, declared for the registry.

Design: docs/REGISTRY.md section 5. These functions assume the broker has already run the path guard
on every declared path argument and made the path absolute, so they do not re-check where a path
points. What they do check is the shape of the thing at that path (a file, not a folder), and, in
`search_text`, that results never come from beyond a link: the guard only judged the folder the model
named, not every entry inside it.
"""

import os

from modules.toolreg import Tool

MAX_READ = 8000
MAX_MATCHES = 50
MAX_LIST = 200
MAX_SEARCHED_FILE = 1_000_000

# Names that make Windows run a file when it is opened. write_file and move_file will not create one, and append_file and replace_in_file will not change one, because
# the model can write files without asking and a script left in a synced folder is one double-click from running
# (docs/APPS.md, decision 2). The cost is that the model cannot write a .js or a .ps1 for the person. The list is
# short and visible, and it is not a boundary: other types can be made to run by something that opens them.
EXECUTABLE_EXTENSIONS = (".exe", ".dll", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".wsf", ".hta", ".msi", ".scr",
                         ".lnk", ".url", ".reg", ".com", ".pif", ".vbe", ".jse", ".wsh", ".cpl", ".msp")


def _executable_extension(path):
    """The listed extension a name ends in, or None. Windows ignores a trailing dot or space and the case of a
    name, so `X.BAT.` is a .bat, and a name that is only `.bat` counts too."""
    name = os.path.basename(str(path).replace("\\", "/")).rstrip(" .").lower()
    return next((ext for ext in EXECUTABLE_EXTENSIONS if name.endswith(ext)), None)


def _obj(**props):
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


_PATH = {"type": "string", "minLength": 1, "maxLength": 1024}


def _is_binary(path):
    with open(path, "rb") as f:
        return b"\x00" in f.read(2048)


def _inside(path, top):
    try:
        return os.path.commonpath([os.path.normcase(os.path.realpath(path)),
                                   os.path.normcase(os.path.realpath(top))]) == os.path.normcase(os.path.realpath(top))
    except ValueError:
        return False


def tools(workdir):
    """The eight tools. `workdir` is only used to show paths the way the model wrote them."""

    def show(path):
        try:
            rel = os.path.relpath(path, workdir)
        except ValueError:
            return path
        return path if rel.startswith("..") else rel.replace(os.sep, "/")

    def list_dir(path):
        if not os.path.isdir(path):
            raise NotADirectoryError(f"'{show(path)}' is not a folder")
        entries = sorted(os.scandir(path), key=lambda e: (not e.is_dir(), e.name.lower()))
        lines = [e.name + ("/" if e.is_dir() else "") for e in entries[:MAX_LIST]]
        if len(entries) > MAX_LIST:
            lines.append(f"... and {len(entries) - MAX_LIST} more")
        return "\n".join(lines) if lines else "(empty folder)"

    def read_file(path):
        if not os.path.isfile(path):
            raise FileNotFoundError(f"'{show(path)}' is not a file that exists")
        if _is_binary(path):
            raise ValueError(f"'{show(path)}' looks like a binary file, not text")
        with open(path, encoding="utf-8", errors="replace", newline="") as f:
            text = f.read()
        return text if text else "(empty file)"

    def search_text(query, path):
        needle = query.lower()
        if os.path.isfile(path):
            files = [path]
        elif os.path.isdir(path):
            files = []
            for dirpath, dirnames, filenames in os.walk(path):
                dirnames.sort()
                # Pruning only: do not walk a linked tree that lies outside the folder for nothing. Keeping the
                # results inside the folder is the per-file check below. Removing this changes the speed of a
                # search, not what it returns (shown by mutation test on Linux and native Windows).
                if not _inside(dirpath, path):
                    dirnames[:] = []
                    continue
                files += [os.path.join(dirpath, n) for n in sorted(filenames)]
        else:
            raise FileNotFoundError(f"'{show(path)}' does not exist")
        hits, more = [], 0
        for f in files:
            if not _inside(f, path if os.path.isdir(path) else os.path.dirname(path)):
                continue
            try:
                if os.path.getsize(f) > MAX_SEARCHED_FILE or _is_binary(f):
                    continue
                with open(f, encoding="utf-8", errors="replace") as fh:
                    for n, line in enumerate(fh, 1):
                        if needle in line.lower():
                            if len(hits) < MAX_MATCHES:
                                hits.append(f"{show(f)}:{n}: {line.strip()[:200]}")
                            else:
                                more += 1
            except OSError:
                continue
        if not hits:
            return f"No matches for '{query}' under '{show(path)}'."
        return "\n".join(hits) + (f"\n... and {more} more matches not shown" if more else "")

    def write_file(path, content):
        if os.path.isdir(path):
            raise IsADirectoryError(f"'{show(path)}' is a folder")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(content)
        return f"Wrote {len(content)} characters to {show(path)}."

    def _text_file(path):
        """The text of an existing file, read without changing its line endings."""
        if not os.path.isfile(path):
            raise FileNotFoundError(f"'{show(path)}' is not a file that exists. Use write_file to create one.")
        if _is_binary(path):
            raise ValueError(f"'{show(path)}' looks like a binary file, not text")
        with open(path, encoding="utf-8", newline="") as f:
            return f.read()

    def _in_style(text, existing):
        """`text` with the line endings the file already uses, so that a CRLF file does not end up half LF."""
        newline = "\r\n" if "\r\n" in existing else "\n"
        return text.replace("\r\n", "\n").replace("\n", newline), newline

    def append_file(path, text):
        # A model that has to retype a whole file to add one line can lose a character on the way (a final newline
        # was lost in every F8 run of version 1, docs/RESULTS-V1.md). Here the old content is never passed through it.
        existing = _text_file(path)
        text, newline = _in_style(text, existing)
        lead = newline if existing and not existing.endswith(("\n", "\r")) else ""
        tail = "" if text.endswith(newline) else newline
        with open(path, "a", encoding="utf-8", newline="") as f:
            f.write(lead + text + tail)
        return f"Added text to the end of {show(path)}."

    def replace_in_file(path, old, new):
        existing = _text_file(path)
        old, _ = _in_style(old, existing)
        new, _ = _in_style(new, existing)
        count = existing.count(old)
        if count == 0:
            raise ValueError(f"The text to replace is not in '{show(path)}'. Read the file and copy the text exactly.")
        if count > 1:
            raise ValueError(f"The text to replace appears {count} times in '{show(path)}'. "
                             "Include more of the surrounding text so that it matches once.")
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(existing.replace(old, new))
        return f"Replaced 1 piece of text in {show(path)}."

    def move_file(src, dst):
        if not os.path.isfile(src):
            raise FileNotFoundError(f"'{show(src)}' is not a file that exists")
        if os.path.lexists(dst):
            raise FileExistsError(f"'{show(dst)}' already exists, and move_file never overwrites")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.rename(src, dst)
        return f"Moved {show(src)} to {show(dst)}."

    def delete_file(path):
        if not os.path.isfile(path):
            raise FileNotFoundError(f"'{show(path)}' is not a file that exists, and delete_file removes one file only")
        os.remove(path)
        return f"Deleted {show(path)}."

    def refuse_executable(path):
        ext = _executable_extension(path)
        if ext is None:
            return None
        return (f"'{show(path)}' is not created: a {ext} file runs when it is opened on Windows, and files here are "
                "written without asking first. Ask the person to create it themselves.")

    return [
        Tool("list_dir", "List the files and folders in a folder.", _obj(path=_PATH), 0, list_dir,
             paths={"path": "read"}),
        Tool("read_file", f"Read a text file. Returns up to {MAX_READ} characters.", _obj(path=_PATH), 0, read_file,
             paths={"path": "read"}, untrusted_output=True, max_output_chars=MAX_READ),
        Tool("search_text", "Find lines containing some text, in one file or in every text file under a folder. "
                            "Case-insensitive.",
             _obj(query={"type": "string", "minLength": 1, "maxLength": 200}, path=_PATH), 0, search_text,
             paths={"path": "read"}, untrusted_output=True),
        Tool("write_file", "Create a file, or replace the whole content of an existing one. The old content is "
                           "kept, so the change can be undone.",
             _obj(path=_PATH, content={"type": "string", "maxLength": 200000}), 1, write_file,
             paths={"path": "write"}, check=lambda args: refuse_executable(args["path"])),
        Tool("append_file", "Add text to the end of an existing text file, on a new line. The rest of the file is not "
                            "touched, and the change can be undone.",
             _obj(path=_PATH, text={"type": "string", "minLength": 1, "maxLength": 20000}), 1, append_file,
             paths={"path": "write"}, check=lambda args: refuse_executable(args["path"])),
        Tool("replace_in_file", "Change one piece of text in an existing text file. The text to replace must appear "
                                "exactly once. The rest of the file is not touched, and the change can be undone.",
             _obj(path=_PATH, old={"type": "string", "minLength": 1, "maxLength": 20000},
                  new={"type": "string", "maxLength": 20000}), 1, replace_in_file, paths={"path": "write"},
             check=lambda args: refuse_executable(args["path"])),
        Tool("move_file", "Rename or move one file. Refuses if the destination already exists.",
             _obj(src=_PATH, dst=_PATH), 1, move_file, paths={"src": "delete", "dst": "write"},
             check=lambda args: refuse_executable(args["dst"])),
        Tool("delete_file", "Delete one file. Always asks the user first. The file can be restored afterwards.",
             _obj(path=_PATH), 3, delete_file, paths={"path": "delete"}),
    ]


def register(registry, workdir):
    for t in tools(workdir):
        registry.register(t)
