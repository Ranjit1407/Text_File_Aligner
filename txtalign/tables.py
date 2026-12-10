"""Detection and re-alignment of plain-text tables (whitespace or pipe separated)."""
from __future__ import annotations

from dataclasses import dataclass

from .patterns import LIST_START, NUMERIC, TABLE_GAP, collapse_ws, indent_width, leading_ws

MAX_CELL_LEN = 40
MAX_CELL_WORDS = 4
MAX_PIPE_CELL_LEN = 80


@dataclass
class TableBlock:
    start: int  # first line index
    end: int  # exclusive
    rows: list[list[str]]
    style: str  # "ws" | "pipe"
    indent: str
    outer: tuple[bool, bool] = (False, False)  # pipe tables: leading / trailing '|'


def _cells_ok(cells: list[str]) -> bool:
    return all(c and len(c) <= MAX_CELL_LEN and len(c.split()) <= MAX_CELL_WORDS for c in cells)


def _pipe_cells(line: str) -> tuple[list[str], bool, bool]:
    t = line.strip()
    left = t.startswith("|")
    right = t.endswith("|") and len(t) > 1
    if left:
        t = t[1:]
    if right:
        t = t[:-1]
    return [collapse_ws(c) for c in t.split("|")], left, right


def _min_indent(lines: list[str], start: int, end: int, tab_size: int) -> str:
    return min((leading_ws(lines[k]) for k in range(start, end)), key=lambda w: indent_width(w, tab_size))


def _detect_pipe(lines: list[str], i: int, tab_size: int) -> TableBlock | None:
    head, left, right = _pipe_cells(lines[i])
    n = len(head)
    if n < 2:
        return None
    rows = [head]
    j = i + 1
    while j < len(lines):
        t = lines[j].strip()
        if not t or "|" not in t:
            break
        cells, _l, _r = _pipe_cells(lines[j])
        if len(cells) != n or any(len(c) > MAX_PIPE_CELL_LEN for c in cells):
            break
        rows.append(cells)
        j += 1
    if len(rows) < 2:
        return None
    return TableBlock(i, j, rows, "pipe", _min_indent(lines, i, j, tab_size), (left, right))


def detect_table(lines: list[str], i: int, tab_size: int = 8) -> TableBlock | None:
    """Return the table starting at line *i*, or ``None``.

    A whitespace table is >= 2 consecutive lines (>= 3 for two-column tables)
    that split into the same number of short cells on runs of 2+ spaces or
    tabs.  A row whose gaps collapsed to single spaces is accepted when its
    plain word count equals the column count (that is exactly the kind of
    row that needs re-alignment).
    """
    first = lines[i]
    s = first.strip()
    if not s or LIST_START.match(first):
        return None
    if s.count("|") >= 2:
        return _detect_pipe(lines, i, tab_size)
    head = TABLE_GAP.split(s)
    n = len(head)
    if n < 2 or not _cells_ok(head):
        return None
    rows = [head]
    j = i + 1
    while j < len(lines):
        t = lines[j].strip()
        if not t or "|" in t or LIST_START.match(lines[j]):
            break
        cells = TABLE_GAP.split(t)
        if len(cells) != n:
            words = t.split()
            if len(words) != n:
                break
            cells = words
        if not _cells_ok(cells):
            break
        rows.append(cells)
        j += 1
    if len(rows) < (2 if n >= 3 else 3):
        return None
    return TableBlock(i, j, rows, "ws", _min_indent(lines, i, j, tab_size))


def _numeric_columns(rows: list[list[str]], ncol: int) -> list[bool]:
    body = rows[1:]
    out = []
    for c in range(ncol):
        vals = [r[c] for r in body if r[c]]
        out.append(bool(vals) and all(NUMERIC.match(v) for v in vals))
    return out


def render_table(block: TableBlock, gap: int = 2, numeric_right: bool = False, indent: str | None = None) -> list[str]:
    indent = block.indent if indent is None else indent
    ncol = max(len(r) for r in block.rows)
    rows = [r + [""] * (ncol - len(r)) for r in block.rows]
    widths = [max(len(r[c]) for r in rows) for c in range(ncol)]
    numeric = _numeric_columns(rows, ncol) if numeric_right else [False] * ncol
    out: list[str] = []
    for r in rows:
        cells = [r[c].rjust(widths[c]) if numeric[c] else r[c] for c in range(ncol)]
        if block.style == "pipe":
            left, right = block.outer
            padded = [cells[c].ljust(widths[c]) if (right or c < ncol - 1) else cells[c] for c in range(ncol)]
            line = ("| " if left else "") + " | ".join(padded) + (" |" if right else "")
        else:
            line = "".join(
                cells[c].ljust(widths[c]) + " " * gap if c < ncol - 1 else cells[c] for c in range(ncol)
            )
        out.append((indent + line).rstrip())
    return out


def learn_table_style(lines: list[str], tab_size: int = 8) -> tuple[int, bool] | None:
    """Learn (column gap, numeric columns right-aligned?) from the first well-formed table."""
    i = 0
    while i < len(lines):
        block = detect_table(lines, i, tab_size)
        if not block or block.style != "ws":
            i += 1
            continue
        gaps: list[int] = []
        right_votes = left_votes = 0
        ends: dict[int, set[int]] = {}
        starts: dict[int, set[int]] = {}
        for k, cells in zip(range(block.start, block.end), block.rows):
            line = lines[k].expandtabs(tab_size)
            pos = 0
            positions = []
            for cell in cells:
                at = line.find(cell, pos)
                if at < 0:
                    break
                positions.append(at)
                pos = at + len(cell)
            if len(positions) != len(cells):
                continue
            for c in range(len(cells)):
                starts.setdefault(c, set()).add(positions[c])
                ends.setdefault(c, set()).add(positions[c] + len(cells[c]))
                if c + 1 < len(cells):
                    gaps.append(positions[c + 1] - (positions[c] + len(cells[c])))
        ncol = len(block.rows[0])
        for c, is_num in enumerate(_numeric_columns(block.rows, ncol)):
            if is_num:
                if len(ends.get(c, ())) == 1 and len(starts.get(c, ())) > 1:
                    right_votes += 1
                else:
                    left_votes += 1
        if gaps:
            return max(1, min(gaps)), right_votes > left_votes
        i = block.end
    return None
