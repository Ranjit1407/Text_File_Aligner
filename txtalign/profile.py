"""Alignment profile: the formatting rules, learned from an aligned reference file."""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .patterns import (
    HEADING,
    LIST_START,
    collapse_ws,
    digits_to_pattern,
    indent_width,
    leading_ws,
    norm_key,
    parse_kv,
    title_like,
)
from .tables import learn_table_style


@dataclass
class AlignmentProfile:
    """Formatting rules applied by the correction engine.

    ``None`` for a spacing rule means "no rule learned: keep the input's
    blank lines as they are".
    """

    source: str = "default"
    tab_size: int = 8

    # key / value fields
    kv_separator: str = ":"
    kv_pad_char: str = " "  # "\t" or " "
    kv_min_gap: int = 1  # minimum TABs (or spaces) between label and separator
    kv_column: int = 0  # learned separator column (used as a minimum)
    kv_space_after: int = 1  # spaces between separator and value
    kv_blank_between: bool | None = None
    known_keys: list[str] = field(default_factory=list)
    unify_separators: bool = False

    # section headings
    heading_suffix: str = ""  # "" = keep heading text as written
    heading_blank_before: bool | None = None
    heading_blank_after: bool | None = None
    known_headings: dict[str, bool] = field(default_factory=dict)  # heading title -> blank line before?
    infer_headings: bool = False
    plain_patterns: list[str] = field(default_factory=list)  # title-like lines that are NOT headings

    # lists / whitespace / indentation
    split_numbered_lists: bool = True
    collapse_inner_spaces: bool = True
    strip_trailing_ws: bool = True
    max_blank_run: int = 2
    indent_char: str = " "
    indent_unit: int = 4
    indent_learned: bool = False

    # tables
    table_gap: int = 2
    table_numeric_right: bool = False

    # centred / right-aligned stand-alone lines
    detect_centering: bool = True
    page_width: int = 0  # 0 = derive from the document

    notes: list[str] = field(default_factory=list)

    # ------------------------------------------------------------------ queries
    def _key_set(self) -> frozenset[str]:
        cache = self.__dict__.get("_keys_cache")
        if cache is None or cache[0] != tuple(self.known_keys):
            cache = (tuple(self.known_keys), frozenset(norm_key(k) for k in self.known_keys))
            self.__dict__["_keys_cache"] = cache
        return cache[1]

    @property
    def key_set(self) -> frozenset[str]:
        return self._key_set()

    def is_known_key(self, text: str) -> bool:
        return norm_key(text) in self._key_set()

    def _heading_map(self) -> dict[str, bool]:
        cache = self.__dict__.get("_heading_cache")
        if cache is None or cache[0] != tuple(self.known_headings.items()):
            cache = (tuple(self.known_headings.items()), {norm_key(k): v for k, v in self.known_headings.items()})
            self.__dict__["_heading_cache"] = cache
        return cache[1]

    def is_known_heading(self, text: str) -> bool:
        return norm_key(text) in self._heading_map()

    def heading_rule(self, title: str) -> bool | None:
        return self._heading_map().get(norm_key(title), self.heading_blank_before)

    def is_plain(self, text: str) -> bool:
        cache = self.__dict__.get("_plain_cache")
        if cache is None or cache[0] != tuple(self.plain_patterns):
            cache = (tuple(self.plain_patterns), [re.compile(p) for p in self.plain_patterns])
            self.__dict__["_plain_cache"] = cache
        t = collapse_ws(text)
        return any(rx.fullmatch(t) for rx in cache[1])

    # ------------------------------------------------------------- persistence
    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "AlignmentProfile":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in names})

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "AlignmentProfile":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    # ---------------------------------------------------------------- display
    def describe(self) -> str:
        def yn(v: bool | None) -> str:
            return "keep input" if v is None else ("yes" if v else "no")

        pad = "TAB characters" if self.kv_pad_char == "\t" else "spaces"
        col = f"column {self.kv_column}" if self.kv_column else "first free position after the longest label"
        heads = ", ".join(
            f"{h} ({'blank before' if b else 'no blank before'})" for h, b in self.known_headings.items()
        )
        rows = [
            ("Rules", self.source),
            ("Tab size", str(self.tab_size)),
            ("Field separator", f"'{self.kv_separator}' aligned at {col}, padded with {pad}"),
            ("Spaces after separator", str(self.kv_space_after)),
            ("Blank line between fields", yn(self.kv_blank_between)),
            (f"Known field labels ({len(self.known_keys)})", ", ".join(self.known_keys) or "-"),
            ("Heading style", f"'Title{self.heading_suffix}' on its own line" if self.heading_suffix else "keep as written"),
            ("Blank line before heading", yn(self.heading_blank_before)),
            ("Blank line after heading", yn(self.heading_blank_after)),
            (f"Known headings ({len(self.known_headings)})", heads or "-"),
            ("Infer unknown headings", "yes" if self.infer_headings else "no"),
            ("Sub-heading patterns", ", ".join(_pretty(x) for x in self.plain_patterns) or "-"),
            ("Numbered lists", "one item per line" if self.split_numbered_lists else "keep as written"),
            ("Max consecutive blank lines", str(self.max_blank_run)),
            ("Indentation", f"{self.indent_unit} x {'TAB' if self.indent_char == chr(9) else 'space'} per level"
             + ("" if self.indent_learned else " (input's own unit kept)")),
            ("Table column gap", f"{self.table_gap} spaces, numbers {'right' if self.table_numeric_right else 'left'}-aligned"),
        ]
        width = max(len(k) for k, _ in rows) + 2
        lines = ["ALIGNMENT PROFILE"] + [f"  {k.ljust(width, '.')} {v}" for k, v in rows]
        if self.notes:
            lines.append("  Observations:")
            lines += [f"    - {n}" for n in self.notes]
        return "\n".join(lines)


def _pretty(pattern: str) -> str:
    return pattern.replace(r"\d+", "<n>").replace("\\", "")


def _majority(values: list[bool]) -> bool | None:
    if not values:
        return None
    return sum(values) * 2 >= len(values)


def learn_profile(lines: list[str], source: str = "reference") -> AlignmentProfile:
    """Derive an :class:`AlignmentProfile` from correctly aligned text."""
    p = AlignmentProfile(source=source, max_blank_run=1)
    n = len(lines)
    blank = [not ln.strip() for ln in lines]
    notes: list[str] = []

    # ---------------------------------------------------------- key / value
    kv_hits = [(i, k) for i, ln in enumerate(lines) if (k := parse_kv(ln)) and k.pad]
    if kv_hits:
        p.kv_separator = Counter(k.sep for _, k in kv_hits).most_common(1)[0][0]
        tab_padded = [k for _, k in kv_hits if "\t" in k.pad]
        if len(tab_padded) * 2 >= len(kv_hits):
            p.kv_pad_char = "\t"
            best: tuple[int, int] | None = None
            for ts in (8, 4, 2):
                distinct = len({indent_width(k.indent + k.label + k.pad, ts) for _, k in kv_hits})
                if best is None or distinct < best[0]:
                    best = (distinct, ts)
            p.tab_size = best[1]
            p.kv_min_gap = max(1, min(k.pad.count("\t") for k in tab_padded))
        else:
            p.kv_pad_char = " "
            p.kv_min_gap = max(1, min(len(k.pad) for _, k in kv_hits))
        cols = Counter(indent_width(k.indent + k.label + k.pad, p.tab_size) for _, k in kv_hits)
        p.kv_column = cols.most_common(1)[0][0]
        after = [len(k.after.expandtabs(p.tab_size)) for _, k in kv_hits if k.value]
        p.kv_space_after = Counter(after).most_common(1)[0][0] if after else 0
        gaps = []
        for (i, _), (j, _) in zip(kv_hits, kv_hits[1:]):
            if all(blank[i + 1 : j]):
                gaps.append(j - i - 1)
        if gaps:
            p.kv_blank_between = sum(g >= 1 for g in gaps) * 2 >= len(gaps)
        p.known_keys = list(dict.fromkeys(k.label for _, k in kv_hits))
        notes.append(
            f"{len(kv_hits)} key/value lines; separator '{p.kv_separator}' at column {p.kv_column} "
            f"(tab size {p.tab_size}); {'TAB' if p.kv_pad_char == chr(9) else 'space'} padding."
        )

    kv_lines = {i for i, _ in kv_hits}

    # ------------------------------------------------------------- headings
    headings: list[tuple[int, str]] = []
    for i, ln in enumerate(lines):
        if i in kv_lines:
            continue
        m = HEADING.match(ln)
        if m and title_like(m["title"]):
            headings.append((i, collapse_ws(m["title"])))
    if headings:
        p.heading_suffix = ":"
        before, after = [], []
        for i, title in headings:
            b = i == 0 or blank[i - 1]
            p.known_headings[title] = b
            before.append(b)
            if i + 1 < n:
                after.append(blank[i + 1])
        p.heading_blank_before = _majority(before)
        p.heading_blank_after = _majority(after)
        p.infer_headings = True
        notes.append(f"{len(headings)} section headings written as 'Title:' on their own line.")

    heading_lines = {i for i, _ in headings}

    # ------------------------------------------------- plain sub-headings
    for i, ln in enumerate(lines):
        if i in kv_lines or i in heading_lines or blank[i] or LIST_START.match(ln):
            continue
        if title_like(ln) and not ln.rstrip().endswith(":"):
            pat = digits_to_pattern(ln)
            if pat not in p.plain_patterns:
                p.plain_patterns.append(pat)
    if p.plain_patterns:
        notes.append("Sub-heading lines kept without a colon: " + ", ".join(_pretty(x) for x in p.plain_patterns))

    # ---------------------------------------------------------------- lists
    numbered = [(i, int(m["num"])) for i, ln in enumerate(lines) if (m := LIST_START.match(ln))]
    separate = sum(1 for (i, a), (j, b) in zip(numbered, numbered[1:]) if b == a + 1 and j > i)
    inline = 0
    for i, num in numbered:
        if re.search(rf"\s{num + 1}[.)]\s", lines[i]):
            inline += 1
    if numbered:
        p.split_numbered_lists = separate >= inline
        notes.append(f"{len(numbered)} numbered items, {separate} already on their own line"
                     + (f", {inline} line(s) still holding a second item" if inline else "") + ".")

    # ---------------------------------------------------------- blank runs
    run = best_run = 0
    for b in blank:
        run = run + 1 if b else 0
        best_run = max(best_run, run)
    p.max_blank_run = max(1, best_run)

    trailing = sum(1 for ln in lines if ln.strip() and ln != ln.rstrip())
    if trailing:
        notes.append(f"{trailing} line(s) in the reference end with stray spaces; treated as insignificant and removed.")

    # ---------------------------------------------------------- indentation
    indents = [leading_ws(ln) for i, ln in enumerate(lines) if not blank[i] and i not in kv_lines and leading_ws(ln)]
    if indents:
        p.indent_learned = True
        if any(w.startswith("\t") for w in indents):
            p.indent_char, p.indent_unit = "\t", 1
        else:
            from math import gcd

            widths = [len(w) for w in indents]
            g = 0
            for w in widths:
                g = gcd(g, w)
            p.indent_char, p.indent_unit = " ", g if g >= 2 else min(widths)

    # --------------------------------------------------------------- tables
    style = learn_table_style(lines, p.tab_size)
    if style:
        p.table_gap, p.table_numeric_right = style
        notes.append(f"Table columns separated by {p.table_gap} spaces.")

    p.notes = notes
    return p
