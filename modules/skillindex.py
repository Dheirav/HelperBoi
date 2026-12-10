"""The skill index: one line per skill, read from the skills' own SKILL.md files.

Why this exists as its own module: three things need the same short description of a skill. The router embeds it
(condition C and, later, the CLI), condition B shows it to the model inside `use_skill`, and the tests compare it
with what is really registered. Reading it from SKILL.md keeps one source, so the text a router matches cannot
drift from the text a person reads. The rules below are strict on purpose, because a router matches on whatever
words are here: a blurb that carries a project note (a file path, a milestone name) would pull requests toward
that skill for the wrong reason. The M3 probe found exactly that for `quiz` (docs/M3.md section 8).

A SKILL.md starts with `# <name>`, then a paragraph whose FIRST SENTENCE is the blurb, then a table of tools:
`| `tool_name` | tier | what it does |`.
"""
import os
import re
from dataclasses import dataclass

SKILLS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "skills")
MAX_BLURB = 160          # characters: the index goes into the model's prompt in condition B, so it stays short

_TOOL_ROW = re.compile(r"^\|\s*`([a-z][a-z0-9_]*)`\s*\|", re.MULTILINE)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")


@dataclass(frozen=True)
class SkillInfo:
    name: str
    blurb: str
    tools: tuple


def _blurb(text, name):
    lines = text.splitlines()
    if not lines or lines[0].strip() != f"# {name}":
        raise ValueError(f"skill {name}: SKILL.md must start with '# {name}'")
    paragraph = []
    for line in lines[1:]:
        if line.strip() == "":
            if paragraph:
                break
            continue
        if line.lstrip().startswith(("|", "#")):
            break
        paragraph.append(line.strip())
    if not paragraph:
        raise ValueError(f"skill {name}: no description paragraph after the title")
    blurb = _SENTENCE_END.split(" ".join(paragraph), maxsplit=1)[0].strip()
    if "`" in blurb or "docs/" in blurb:
        raise ValueError(f"skill {name}: the first sentence mentions a file or a note about the project, "
                         f"which a router would match on: {blurb!r}")
    if len(blurb) > MAX_BLURB:
        raise ValueError(f"skill {name}: the first sentence is {len(blurb)} characters, over {MAX_BLURB}")
    return blurb


def read_skill(path, name):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    tools = tuple(_TOOL_ROW.findall(text))
    if not tools:
        raise ValueError(f"skill {name}: no tool rows found in the table")
    if len(set(tools)) != len(tools):
        raise ValueError(f"skill {name}: a tool is listed twice")
    return SkillInfo(name=name, blurb=_blurb(text, name), tools=tools)


def load_index(root=SKILLS_DIR):
    """name -> SkillInfo, in name order so the same index always gives the same prompt text."""
    index = {}
    for name in sorted(os.listdir(root)):
        path = os.path.join(root, name, "SKILL.md")
        if os.path.isfile(path):
            index[name] = read_skill(path, name)
    if not index:
        raise ValueError(f"no skills found under {root}")
    return index


def router_text(info):
    """What the router embeds for a skill: the blurb and the tool names (docs/M3.md section 4, decision 1)."""
    return f"{info.blurb} Tools: {', '.join(info.tools)}."
