"""Shared regular expressions and small text predicates.

Everything in here is deliberately generic: nothing refers to the sample
files.  Document-specific knowledge (field names, headings, ...) is *learned*
into an :class:`~txtalign.profile.AlignmentProfile` instead.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# "1. text", "12) text" – a numbered list marker at the start of a line.
LIST_START = re.compile(r"^(?P<indent>[ \t]*)(?P<num>\d{1,3})(?P<delim>[.)])[ \t]+(?=\S)")

# "Label <pad> : <after> value" – an inline key/value line.
INLINE_KV = re.compile(
    r"^(?P<indent>[ \t]*)"
    r"(?P<label>[^\W\d_][^\t:=|]{0,58}?)"
    r"(?P<pad>[ \t]*)"
    r"(?P<sep>[:=])"
    r"(?P<after>[ \t]*)"
    r"(?P<value>.*?)[ \t]*$"
)

# "Title:" alone on a line (an explicit section heading).
HEADING = re.compile(r"^(?P<indent>[ \t]*)(?P<title>\S.*?)[ \t]*:[ \t]*$")

# Gap between columns of a whitespace-separated table.
TABLE_GAP = re.compile(r"\t+| {2,}")

# Any run of horizontal whitespace.
INNER_WS = re.compile(r"[ \t\f\v]+")

NUMERIC = re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?$")

PLACEHOLDERS = {
    "na", "n/a", "nil", "none", "null", "tbd", "tba", "-", "--",
    "yes", "no", "true", "false", "pass", "fail", "passed", "failed", "ok",
}

KV_SEPARATORS = (":", "=")


def collapse_ws(text: str) -> str:
    """Strip *text* and collapse every internal whitespace run to one space."""
    return INNER_WS.sub(" ", text.strip())


def leading_ws(line: str) -> str:
    return line[: len(line) - len(line.lstrip(" \t"))]


def indent_width(ws: str, tab_size: int) -> int:
    return len(ws.expandtabs(tab_size))


def norm_key(text: str) -> str:
    """Normalised form used to compare labels / headings."""
    return collapse_ws(text).rstrip(":= ").casefold()


def title_like(text: str, max_words: int = 7) -> bool:
    """Short, capitalised line without sentence punctuation (a label/heading candidate)."""
    t = collapse_ws(text)
    if t.endswith(":"):
        t = t[:-1].rstrip()
    if not t or len(t) > 60:
        return False
    if t[-1] in ".,;!?":
        return False
    if not (t[0].isalpha() and t[0].isupper()):
        return False
    if len(t.split()) > max_words:
        return False
    return not LIST_START.match(t)


def value_like(text: str) -> bool:
    """Short token that looks like a *value* (code, number, placeholder) rather than a title."""
    t = collapse_ws(text)
    if not t:
        return False
    if t.casefold() in PLACEHOLDERS:
        return True
    if len(t.split()) > 3:
        return False
    if any(c.isdigit() for c in t):
        return True
    if re.search(r"[._/\\@#]", t):
        return True
    letters = [c for c in t if c.isalpha()]
    return bool(letters) and len(letters) <= 6 and all(c.isupper() for c in letters)


def digits_to_pattern(text: str) -> str:
    """'Step 1' -> regex matching 'Step <any number>'."""
    return re.sub(r"\d+", lambda _m: r"\d+", re.escape(collapse_ws(text)))


@dataclass
class KVMatch:
    indent: str
    label: str
    pad: str
    sep: str
    after: str
    value: str
    known: bool
    strong: bool  # deliberate alignment (padding before the separator) or a known field


def parse_kv(line: str, known_keys: frozenset[str] = frozenset()) -> KVMatch | None:
    """Parse an inline ``label : value`` line, or return ``None``."""
    m = INLINE_KV.match(line)
    if not m:
        return None
    label = collapse_ws(m["label"])
    value = m["value"].strip()
    pad = m["pad"]
    if not label or len(label.split()) > 8:
        return None
    if value.startswith("//"):  # URL such as http://...
        return None
    sep_pos = m.start("sep")
    if not pad and not m["after"] and sep_pos > 0 and line[sep_pos - 1].isdigit() and value[:1].isdigit():
        return None  # a time such as 10:30
    known = norm_key(label) in known_keys
    deliberate_pad = "\t" in pad or len(pad) >= 2
    if not value and not (known or deliberate_pad):
        return None  # "Title:" / "Title :" is a heading, not a field
    strong = known or bool(pad)
    return KVMatch(m["indent"], label, pad, m["sep"], m["after"], collapse_ws(value), known, strong)
