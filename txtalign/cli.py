"""Command-line interface.

    python -m txtalign gui
    python -m txtalign analyze input.txt -r reference.txt
    python -m txtalign correct input.txt [more.txt ...] -r reference.txt [-o out.txt | -d out_dir] [--report]
    python -m txtalign correct some_folder -r reference.txt -d corrected [--recursive]
    python -m txtalign learn reference.txt -o profile.json
    python -m txtalign correct input.txt --profile profile.json
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .io_utils import TxtAlignError, collect_txt_files, path_key
from .profile import AlignmentProfile
from .service import load_reference, process_file, save_processed


def _rules(args) -> tuple[AlignmentProfile, object]:
    if getattr(args, "profile", None):
        return AlignmentProfile.load(args.profile), None
    if getattr(args, "reference", None):
        ref = load_reference(args.reference)
        return ref.profile, ref.document
    return AlignmentProfile(), None


def _expand_inputs(args) -> list[tuple[Path, Path | None]]:
    """Turn the positional inputs (files and/or folders) into (file, upload-root) pairs."""
    exclude = tuple(x for x in (getattr(args, "reference", None),) if x)
    out: list[tuple[Path, Path | None]] = []
    seen: set[str] = set()
    for item in args.inputs:
        p = Path(item)
        if p.is_dir():
            scan = collect_txt_files(p, args.recursive, exclude=exclude)
            if scan.skipped_generated:
                print(f"[INFO] {p}: skipped {len(scan.skipped_generated)} previously corrected *_aligned file(s)")
            if not scan.files:
                print(f"[INFO] {p}: no .txt files found" + ("" if args.recursive else " (try --recursive)"))
            pairs = [(f, p) for f in scan.files]
        else:
            pairs = [(p, None)]
        for f, root in pairs:
            if path_key(f) not in seen:
                seen.add(path_key(f))
                out.append((f, root))
    return out


def cmd_learn(args) -> int:
    ref = load_reference(args.reference)
    print(ref.profile.describe())
    if args.output:
        ref.profile.save(args.output)
        print(f"\nProfile saved to {args.output}")
    return 0


def cmd_analyze(args) -> int:
    profile, ref_doc = _rules(args)
    print(profile.describe(), end="\n\n")
    for f, _root in _expand_inputs(args):
        pf = process_file(f, profile, ref_doc)
        print(f"{pf.name}: {pf.document.describe()}")
        print(pf.issues_report())
        if pf.comparison:
            print(pf.comparison.summary())
        print()
    return 0


def cmd_correct(args) -> int:
    inputs = _expand_inputs(args)
    if args.output and (len(inputs) != 1 or inputs[0][1] is not None):
        raise TxtAlignError("--output can only be used with a single input file; use --out-dir for several files.")
    profile, ref_doc = _rules(args)
    protected = tuple(x for x in (args.reference,) if x) + tuple(f for f, _ in inputs)
    status = 0
    done = failed = 0
    for f, root in inputs:
        try:
            pf = process_file(f, profile, ref_doc)
        except TxtAlignError as exc:  # one unreadable file must not stop a batch
            print(f"[ERROR] {f}: {exc}")
            status, failed = 1, failed + 1
            continue
        if not pf.validation.passed and not args.force:
            print(f"[SKIPPED] {pf.name}: validation failed - nothing written (use --force to write anyway)")
            print(pf.validation.summary())
            status, failed = 1, failed + 1
            continue
        out_dir = args.out_dir
        if out_dir and root is not None:  # mirror the folder's sub-folders inside --out-dir
            out_dir = Path(out_dir) / f.relative_to(root).parent
        out = save_processed(pf, args.output, out_dir, extra_protected=protected)
        done += 1
        n = len(pf.result.changes)
        print(f"[OK] {pf.name} -> {out}  ({n} correction(s), validation {'passed' if pf.validation.passed else 'FAILED'})")
        if args.report:
            print(pf.full_report())
            print()
        if args.diff:
            print(pf.diff())
            print()
    if len(inputs) > 1:
        print(f"\n{done} file(s) corrected, {failed} not written, {len(inputs)} in total.")
    return status


def cmd_gui(_args) -> int:
    from .gui import main as gui_main

    gui_main()
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="txtalign", description="Detect and correct misaligned text in .txt files.")
    sub = ap.add_subparsers(dest="command")

    g = sub.add_parser("gui", help="open the desktop application (default)")
    g.set_defaults(func=cmd_gui)

    lr = sub.add_parser("learn", help="learn alignment rules from an aligned reference file")
    lr.add_argument("reference")
    lr.add_argument("-o", "--output", help="save the profile as JSON")
    lr.set_defaults(func=cmd_learn)

    for name, func, helptext in (("analyze", cmd_analyze, "report misalignment without writing anything"),
                                 ("correct", cmd_correct, "write corrected copies of the input files")):
        sp = sub.add_parser(name, help=helptext)
        sp.add_argument("inputs", nargs="+", help="misaligned .txt file(s) and/or folder(s)")
        sp.add_argument("-R", "--recursive", action="store_true", help="also process .txt files in sub-folders")
        src = sp.add_mutually_exclusive_group()
        src.add_argument("-r", "--reference", help="aligned reference .txt to learn the rules from")
        src.add_argument("--profile", help="previously saved profile JSON")
        if name == "correct":
            sp.add_argument("-o", "--output", help="output file (single input only)")
            sp.add_argument("-d", "--out-dir", help="output folder (default: next to each input)")
            sp.add_argument("--report", action="store_true", help="print the full correction / validation report")
            sp.add_argument("--diff", action="store_true", help="print a unified diff")
            sp.add_argument("--force", action="store_true", help="write even if validation fails")
        sp.set_defaults(func=func)
    return ap


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    if not getattr(args, "func", None):
        return cmd_gui(args)
    try:
        return args.func(args)
    except TxtAlignError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
