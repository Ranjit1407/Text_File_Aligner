"""Text correction engine.

Pipeline
--------
1. Clean    - strip trailing whitespace.
2. Header   - if the document starts with known field labels, pair stacked
              ``label`` / ``value`` lines (or parse inline ``label : value``).
3. Body     - classify every remaining line as a key/value run, table,
              heading, numbered list, sub-heading or text, collapsing irregular
              spacing inside text.
4. Position - re-centre / right-align stand-alone lines, normalise indentation.
5. Render   - align key/value separators per group and table columns.
6. Layout   - apply the learned blank-line rules.

Every output line records the input line(s) it came from, so validation and
the GUI can trace each change.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .patterns import (
    HEADING,
    INLINE_KV,
    LIST_START,
    collapse_ws,
    indent_width,
    leading_ws,
    norm_key,
    parse_kv,
    title_like,
    value_like,
)
from .profile import AlignmentProfile
from .tables import detect_table, render_table

BLANK, KV, HEADING_K, LIST, TEXT, PLAIN, TABLE = "blank", "kv", "heading", "list", "text", "plain", "table"
LONG_LINE = 80

CATEGORY_LABELS = {
    "stacked-kv": "Label/value pairs merged onto one aligned line",
    "kv-alignment": "Key/value separators re-aligned",
    "heading": "Section headings normalised",
    "list-split": "Inline numbered items moved onto their own lines",
    "table": "Table rows re-aligned",
    "spacing": "Irregular spaces/tabs between words collapsed",
    "trailing-ws": "Trailing whitespace removed",
    "indentation": "Indentation normalised",
    "alignment": "Centred / right-aligned lines re-positioned",
    "blank-lines": "Blank lines inserted or removed",
}


@dataclass
class OutLine:
    text: str
    kind: str
    sources: tuple[int, ...] = ()  # 0-based indices of the input lines this line came from
    inserted: bool = False


@dataclass
class Change:
    category: str
    lines: tuple[int, ...]  # 0-based input line indices
    detail: str

    def location(self) -> str:
        if not self.lines:
            return "-"
        nums = sorted({i + 1 for i in self.lines})
        if len(nums) == 1:
            return f"line {nums[0]}"
        if nums == list(range(nums[0], nums[-1] + 1)):
            return f"lines {nums[0]}-{nums[-1]}"
        return "lines " + ",".join(map(str, nums))


@dataclass
class CorrectionResult:
    original: list[str]
    lines: list[OutLine]
    changes: list[Change]
    profile: AlignmentProfile

    @property
    def corrected_lines(self) -> list[str]:
        return [o.text for o in self.lines]

    @property
    def changed(self) -> bool:
        return self.corrected_lines != self.original

    def counts(self) -> Counter:
        return Counter(c.category for c in self.changes)


@dataclass
class _Node:
    kind: str
    sources: tuple[int, ...]
    content: str = ""
    indent_ws: str = ""
    label: str = ""
    sep: str = ""
    value: str = ""
    group: int = -1
    cells: list[str] = field(default_factory=list)
    explicit: bool = False  # heading already had a colon
    blank_before: bool | None = None
    fixed_indent: bool = False
    noted: bool = False  # a change was already recorded for this node
    text: str = ""


def split_numbered(text: str) -> list[str] | None:
    """Split ``"1. a 2. b 3. c"`` into items, following the numbering sequence.

    Only the *next* expected number is searched for, preceded by whitespace and
    followed by whitespace, so tokens like ``msg.204`` or ``1.0`` never split.
    """
    m = LIST_START.match(text)
    if not m:
        return None
    num, delim = int(m["num"]), m["delim"]
    pieces: list[str] = []
    piece_start = m.start("num")
    cursor = m.end()
    while True:
        rx = re.compile(r"(?<=\s)" + str(num + 1) + re.escape(delim) + r"(?=[ \t]+\S)")
        nxt = rx.search(text, cursor)
        if not nxt:
            break
        pieces.append(text[piece_start : nxt.start()].strip())
        piece_start, cursor, num = nxt.start(), nxt.end(), num + 1
    pieces.append(text[piece_start:].strip())
    return pieces if len(pieces) > 1 else None


class AlignmentEngine:
    def __init__(self, profile: AlignmentProfile | None = None):
        self.profile = profile or AlignmentProfile()

    # ================================================================ public
    def correct(self, lines: list[str]) -> CorrectionResult:
        original = list(lines)
        self._changes: list[Change] = []
        self._group_seq = 0
        self._tables: dict = {}
        clean = [self._strip_trailing(i, ln) for i, ln in enumerate(original)]

        nodes: list[_Node] = []
        zone_end, reason = self._header_zone_end(clean)
        if zone_end:
            nodes.extend(self._process_header(clean, zone_end, reason))
        nodes.extend(self._process_body(clean, zone_end))

        self._position_standalone_lines(nodes)
        self._normalise_indentation(nodes, original)
        self._render(nodes, original)
        out = self._layout(nodes)
        self._changes.sort(key=lambda c: (min(c.lines) if c.lines else -1, c.category))
        return CorrectionResult(original, out, self._changes, self.profile)

    # =============================================================== helpers
    def _note(self, category: str, lines: tuple[int, ...], detail: str) -> None:
        self._changes.append(Change(category, tuple(lines), detail))

    def _new_group(self) -> int:
        self._group_seq += 1
        return self._group_seq

    def _kv(self, line: str):
        return parse_kv(line, self.profile.key_set)

    def _strip_trailing(self, i: int, line: str) -> str:
        if not self.profile.strip_trailing_ws:
            return line
        s = line.rstrip()
        if s != line:
            n = len(line) - len(s)
            what = "whitespace-only line cleared" if not s else f"{n} trailing whitespace char(s) removed"
            self._note("trailing-ws", (i,), what)
        return s

    def _text_content(self, i: int, line: str) -> str:
        """Content of *line* without indentation, internal spacing collapsed."""
        raw = line.strip()
        if not self.profile.collapse_inner_spaces:
            return raw
        new = collapse_ws(raw)
        if new != raw:
            tabs = raw.count("\t")
            extra = len(raw) - len(new)
            msg = f"{extra} extra space(s) removed between words"
            if tabs:
                msg += f" ({tabs} tab(s) replaced by a space)"
            self._note("spacing", (i,), msg)
        return new

    def _heading_title(self, line: str) -> tuple[str, bool] | None:
        """Return (title, had_colon) when *line* is a section heading."""
        p = self.profile
        s = line.strip()
        if not s:
            return None
        kv = self._kv(line)
        if kv and kv.strong:
            return None
        m = HEADING.match(line)
        if m and title_like(m["title"]):
            return collapse_ws(m["title"]), True
        if p.is_known_heading(s):
            return collapse_ws(s).rstrip(":").rstrip(), False
        if (
            p.infer_headings
            and title_like(s)
            and len(s.split()) <= 5
            and not p.is_plain(s)
            and not value_like(s)
            and not p.is_known_key(s)
        ):
            return collapse_ws(s), False
        return None

    def _is_structural(self, line: str) -> bool:
        """True if *line* cannot be the value half of a stacked label/value pair."""
        s = line.strip()
        if not s or LIST_START.match(line) or len(s) > LONG_LINE:
            return True
        if self.profile.is_known_key(s) or self.profile.is_known_heading(s):
            return True
        kv = self._kv(line)
        return bool(kv and kv.strong)

    # ========================================================= header zone
    def _header_zone_end(self, clean: list[str]) -> tuple[int, str]:
        """Find where a leading block of (possibly stacked) fields ends.

        Only applies when the profile knows field labels and at least one of
        them occurs before the first heading / long paragraph.
        """
        p = self.profile
        if not p.known_keys:
            return 0, ""
        found = False
        for i, line in enumerate(clean):
            s = line.strip()
            if not s:
                continue
            kv = self._kv(line)
            if kv and kv.strong:
                found = found or kv.known
                continue
            if p.is_known_key(s):
                found = True
                continue
            head = HEADING.match(line)
            if p.is_known_heading(s) or (head and title_like(head["title"])):
                return (i, "heading") if found else (0, "")
            if LIST_START.match(line) or len(s) > LONG_LINE:
                return (i, "content") if found else (0, "")
        return (len(clean), "eof") if found else (0, "")

    def _kv_node(self, kv, sources: tuple[int, ...], group: int) -> _Node:
        sep = self.profile.kv_separator if self.profile.unify_separators else kv.sep
        return _Node(KV, sources, label=kv.label, sep=sep, value=kv.value, group=group, indent_ws=kv.indent)

    def _process_header(self, clean: list[str], end: int, reason: str) -> list[_Node]:
        p = self.profile
        group = self._new_group()
        nodes: list[_Node] = []
        items = [(i, ln) for i, ln in enumerate(clean[:end]) if ln.strip()]
        consumed = 0  # next input index not yet represented

        def flush_blanks(upto: int) -> None:
            nonlocal consumed
            for b in range(consumed, upto):
                if not clean[b].strip():
                    nodes.append(_Node(BLANK, (b,)))
            consumed = max(consumed, upto)

        k = 0
        while k < len(items):
            i, line = items[k]
            flush_blanks(i)
            kv = self._kv(line)
            if kv and kv.strong:
                nodes.append(self._kv_node(kv, (i,), group))
                consumed, k = i + 1, k + 1
                continue
            raw_label = collapse_ws(line)
            sep = p.kv_separator
            if raw_label[-1:] in (":", "="):
                sep = raw_label[-1]
                raw_label = raw_label[:-1].rstrip()
            if k + 1 < len(items) and not self._is_structural(items[k + 1][1]):
                j, nxt = items[k + 1]
                for b in range(i + 1, j):  # blank lines between label and value are dropped
                    self._note("blank-lines", (b,), "blank line between a label and its value removed")
                value = collapse_ws(nxt)
                nodes.append(_Node(KV, (i, j), label=raw_label, sep=sep, value=value, group=group,
                                   indent_ws=leading_ws(line), noted=True))
                self._note("stacked-kv", (i, j), f'"{raw_label}" and its value "{value}" joined on one line')
                consumed, k = j + 1, k + 2
                continue
            if k == len(items) - 1 and reason == "content" and title_like(line):
                nodes.append(self._heading_node(i, raw_label, False))
                consumed, k = i + 1, k + 1
                continue
            nodes.append(_Node(KV, (i,), label=raw_label, sep=sep, value="", group=group,
                               indent_ws=leading_ws(line), noted=True))
            self._note("stacked-kv", (i,), f'"{raw_label}" has no value; written as an empty aligned field')
            consumed, k = i + 1, k + 1
        flush_blanks(end)
        return nodes

    # ================================================================= body
    def _heading_node(self, i: int, title: str, explicit: bool, indent_ws: str = "") -> _Node:
        return _Node(HEADING_K, (i,), content=title, explicit=explicit, indent_ws=indent_ws,
                     blank_before=self.profile.heading_rule(title))

    def _process_body(self, clean: list[str], start: int) -> list[_Node]:
        p = self.profile
        nodes: list[_Node] = []
        n = len(clean)
        i = start
        while i < n:
            line = clean[i]
            s = line.strip()
            if not s:
                nodes.append(_Node(BLANK, (i,)))
                i += 1
                continue
            ws = leading_ws(line)

            # (a) known heading followed by inline content: "Description: text ..."
            if p.known_headings:
                m = INLINE_KV.match(line)
                if m and m["value"].strip() and p.is_known_heading(m["label"]) and not p.is_known_key(m["label"]):
                    title = collapse_ws(m["label"])
                    nodes.append(self._heading_node(i, title, True, ws))
                    nodes[-1].noted = True
                    nodes.append(_Node(TEXT, (i,), content=collapse_ws(m["value"]), indent_ws=ws, noted=True))
                    self._note("heading", (i,), f'content after heading "{title}" moved to the next line')
                    i += 1
                    continue

            # (b) run of inline key/value lines (blank lines allowed between them)
            run_end = self._kv_run(clean, i, nodes)
            if run_end:
                i = run_end
                continue

            # (c) stacked known field in the body: "Label" / "value"
            if (p.is_known_key(s) and not p.is_known_heading(s) and i + 1 < n
                    and not self._is_structural(clean[i + 1])):
                label = collapse_ws(s).rstrip(":=").rstrip()
                value = collapse_ws(clean[i + 1])
                nodes.append(_Node(KV, (i, i + 1), label=label, sep=p.kv_separator, value=value,
                                   group=self._new_group(), indent_ws=ws, noted=True))
                self._note("stacked-kv", (i, i + 1), f'"{label}" and its value "{value}" joined on one line')
                i += 2
                continue

            # (d) table
            block = detect_table(clean, i, p.tab_size)
            if block:
                g = self._new_group()
                for k, cells in zip(range(block.start, block.end), block.rows):
                    nodes.append(_Node(TABLE, (k,), cells=cells, group=g, indent_ws=block.indent))
                self._tables[g] = block
                i = block.end
                continue

            # (e) heading
            head = self._heading_title(line)
            if head:
                title, explicit = head
                nodes.append(self._heading_node(i, title, explicit, ws))
                i += 1
                continue

            # (f) numbered list (split inline items)
            if LIST_START.match(line):
                pieces = split_numbered(line[len(ws):]) if p.split_numbered_lists else None
                if pieces:
                    for piece in pieces:
                        nodes.append(_Node(LIST, (i,), content=collapse_ws(piece), indent_ws=ws, noted=True))
                    self._note("list-split", (i,), f"{len(pieces)} numbered items found on one line; one per line now")
                else:
                    nodes.append(_Node(LIST, (i,), content=self._text_content(i, line), indent_ws=ws))
                i += 1
                continue

            # (g) sub-heading / text
            kind = PLAIN if p.is_plain(s) else TEXT
            nodes.append(_Node(kind, (i,), content=self._text_content(i, line), indent_ws=ws))
            i += 1
        return nodes

    def _kv_run(self, clean: list[str], i: int, nodes: list[_Node]) -> int:
        """Collect consecutive key/value lines starting at *i*; return the end index or 0."""
        first = self._kv(clean[i])
        if not first:
            return 0
        run = [(i, first)]
        j = i + 1
        while j < len(clean):
            if not clean[j].strip():
                k = j
                while k < len(clean) and not clean[k].strip():
                    k += 1
                if k < len(clean) and (nxt := self._kv(clean[k])) and nxt.strong and first.strong:
                    run.extend((b, None) for b in range(j, k))
                    j = k
                    continue
                break
            kv = self._kv(clean[j])
            if not kv:
                break
            run.append((j, kv))
            j += 1
        real = [kv for _, kv in run if kv]
        if len(real) == 1 and not first.strong:
            return 0
        g = self._new_group()
        for idx, kv in run:
            nodes.append(_Node(BLANK, (idx,)) if kv is None else self._kv_node(kv, (idx,), g))
        return j

    # ============================================== positioning / indentation
    def _position_standalone_lines(self, nodes: list[_Node]) -> None:
        p = self.profile
        if not p.detect_centering:
            return
        ts = p.tab_size

        def width(nd: _Node) -> int:
            return indent_width(nd.indent_ws, ts) + len(nd.content)

        cands = []
        for k, nd in enumerate(nodes):
            if nd.kind not in (TEXT, PLAIN):
                continue
            ind = indent_width(nd.indent_ws, ts)
            if ind < 6 or len(nd.content) > 60:
                continue
            neighbours = (nodes[k - 1] if k else None, nodes[k + 1] if k + 1 < len(nodes) else None)
            if any(m is not None and m.kind != BLANK and indent_width(m.indent_ws, ts) == ind for m in neighbours):
                continue  # part of an indented block, not a stand-alone line
            cands.append(k)
        if not cands:
            return
        cand_set = set(cands)
        others = [width(nd) for k, nd in enumerate(nodes)
                  if k not in cand_set and nd.kind in (TEXT, PLAIN, LIST) and width(nd) <= 160]
        widest_cand = max(width(nodes[k]) for k in cands)
        page = p.page_width or (max(others) if others else 0)
        page = max(page, widest_cand) if page else max(80, widest_cand)
        tol = max(3, page // 10)
        for k in cands:
            nd = nodes[k]
            left = indent_width(nd.indent_ws, ts)
            right = page - left - len(nd.content)
            if right < 0:
                continue
            if abs(left - right) <= tol:
                new, how = (page - len(nd.content)) // 2, "centred"
            elif right <= 2 < left:
                new, how = page - len(nd.content), "right-aligned"
            else:
                continue
            nd.fixed_indent = True
            new_ws = " " * new
            if new_ws != nd.indent_ws:
                self._note("alignment", nd.sources, f"{how} within a {page}-column page (indent {left} -> {new})")
            nd.indent_ws = new_ws

    def _normalise_indentation(self, nodes: list[_Node], original: list[str]) -> None:
        p = self.profile
        ts = p.tab_size
        eligible = [nd for nd in nodes if nd.kind != BLANK and not nd.fixed_indent]
        widths = sorted({indent_width(nd.indent_ws, ts) for nd in eligible} - {0})
        if not widths:
            return
        clusters: list[list[int]] = []
        for w in widths:
            if clusters and w - clusters[-1][0] <= 1:
                clusters[-1].append(w)
            else:
                clusters.append([w])
        level = {w: n + 1 for n, c in enumerate(clusters) for w in c}
        if p.indent_learned:
            ch, unit = p.indent_char, p.indent_unit
        elif all(set(nd.indent_ws) <= {"\t"} for nd in eligible):
            ch, unit = "\t", 1
        else:
            first = Counter(indent_width(nd.indent_ws, ts) for nd in eligible
                            if indent_width(nd.indent_ws, ts) in clusters[0])
            ch, unit = " ", max(first.most_common(), key=lambda kv: (kv[1], kv[0]))[0]
        for nd in eligible:
            w = indent_width(nd.indent_ws, ts)
            new_ws = ch * (level[w] * unit) if w else ""
            if new_ws != nd.indent_ws:
                old = indent_width(nd.indent_ws, ts)
                for src in sorted(set(nd.sources))[:1]:
                    if leading_ws(original[src]) != new_ws:
                        tabs = " (tabs converted)" if "\t" in nd.indent_ws and ch != "\t" else ""
                        self._note("indentation", (src,), f"indent {old} -> {len(new_ws.expandtabs(ts))} columns{tabs}")
                nd.indent_ws = new_ws

    # ================================================================ render
    def _kv_column(self, members: list[_Node]) -> int:
        p, ts = self.profile, self.profile.tab_size
        cols = []
        for nd in members:
            c = indent_width(nd.indent_ws + nd.label, ts)
            if p.kv_pad_char == "\t":
                for _ in range(max(1, p.kv_min_gap)):
                    c = (c // ts + 1) * ts
            else:
                c += max(1, p.kv_min_gap)
            cols.append(c)
        return max(max(cols), p.kv_column)

    def _render_kv(self, nd: _Node, col: int) -> str:
        p, ts = self.profile, self.profile.tab_size
        prefix = nd.indent_ws + nd.label
        w = indent_width(prefix, ts)
        if p.kv_pad_char == "\t":
            pad = ""
            while w < col:
                w = (w // ts + 1) * ts
                pad += "\t"
            pad = pad or "\t"
        else:
            pad = " " * max(1, col - w)
        after = " " * p.kv_space_after if nd.value else ""
        return f"{prefix}{pad}{nd.sep}{after}{nd.value}"

    def _render(self, nodes: list[_Node], original: list[str]) -> None:
        p = self.profile
        kv_groups: dict[int, list[_Node]] = defaultdict(list)
        tbl_groups: dict[int, list[_Node]] = defaultdict(list)
        for nd in nodes:
            if nd.kind == KV:
                kv_groups[nd.group].append(nd)
            elif nd.kind == TABLE:
                tbl_groups[nd.group].append(nd)
            elif nd.kind == BLANK:
                nd.text = ""
            elif nd.kind == HEADING_K:
                suffix = p.heading_suffix or (":" if nd.explicit else "")
                nd.text = nd.indent_ws + nd.content + suffix
                src = nd.sources[0]
                if not nd.noted and nd.text != original[src]:
                    self._note("heading", (src,), f'"{original[src].strip()}" -> "{nd.text.strip()}"')
            else:
                nd.text = nd.indent_ws + nd.content

        for members in kv_groups.values():
            col = self._kv_column(members)
            for nd in members:
                nd.text = self._render_kv(nd, col)
                src = nd.sources[0]
                if not nd.noted and nd.text != original[src]:
                    self._note("kv-alignment", (src,), f"separator moved to column {col}")

        for g, members in tbl_groups.items():
            block = self._tables[g]
            block.rows = [nd.cells for nd in members]
            rendered = render_table(block, p.table_gap, p.table_numeric_right, members[0].indent_ws)
            for nd, text in zip(members, rendered):
                nd.text = text
            changed = [nd.sources[0] for nd in members if nd.text != original[nd.sources[0]]]
            if changed:
                self._note("table", tuple(changed), f"{len(members)}-row table, {len(block.rows[0])} columns aligned")

    # ================================================================ layout
    def _layout(self, nodes: list[_Node]) -> list[OutLine]:
        p = self.profile
        out: list[OutLine] = []

        def ensure_blank() -> None:
            if out and out[-1].kind != BLANK:
                out.append(OutLine("", BLANK, (), inserted=True))

        def remove_blanks() -> None:
            while out and out[-1].kind == BLANK:
                gone = out.pop()
                if gone.sources:
                    self._note("blank-lines", gone.sources, "blank line removed (reference layout has none here)")

        prev: _Node | None = None
        for nd in nodes:
            if nd.kind == BLANK:
                out.append(OutLine("", BLANK, nd.sources))
                continue
            if prev is not None:
                want: bool | None = None
                if nd.kind == HEADING_K:
                    want = nd.blank_before
                elif prev.kind == HEADING_K:
                    want = p.heading_blank_after
                if nd.kind == KV and prev.kind == KV and p.kv_blank_between is not None:
                    want = p.kv_blank_between if prev.group == nd.group else (want if want is not None else p.kv_blank_between)
                elif prev.kind == KV and nd.kind != KV and p.kv_blank_between and want is None:
                    want = True
                if want is True:
                    ensure_blank()
                elif want is False:
                    remove_blanks()
            out.append(OutLine(nd.text, nd.kind, nd.sources))
            prev = nd

        final: list[OutLine] = []
        run = 0
        for o in out:
            if o.kind == BLANK:
                run += 1
                if run > p.max_blank_run:
                    if o.sources:
                        self._note("blank-lines", o.sources, f"surplus blank line removed (max {p.max_blank_run} in a row)")
                    continue
            else:
                run = 0
            final.append(o)

        next_source: tuple[int, ...] = ()
        for o in reversed(final):  # single pass: location of each inserted blank = next real line
            if o.inserted:
                self._note("blank-lines", next_source, "blank line inserted before this line")
            elif o.sources:
                next_source = (o.sources[0],)
        return final


def correct_lines(lines: list[str], profile: AlignmentProfile | None = None) -> CorrectionResult:
    return AlignmentEngine(profile).correct(lines)


def correct_text(text: str, profile: AlignmentProfile | None = None) -> str:
    lines = re.split(r"\r\n|\r|\n", text)
    trailing = bool(lines) and lines[-1] == "" and len(lines) > 1
    if trailing:
        lines = lines[:-1]
    out = "\n".join(correct_lines(lines, profile).corrected_lines)
    return out + ("\n" if trailing else "")


__all__ = [
    "AlignmentEngine",
    "CATEGORY_LABELS",
    "Change",
    "CorrectionResult",
    "OutLine",
    "correct_lines",
    "correct_text",
    "split_numbered",
    "norm_key",
]
