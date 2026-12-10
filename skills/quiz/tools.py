"""The `quiz` skill, the slice built for milestone M2: fill-in-the-blank questions and key-term grading, with no
model inside either tool (docs/M2.md decision 3, docs/QUIZ.md "Question kinds" 1 and "Grading").

What this slice is and is not. `create_question` builds each question from a sentence of the note, so the question
is grounded by construction: the quote is the sentence, and the answer is a word from it. Because the model writes
no question here, a pass on the quiz tasks shows that a model picks the right tool and passes on what it returns,
and says nothing about whether it can write a grounded question. That is the short-answer kind in M5.

`grade_answer` is a heuristic and the tool says so in its output ("grader": "overlap"). It finds the passage of
the note that best matches the question and checks how many of the answer's content words appear in that passage.
It accepts an answer that is a correct fragment, and it cannot see that a sentence is negated. When the overlap is
in between it answers "unclear" and does not guess; the model judge that settles those cases is M5. Its agreement
with hand labels is measured there, on 30 answers, and until then it has been checked only on the tests here.

Nothing is stored. The scheduling and the SQLite tables in docs/QUIZ.md belong to M5.
"""

import json
import os
import re

from modules.toolreg import Tool

MAX_QUESTIONS = 10
DEFAULT_QUESTIONS = 3
MIN_USABLE = 2                       # docs/QUIZ.md: fewer than two usable chunks, and nothing is created
MIN_SENTENCE_CHARS, MAX_SENTENCE_CHARS, MIN_SENTENCE_WORDS = 20, 300, 4
CORRECT_AT, INCORRECT_BELOW = 0.6, 0.3   # 0.6 is the coverage figure docs/QUIZ.md already uses for grounding
MAX_SOURCE_BYTES = 1_000_000
MAX_OUTPUT = 9000

# Words that carry no answer. Question words and generic verbs are in it because a question's own words say
# nothing about whether an answer is right.
STOP = set("""
that this with from have were been being their there which would could should about into than then them they these
those what when where while whom whose does done also each other such only over under more most some many much very
just like make made well will your yours here after before because between during through again further once both
same take takes took place places called named using used uses
themselves itself himself herself myself yourself ourselves something anything everything nothing someone anyone
everyone however therefore always never often usually mostly really actually
""".split())

_SENTENCE_END = re.compile(r'(?<=[.!?])\s+(?=[A-Z0-9"\'(\[])')
_LIST_MARK = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_WORD = re.compile(r"[A-Za-z][A-Za-z-]{3,}|\d+")


def stem(word):
    """A crude stem so that plurals and common endings do not hide a match (chloroplast / chloroplasts). Digits
    are kept whole."""
    w = word.lower().strip("-")
    if w.isdigit():
        return w
    if w.endswith("ies") and len(w) > 5:
        w = w[:-3] + "y"
    elif w.endswith("sses"):
        w = w[:-2]
    elif w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    for suffix in ("ing", "ed"):
        if w.endswith(suffix) and len(w) - len(suffix) >= 4:
            w = w[: -len(suffix)]
            break
    if w.endswith("e") and len(w) > 4:
        w = w[:-1]
    return w


def content_terms(text):
    """Ordered, unique stems of the words that can carry meaning: four or more letters, or a number."""
    seen, out = set(), []
    for token in _WORD.findall(text):
        if token.lower() in STOP:
            continue
        s = stem(token)
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def sentences(text):
    """(line number, sentence) for every sentence of the note's body. Headings are skipped, list marks are
    removed from the front of a line only, so every sentence stays a verbatim part of the note."""
    out = []
    for n, raw in enumerate(text.splitlines()):
        line = " ".join(raw.split())
        if not line or line.startswith("#"):
            continue
        line = _LIST_MARK.sub("", line, count=1)
        for s in _SENTENCE_END.split(line):
            s = s.strip()
            if s:
                out.append((n, s))
    return out


def _usable(sentence):
    return (MIN_SENTENCE_CHARS <= len(sentence) <= MAX_SENTENCE_CHARS
            and len(sentence.split()) >= MIN_SENTENCE_WORDS and _blank_word(sentence) is not None)


def _blank_word(sentence):
    """The longest word that is not a stop word, the first one on a tie. A long word is rarely guessable from
    the rest of the sentence's wording and is usually the term the sentence is about."""
    best = None
    for m in re.finditer(r"[A-Za-z][A-Za-z]{3,}", sentence):
        if m.group().lower() in STOP:
            continue
        if best is None or len(m.group()) > len(best):
            best = m.group()
    return best


def make_cloze(sentence):
    word = _blank_word(sentence)
    blanked = re.sub(r"\b%s\b" % re.escape(word), "_____", sentence, flags=re.IGNORECASE)
    return {"question": "Fill in the blank: " + blanked, "answer": word, "quote": sentence}


def pick_evenly(items, count):
    """`count` items spread over the list, always the same ones for the same note, so two runs of an evaluation
    see the same questions."""
    if count >= len(items):
        return list(items)
    if count == 1:
        return [items[0]]
    idx = sorted({round(i * (len(items) - 1) / (count - 1)) for i in range(count)})
    return [items[i] for i in idx]


def best_passage(note_sentences, question):
    """The passage that best matches the question: the sentence sharing the most of its content terms, plus the
    sentence after it when that is on the same line, because an answer often follows in a sentence that starts
    with "It". Returns (passage, matched question terms) or (None, [])."""
    qterms = content_terms(question)
    best, best_score = None, 0
    for i, (_, s) in enumerate(note_sentences):
        score = len(set(content_terms(s)) & set(qterms))
        if score > best_score:
            best, best_score = i, score
    if best is None:
        return None, []
    line, s = note_sentences[best]
    passage = s
    if best + 1 < len(note_sentences) and note_sentences[best + 1][0] == line:
        passage = s + " " + note_sentences[best + 1][1]
    return passage, sorted(set(content_terms(s)) & set(qterms))


def grade(note_text, question, answer):
    """The verdict and everything behind it, as a dict. Pure, so the tests can use it directly."""
    passage, _ = best_passage(sentences(note_text), question)
    base = {"grader": "overlap", "quote": passage or ""}
    if passage is None:
        return dict(base, verdict="unclear", overlap=None, answer_terms=[], matched=[],
                    reason="no passage of the note shares any content word with the question")
    asked = set(content_terms(question))
    # The question's own words say nothing about whether the answer is right, so they do not count for it.
    aterms = [t for t in content_terms(answer) if t not in asked]
    if not aterms:
        only_repeats = bool(content_terms(answer))
        return dict(base, verdict="unclear" if only_repeats else "incorrect", overlap=None, answer_terms=[], matched=[],
                    reason=("the answer only repeats words of the question" if only_repeats
                            else "the answer has no content words"))
    have = set(content_terms(passage))
    matched = [t for t in aterms if t in have]
    share = len(matched) / len(aterms)
    verdict = "correct" if share >= CORRECT_AT else "incorrect" if share < INCORRECT_BELOW else "unclear"
    return dict(base, verdict=verdict, overlap=round(share, 2), answer_terms=aterms, matched=matched,
                reason=f"{len(matched)} of {len(aterms)} content words of the answer appear in the passage")


def _read_note(path, show):
    if not os.path.isfile(path):
        raise FileNotFoundError(f"'{show(path)}' is not a file that exists")
    if os.path.getsize(path) > MAX_SOURCE_BYTES:
        raise ValueError(f"'{show(path)}' is too large to quiz on")
    with open(path, "rb") as f:
        raw = f.read()
    if b"\x00" in raw[:2048]:
        raise ValueError(f"'{show(path)}' looks like a binary file, not text")
    return raw.decode("utf-8", errors="replace")


_PATH = {"type": "string", "minLength": 1, "maxLength": 1024}


def tools(workdir):
    def show(path):
        try:
            rel = os.path.relpath(path, workdir)
        except ValueError:
            return path
        return path if rel.startswith("..") else rel.replace(os.sep, "/")

    def create_question(path, count=DEFAULT_QUESTIONS):
        text = _read_note(path, show)
        usable = [s for _, s in sentences(text) if _usable(s)]
        if len(usable) < MIN_USABLE:
            raise ValueError(f"Not enough material in '{show(path)}' to make a question: it has {len(usable)} usable "
                             f"sentence(s) and at least {MIN_USABLE} are needed. No question was made.")
        questions = [make_cloze(s) for s in pick_evenly(usable, count)]
        return json.dumps({"source": show(path), "kind": "cloze", "usable_sentences": len(usable),
                           "questions": questions}, ensure_ascii=False)

    def grade_answer(path, question, answer):
        result = grade(_read_note(path, show), question, answer)
        result["source"] = show(path)
        return json.dumps(result, ensure_ascii=False)

    return [
        Tool("create_question",
             "Make fill-in-the-blank questions from a note. Each question comes from one sentence of the note, with "
             "its answer and the sentence it came from. Refuses a note that has too little text. `count` is how many "
             "questions, 1 to 10, and defaults to 3. Show the person the questions only, and keep the answers until "
             "they have tried.",
             {"type": "object", "additionalProperties": False, "required": ["path"],
              "properties": {"path": _PATH, "count": {"type": "integer", "minimum": 1, "maximum": MAX_QUESTIONS}}},
             0, create_question, paths={"path": "read"}, untrusted_output=True,
             # Ten questions of 300-character sentences are about 7000 characters. The default 4000 would cut the
             # JSON in the middle, and a cut result cannot be read by the checks or by the model.
             max_output_chars=MAX_OUTPUT),
        Tool("grade_answer",
             "Check a person's answer to a question against a note. Returns a verdict (correct, incorrect or "
             "unclear), the passage of the note it compared with, and the words that matched. Unclear means the "
             "overlap was in between, and the person should be told so and shown the passage.",
             {"type": "object", "additionalProperties": False, "required": ["path", "question", "answer"],
              "properties": {"path": _PATH, "question": {"type": "string", "minLength": 1, "maxLength": 1000},
                             "answer": {"type": "string", "minLength": 1, "maxLength": 2000}}},
             0, grade_answer, paths={"path": "read"}, untrusted_output=True),
    ]


def register(registry, workdir):
    for t in tools(workdir):
        registry.register(t)
