"""
Where a request typed or spoken at the CLI goes, when it is not one of the command loop's own words.

Why this exists: the CLI used to put a keyword rule and then a second model in front of everything. The agent,
which is the thing the evaluation measures, was reached only by sentences with words such as "and then", so
none of the evaluation's 28 prompts got to it. Now the agent is the default, and anything that does not go to
it has to be asked for by name. Guessing from a word in the middle of a sentence is what broke it, so every
rule here looks at how the request starts, or at the whole of it.
"""

import re
from dataclasses import dataclass, field

from modules.intent_classifier import detect_in_app_action

# Words that are a command only when they are the whole request. The text loop handles most of them itself,
# and they are here too because voice mode has no text loop.
COMMAND_WORDS = {
    "prefs": "prefs", "pref": "prefs",
    "history": "history", "hist": "history",
    "model": "models", "models": "models",
    "status": "status", "sys": "status", "system": "status", "stats": "status",
    "backup": "backup",
}

# The apps `handle_in_app_action` can deep-link into. "folder" and "code" are left out although it accepts them,
# because "search for TODO in code" and "find the report in folder" are requests about files.
IN_APP = {"whatsapp", "telegram", "spotify", "obsidian", "youtube", "yt", "maps", "discord", "notion"}
_IN_APP_VERBS = {"open", "send", "play", "call", "message", "chat", "search", "find", "go", "navigate",
                 "text", "ping", "dm", "start", "launch"}
_POLITE = re.compile(r"^(?:(?:please|can you|could you|hey)[\s,]+)+", re.I)


@dataclass(frozen=True)
class Route:
    kind: str                                    # a command word's name, in_app, skill, ..., or "agent"
    text: str = ""                               # as typed: names and note text keep their capitals
    params: dict = field(default_factory=dict)


def route(line, skills=()):
    """`skills` are the names of user skills that can be run (a folder with a tool.py)."""
    text = str(line or "").strip()
    words = text.split()
    if not words:
        return Route("empty")
    first = words[0].lower()

    if len(words) == 1 and first in COMMAND_WORDS:
        return Route(COMMAND_WORDS[first], text)
    if first == "create_skill" and len(words) > 1:
        return Route("create_skill", text)
    if first == "import_contacts" and len(words) > 1:
        return Route("import_contacts", text, {"file_path": text.split(None, 1)[1]})
    if len(words) > 2 and first == "import" and words[1].lower() == "contacts":
        return Route("import_contacts", text, {"file_path": text.split(None, 2)[2]})
    if first == "skill" and len(words) > 1 and words[1] in skills:
        rest = text.split(None, 2)
        return Route("skill", text, {"name": words[1], "input_text": rest[2] if len(rest) > 2 else ""})

    request = _POLITE.sub("", text)
    if request and request.split()[0].lower() in _IN_APP_VERBS:
        found = detect_in_app_action(request)
        if found and found["params"]["app_name"] in IN_APP:
            return Route("in_app", text, dict(found["params"]))

    return Route("agent", text)
