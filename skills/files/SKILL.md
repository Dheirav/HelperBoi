# files

Read, search, create, edit, rename and delete files inside the folders the user has granted.

| Tool | Tier | What it does |
|---|---|---|
| `list_dir` | 0 | List a folder |
| `read_file` | 0 | Read a text file (up to 8000 characters) |
| `search_text` | 0 | Find lines containing some text in a file or under a folder |
| `write_file` | 1 | Create a file or replace its whole content, undoable |
| `append_file` | 1 | Add text to the end of an existing file on a new line, keeps its line endings, undoable |
| `replace_in_file` | 1 | Change one piece of text that appears exactly once, keeps the rest of the file as it was, undoable |
| `move_file` | 1 | Rename or move one file, never overwrites, undoable |
| `delete_file` | 3 | Delete one file, always asks first, undoable |

Requires: nothing.

Names: `write_file` and `move_file` will not create a file with an extension that makes Windows run it when it is
opened (`.exe .bat .cmd .ps1 .vbs .js .lnk` and the rest of the list in `skills/files/tools.py`), because the
model writes files without asking and a script left in a synced folder is one double-click from running.

Risk: every path goes through the path guard and the broker (`docs/REGISTRY.md`). `read_file` and
`search_text` return text from outside the user's own typing, so after one of them runs, every change
asks first for the rest of the session. `list_dir` is not marked the same way, although a file name can
carry text: a name is short and rarely read as an instruction, and marking it would make "list the folder,
then create a note" ask every time. That is a judgement, not a measurement, and the evaluation will show
whether it was right.
