"""difflib-based comparison: original vs corrected, and corrected vs the aligned reference."""
from __future__ import annotations

import difflib
from collections import Counter
from dataclasses import dataclass, field

from .patterns import HEADING, LIST_START, indent_width, parse_kv, title_like

MAX_DIFF_LINES = 50_000


def shape(line: str) -> str:
    """Structural signature of a line (content-independent)."""
    s = line.strip()
    if not s:
        return "BLANK"
    kv = parse_kv(line)
    if kv and kv.pad:
        return "FIELD"
    m = HEADING.match(line)
    if m and title_like(m["title"]):
        return "HEADING"
    if LIST_START.match(line):
        return "ITEM"
    return "TEXT"


def structural_similarity(a: list[str], b: list[str]) -> float:
    sa, sb = [shape(x) for x in a[:MAX_DIFF_LINES]], [shape(x) for x in b[:MAX_DIFF_LINES]]
    if not sa and not sb:
        return 1.0
    return difflib.SequenceMatcher(None, sa, sb, autojunk=False).ratio()


def _kv_columns(lines: list[str], tab_size: int) -> Counter:
    cols: Counter = Counter()
    for ln in lines:
        kv = parse_kv(ln)
        if kv and kv.pad:
            cols[indent_width(kv.indent + kv.label + kv.pad, tab_size)] += 1
    return cols


@dataclass
class ReferenceComparison:
    similarity_before: float
    similarity_after: float
    ref_kv_columns: list[int]
    out_kv_columns: list[int]
    identical_lines: list[str] = field(default_factory=list)
    shape_counts_ref: Counter = field(default_factory=Counter)
    shape_counts_out: Counter = field(default_factory=Counter)

    def summary(self) -> str:
        rows = ["COMPARISON WITH ALIGNED REFERENCE (difflib)"]
        rows.append(f"  Structural similarity: before {self.similarity_before:.0%}  ->  after {self.similarity_after:.0%}")
        if self.ref_kv_columns:
            match = set(self.out_kv_columns) <= set(self.ref_kv_columns) and bool(self.out_kv_columns)
            rows.append(f"  Field separator column: reference {self.ref_kv_columns}, corrected {self.out_kv_columns}"
                        + ("  (match)" if match else ""))
        kinds = ("FIELD", "HEADING", "ITEM", "TEXT", "BLANK")
        rows.append("  Line types (reference / corrected): "
                    + ", ".join(f"{k.lower()} {self.shape_counts_ref[k]}/{self.shape_counts_out[k]}" for k in kinds))
        if self.identical_lines:
            rows.append(f"  {len(self.identical_lines)} line(s) are byte-identical to the reference, e.g.:")
            rows += [f"      {ln.expandtabs(8)!s}" for ln in self.identical_lines[:6]]
        return "\n".join(rows)


def compare_with_reference(original: list[str], corrected: list[str], reference: list[str],
                           tab_size: int = 8) -> ReferenceComparison:
    ref_set = {ln for ln in reference if ln.strip()}
    identical = [ln for ln in dict.fromkeys(corrected) if ln.strip() and ln in ref_set]
    return ReferenceComparison(
        similarity_before=structural_similarity(original, reference),
        similarity_after=structural_similarity(corrected, reference),
        ref_kv_columns=sorted(_kv_columns(reference, tab_size)),
        out_kv_columns=sorted(_kv_columns(corrected, tab_size)),
        identical_lines=identical,
        shape_counts_ref=Counter(shape(x) for x in reference),
        shape_counts_out=Counter(shape(x) for x in corrected),
    )


def visible_ws(line: str) -> str:
    return line.replace("\t", "→\t").replace(" ", "·") if line else line


def unified_diff(original: list[str], corrected: list[str], a_name: str = "original",
                 b_name: str = "corrected", show_ws: bool = True) -> str:
    if len(original) > MAX_DIFF_LINES or len(corrected) > MAX_DIFF_LINES:
        return f"(diff skipped: more than {MAX_DIFF_LINES:,} lines)"
    fa = [visible_ws(x) for x in original] if show_ws else original
    fb = [visible_ws(x) for x in corrected] if show_ws else corrected
    return "\n".join(difflib.unified_diff(fa, fb, a_name, b_name, lineterm="", n=2))
