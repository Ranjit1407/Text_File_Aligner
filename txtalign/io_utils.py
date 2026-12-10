"""Reading and writing .txt files: encoding detection, line endings, overwrite protection."""
from __future__ import annotations

import codecs
import os
import re
from dataclasses import dataclass
from pathlib import Path

SUPPORTED_SUFFIXES = {".txt"}
_EOL_SPLIT = re.compile(r"\r\n|\r|\n")

_BOMS: list[tuple[bytes, str]] = [
    (codecs.BOM_UTF32_LE, "utf-32-le"),  # must precede UTF-16 LE (same first two bytes)
    (codecs.BOM_UTF32_BE, "utf-32-be"),
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
]
_BOM_FOR = {enc: bom for bom, enc in _BOMS}


class TxtAlignError(Exception):
    """Base error shown to the user."""


class UnsupportedFileError(TxtAlignError):
    pass


class OverwriteProtectionError(TxtAlignError):
    pass


@dataclass
class TextDocument:
    lines: list[str]
    encoding: str
    eol: str
    final_newline: bool
    had_bom: bool = False
    path: Path | None = None
    mixed_eol: bool = False

    @property
    def eol_name(self) -> str:
        return {"\r\n": "CRLF", "\n": "LF", "\r": "CR"}.get(self.eol, repr(self.eol))

    def describe(self) -> str:
        bom = " with BOM" if self.had_bom else ""
        mixed = ", mixed line endings" if self.mixed_eol else ""
        final = "final newline" if self.final_newline else "no final newline"
        return f"{self.encoding}{bom}, {self.eol_name}{mixed}, {len(self.lines)} lines, {final}"


def ensure_txt_path(path: str | Path) -> Path:
    p = Path(path)
    if p.suffix.lower() not in SUPPORTED_SUFFIXES:
        raise UnsupportedFileError(f"Only .txt files are supported (got '{p.name}').")
    return p


def detect_encoding(data: bytes) -> tuple[str, bool]:
    """Return (codec name, had BOM)."""
    for bom, enc in _BOMS:
        if data.startswith(bom):
            return enc, True
    if not data:
        return "utf-8", False
    sample = data[:4096]
    half = max(1, len(sample) // 2)
    even_nulls, odd_nulls = sample[0::2].count(0), sample[1::2].count(0)
    if odd_nulls > 0.3 * half and even_nulls < 0.05 * half:
        return "utf-16-le", False
    if even_nulls > 0.3 * half and odd_nulls < 0.05 * half:
        return "utf-16-be", False
    try:
        data.decode("utf-8")
        return "utf-8", False
    except UnicodeDecodeError:
        pass
    try:  # optional, better guesses for non-Western code pages
        from charset_normalizer import from_bytes

        best = from_bytes(data).best()
        if best is not None and best.encoding:
            return codecs.lookup(best.encoding).name, False
    except ImportError:
        pass
    for enc in ("cp1252", "latin-1"):
        try:
            data.decode(enc)
            return enc, False
        except UnicodeDecodeError:
            continue
    return "latin-1", False  # unreachable: latin-1 decodes every byte


def decode_bytes(data: bytes, path: Path | None = None) -> TextDocument:
    encoding, had_bom = detect_encoding(data)
    if had_bom:
        data = data[len(_BOM_FOR[encoding]):]
    name = path.name if path else "input"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError as exc:
        raise UnsupportedFileError(f"'{name}' is not readable text ({encoding} decode failed: {exc.reason}).") from exc
    sample = text[:65536]
    controls = sum(1 for ch in sample if ch < " " and ch not in "\t\n\r\f\v")
    if "\x00" in text or (sample and controls > 0.05 * len(sample)):
        raise UnsupportedFileError(f"'{name}' looks like a binary file, not text.")
    crlf = text.count("\r\n")
    cr = text.count("\r") - crlf
    lf = text.count("\n") - crlf
    counts = {"\r\n": crlf, "\n": lf, "\r": cr}
    eol = max(counts, key=lambda k: counts[k]) if any(counts.values()) else "\n"
    mixed = sum(1 for v in counts.values() if v) > 1
    lines = _EOL_SPLIT.split(text)
    final_newline = len(lines) > 1 and lines[-1] == ""
    if final_newline:
        lines.pop()
    if lines == [""]:
        lines = []
    return TextDocument(lines, encoding, eol, final_newline, had_bom, path, mixed)


def read_text_file(path: str | Path) -> TextDocument:
    p = ensure_txt_path(path)
    if not p.is_file():
        raise TxtAlignError(f"File not found: {p}")
    return decode_bytes(p.read_bytes(), p)


def same_path(a: str | Path, b: str | Path) -> bool:
    a, b = Path(a), Path(b)
    try:
        if a.exists() and b.exists():
            return os.path.samefile(a, b)
    except OSError:
        pass
    return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))


def write_text_file(
    path: str | Path,
    lines: list[str],
    *,
    encoding: str = "utf-8",
    eol: str = "\n",
    final_newline: bool = True,
    had_bom: bool = False,
    protected: tuple[str | Path, ...] = (),
) -> str:
    """Write *lines*; refuse to touch any *protected* path. Returns the encoding used."""
    p = ensure_txt_path(path)
    for q in protected:
        if q and same_path(p, q):
            raise OverwriteProtectionError(f"Refusing to overwrite the input file '{Path(q).name}'.")
    text = eol.join(lines) + (eol if final_newline and lines else "")
    try:
        data = text.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        encoding, had_bom = "utf-8", False
        data = text.encode(encoding)
    if had_bom and encoding in _BOM_FOR:
        data = _BOM_FOR[encoding] + data
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, p)
    return encoding


_GENERATED = re.compile(r"_aligned(?:_\d+)?$", re.IGNORECASE)


def is_generated_output(path: str | Path) -> bool:
    """True for files this tool wrote earlier (``*_aligned.txt``, ``*_aligned_2.txt``...)."""
    return bool(_GENERATED.search(Path(path).stem))


def path_key(path: str | Path) -> str:
    """Normalised absolute path, for fast duplicate checks."""
    return os.path.normcase(str(Path(path).resolve()))


@dataclass
class FolderScan:
    files: list[Path]
    skipped_generated: list[Path]
    skipped_excluded: list[Path]


def has_txt_in_subfolders(folder: str | Path) -> bool:
    root = Path(folder)
    return any(p.is_file() and p.suffix.lower() in SUPPORTED_SUFFIXES and p.parent != root
               for p in root.rglob("*"))


def collect_txt_files(folder: str | Path, recursive: bool = False,
                      exclude: tuple[str | Path, ...] = (), include_generated: bool = False) -> FolderScan:
    """List the ``.txt`` files in *folder* (optionally its sub-folders), sorted by relative path.

    Files written earlier by this tool (``*_aligned*.txt``) and any *exclude*
    paths (e.g. the reference file) are left out and reported separately.
    """
    root = Path(folder)
    if not root.is_dir():
        raise TxtAlignError(f"Not a folder: {root}")
    excluded = {path_key(x) for x in exclude if x}
    candidates = root.rglob("*") if recursive else root.iterdir()
    files, generated, skipped = [], [], []
    for p in candidates:
        if not p.is_file() or p.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue
        if path_key(p) in excluded:
            skipped.append(p)
        elif not include_generated and is_generated_output(p):
            generated.append(p)
        else:
            files.append(p)
    key = lambda q: [part.casefold() for part in q.relative_to(root).parts]  # noqa: E731
    return FolderScan(sorted(files, key=key), sorted(generated, key=key), sorted(skipped, key=key))


def suggest_output_path(input_path: str | Path, out_dir: str | Path | None = None, suffix: str = "_aligned") -> Path:
    """``name.txt`` -> ``name_aligned.txt`` (``name_aligned_2.txt`` ... if taken). Never the input itself."""
    src = Path(input_path)
    folder = Path(out_dir) if out_dir else src.parent
    candidate = folder / f"{src.stem}{suffix}.txt"
    n = 2
    while candidate.exists() or same_path(candidate, src):
        candidate = folder / f"{src.stem}{suffix}_{n}.txt"
        n += 1
    return candidate
