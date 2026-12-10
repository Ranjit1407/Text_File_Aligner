"""High-level operations shared by the CLI and the GUI."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .compare import ReferenceComparison, compare_with_reference, unified_diff
from .engine import CATEGORY_LABELS, AlignmentEngine, CorrectionResult
from .io_utils import TextDocument, read_text_file, suggest_output_path, write_text_file
from .profile import AlignmentProfile, learn_profile
from .validator import ValidationResult, validate

MAX_LISTED_CHANGES = 300


@dataclass
class ReferenceInfo:
    document: TextDocument
    profile: AlignmentProfile


@dataclass
class ProcessedFile:
    document: TextDocument
    result: CorrectionResult
    validation: ValidationResult
    comparison: ReferenceComparison | None

    @property
    def path(self) -> Path | None:
        return self.document.path

    @property
    def name(self) -> str:
        return self.path.name if self.path else "input"

    @property
    def corrected_lines(self) -> list[str]:
        return self.result.corrected_lines

    @property
    def corrected_text(self) -> str:
        return "\n".join(self.corrected_lines)

    # ------------------------------------------------------------- reports
    def corrections_summary(self) -> str:
        counts = self.result.counts()
        rows = ["CORRECTIONS MADE"]
        if not counts:
            rows.append("  None - the file already follows the alignment rules.")
        for cat, label in CATEGORY_LABELS.items():
            if counts.get(cat):
                rows.append(f"  {label.ljust(52, '.')} {counts[cat]}")
        v = self.validation
        rows.append(f"  Lines: {v.lines_before} -> {v.lines_after}   (unchanged: {v.lines_unchanged})")
        return "\n".join(rows)

    def issues_report(self) -> str:
        """Problems detected in the input, grouped by kind (used by *Analyze*)."""
        grouped: dict[str, list] = defaultdict(list)
        for c in self.result.changes:
            grouped[c.category].append(c)
        rows = [f"ISSUES DETECTED IN {self.name}"]
        if not grouped:
            rows.append("  No misalignment found.")
        for cat, label in CATEGORY_LABELS.items():
            items = grouped.get(cat)
            if not items:
                continue
            rows.append(f"  * {label}: {len(items)}")
            for c in items[:8]:
                rows.append(f"      {c.location():<14} {c.detail}")
            if len(items) > 8:
                rows.append(f"      ... and {len(items) - 8} more")
        return "\n".join(rows)

    def full_report(self) -> str:
        parts = [
            f"FILE: {self.name}  ({self.document.describe()})",
            f"Rules: {self.result.profile.source}",
            "",
            self.corrections_summary(),
            "",
            self.validation.summary(),
        ]
        if self.comparison:
            parts += ["", self.comparison.summary()]
        parts += ["", "DETAILED CHANGE LOG"]
        for c in self.result.changes[:MAX_LISTED_CHANGES]:
            parts.append(f"  {c.location():<14} {c.category:<13} {c.detail}")
        if len(self.result.changes) > MAX_LISTED_CHANGES:
            parts.append(f"  ... {len(self.result.changes) - MAX_LISTED_CHANGES} more")
        return "\n".join(parts)

    def diff(self, show_ws: bool = True) -> str:
        return unified_diff(self.document.lines, self.corrected_lines,
                            f"{self.name} (original)", f"{self.name} (corrected)", show_ws)


def load_reference(path: str | Path) -> ReferenceInfo:
    doc = read_text_file(path)
    return ReferenceInfo(doc, learn_profile(doc.lines, source=f"learned from {Path(path).name}"))


def process_document(doc: TextDocument, profile: AlignmentProfile,
                     reference: TextDocument | None = None) -> ProcessedFile:
    result = AlignmentEngine(profile).correct(doc.lines)
    validation = validate(result)
    comparison = (compare_with_reference(doc.lines, result.corrected_lines, reference.lines, profile.tab_size)
                  if reference is not None else None)
    return ProcessedFile(doc, result, validation, comparison)


def process_file(path: str | Path, profile: AlignmentProfile, reference: TextDocument | None = None) -> ProcessedFile:
    return process_document(read_text_file(path), profile, reference)


def save_processed(pf: ProcessedFile, out_path: str | Path | None = None,
                   out_dir: str | Path | None = None, extra_protected: tuple = ()) -> Path:
    """Write the corrected text, preserving encoding / line endings. Never overwrites the input."""
    if out_path is None:
        if pf.path is None:
            raise ValueError("An output path is required for in-memory documents.")
        out_path = suggest_output_path(pf.path, out_dir)
    d = pf.document
    write_text_file(out_path, pf.corrected_lines, encoding=d.encoding, eol=d.eol,
                    final_newline=d.final_newline, had_bom=d.had_bom,
                    protected=tuple(x for x in (pf.path, *extra_protected) if x))
    return Path(out_path)
