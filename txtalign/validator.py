"""Post-correction validation: prove that only whitespace (and layout separators) changed."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .engine import BLANK, CorrectionResult

_WORD = re.compile(r"\w+")


@dataclass
class Check:
    name: str
    passed: bool
    detail: str


@dataclass
class ValidationResult:
    checks: list[Check] = field(default_factory=list)
    inserted_separators: int = 0
    substituted_separators: int = 0
    words_before: int = 0
    words_after: int = 0
    lines_before: int = 0
    lines_after: int = 0
    lines_unchanged: int = 0

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)

    def summary(self) -> str:
        head = "VALIDATION: PASSED" if self.passed else "VALIDATION: FAILED"
        rows = [head]
        for c in self.checks:
            rows.append(f"  [{'PASS' if c.passed else 'FAIL'}] {c.name}: {c.detail}")
        return "\n".join(rows)


def _common_prefix(a: str, i: int, b: str, j: int) -> int:
    """Length of the common prefix of a[i:] and b[j:] (block compare, then bisect)."""
    n, step = 0, 4096
    while True:
        ca, cb = a[i + n : i + n + step], b[j + n : j + n + step]
        if ca == cb:
            if len(ca) < step:
                return n + len(ca)
            n += step
            continue
        lo, hi = 0, min(len(ca), len(cb))
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if ca[:mid] == cb[:mid]:
                lo = mid
            else:
                hi = mid - 1
        return n + lo


def compare_content(original: list[str], corrected: list[str], allowed_insert: set[str],
                    substitutable: set[str] = frozenset()) -> tuple[bool, int, int, str]:
    """Compare the non-whitespace character streams.

    Returns (ok, inserted, substituted, message).  ``corrected`` may contain
    extra characters from *allowed_insert* (layout separators such as ':'),
    nothing else.
    """
    a = "".join("".join(ln.split()) for ln in original)
    b = "".join("".join(ln.split()) for ln in corrected)
    if a == b:
        return True, 0, 0, "identical"
    i = j = ins = subs = 0
    while i < len(a) and j < len(b):
        k = _common_prefix(a, i, b, j)
        i, j = i + k, j + k
        if i >= len(a) or j >= len(b):
            break
        if b[j] in allowed_insert:
            ins, j = ins + 1, j + 1
        elif a[i] in substitutable and b[j] in substitutable:
            subs, i, j = subs + 1, i + 1, j + 1
        else:
            ctx_a, ctx_b = a[max(0, i - 20) : i + 20], b[max(0, j - 20) : j + 20]
            return False, ins, subs, f"content differs near '{ctx_a}' vs '{ctx_b}'"
    while j < len(b) and b[j] in allowed_insert:
        ins, j = ins + 1, j + 1
    if i < len(a):
        return False, ins, subs, f"content lost: '{a[i:i + 40]}'"
    if j < len(b):
        return False, ins, subs, f"unexpected extra content: '{b[j:j + 40]}'"
    return True, ins, subs, "only whitespace and layout separators differ"


def validate(result: CorrectionResult) -> ValidationResult:
    original, corrected, p = result.original, result.corrected_lines, result.profile
    v = ValidationResult(lines_before=len(original), lines_after=len(corrected))

    allowed = {p.kv_separator} | set(p.heading_suffix or ":")
    subs = {":", "="} if p.unify_separators else set()
    ok, ins, sb, msg = compare_content(original, corrected, allowed, subs)
    v.inserted_separators, v.substituted_separators = ins, sb
    extra = f"; {ins} separator(s) '{''.join(sorted(allowed))}' added" if ins else ""
    v.checks.append(Check("Text content preserved", ok, msg + extra))

    wa, wb = _WORD.findall("\n".join(original)), _WORD.findall("\n".join(corrected))
    v.words_before, v.words_after = len(wa), len(wb)
    words_ok = wa == wb
    v.checks.append(Check("No words or values lost", words_ok,
                          f"{len(wa)} words before, {len(wb)} after" + ("" if words_ok else " (sequence differs)")))

    starts = [min(o.sources) for o in result.lines if o.sources]
    order_ok = all(x <= y for x, y in zip(starts, starts[1:]))
    v.checks.append(Check("Line order unchanged", order_ok,
                          "every output line follows its source order" if order_ok else "output lines are out of order"))

    covered = {s for o in result.lines for s in o.sources}
    missing = [i + 1 for i, ln in enumerate(original) if ln.strip() and i not in covered]
    v.checks.append(Check("Every non-blank input line accounted for", not missing,
                          "all present" if not missing else f"missing lines: {missing[:10]}"))

    blanks_out = [o for o in result.lines if o.kind == BLANK]
    stray = [o for o in blanks_out if o.text.strip()]
    v.checks.append(Check("Blank lines contain no text", not stray, "ok" if not stray else f"{len(stray)} bad"))

    v.lines_unchanged = sum(1 for o in result.lines
                            if len(o.sources) == 1 and o.text == original[o.sources[0]])
    return v
