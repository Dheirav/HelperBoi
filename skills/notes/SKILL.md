# notes

Create a Markdown note, or add a tag to one, inside the folders the user has granted.

| Tool | Tier | What it does |
|---|---|---|
| `create_note` | 1 | Make a new `.md` note, never replaces one, undoable |
| `add_tag` | 1 | Add a tag such as `#work` as a new last line of a note, undoable |

Requires: nothing. Reading a note, searching, renaming and deleting are the `files` skill.

Why two narrow tools when `write_file` exists: `create_note` can only make a file that is not there yet, and
`add_tag` can only add a line at the end, so neither can lose the text of an existing note. A change to the
middle of a note is `write_file` after `read_file`.

Names: a note is a `.md` file. A name Windows cannot create (`< > : " | ? *`, a trailing space or dot) is refused
with the reason, before anyone is asked.

Risk: both change files, so after a file or page has been read in the session they ask first. They do not read
anything back to the model. `add_tag` reads the note to see whether it already has the tag and returns only a
sentence.
