"""Tests driven by the bundled sample pair (samples/misaligned_input.txt / samples/aligned_reference.txt)."""
import re

from conftest import ALIGNED, MISALIGNED

from txtalign.engine import AlignmentEngine
from txtalign.io_utils import read_text_file
from txtalign.patterns import parse_kv
from txtalign.service import process_file, save_processed
from txtalign.validator import validate

# What the misaligned sample must look like after applying the rules learned
# from the aligned reference (written by hand from the reference's layout).
EXPECTED = """\
Test Case Id\t\t\t:TC_ORD_003

Order Processing Flow Name\t:Order Cancellation

Trigger Event Type\t\t:EVT.104

Channel\t\t\t\t:Mobile

Version\t\t\t\t:2.1

Test Data Required\t\t:

Description:
This test verifies that the Customer receives a rejection message (msg.409) when cancelling an order that has already shipped - ERR-S409.

Prerequisite:

Scenario:

Components Involved:
Step 1
Execution Steps:
1. Customer opens the order history page in the mobile app.
2. Customer selects order ORD-2002 and requests cancellation.
3. Order service receives the request EVT.104
4. Order service checks the shipment status.
5. Shipment status is Shipped
6. Order service rejects the cancellation.
7. Notification service sends rejection msg.409 to the Customer. Customer receives the rejection message from the Notification service.

Expected Results for Steps:
NA

Expected Final Result:
1. Customer receives rejection message (msg.409) with code ERR-S409.
2. Order ORD-2002 remains unchanged.""".split("\n")


# ------------------------------------------------------------- profile learning
def test_profile_learned_from_reference(profile):
    assert profile.tab_size == 8
    assert profile.kv_separator == ":"
    assert profile.kv_pad_char == "\t"
    assert profile.kv_column == 32
    assert profile.kv_space_after == 0
    assert profile.kv_blank_between is True
    assert profile.known_keys == ["Test Case Id", "Order Processing Flow Name", "Trigger Event Type",
                                  "Channel", "Version"]
    assert profile.known_headings == {"Description": True, "Components Involved": True,
                                      "Execution Steps": False, "Expected Final Result": True}
    assert profile.heading_suffix == ":"
    assert profile.heading_blank_after is False
    assert profile.is_plain("Step 1") and profile.is_plain("Step 27")
    assert profile.split_numbered_lists


# ------------------------------------------------------------- misaligned sample
def test_misaligned_sample_matches_expected(reference):
    pf = process_file(MISALIGNED, reference.profile, reference.document)
    assert pf.corrected_lines == EXPECTED


def test_separator_column_matches_reference(reference):
    pf = process_file(MISALIGNED, reference.profile, reference.document)
    cols = set()
    for line in pf.corrected_lines:
        kv = parse_kv(line)
        if kv and kv.pad:
            cols.add(len((kv.label + kv.pad).expandtabs(8)))
    assert cols == {32}
    assert pf.comparison.ref_kv_columns == [32]


def test_shared_fields_are_byte_identical_to_reference(reference):
    pf = process_file(MISALIGNED, reference.profile, reference.document)
    for line in ("Order Processing Flow Name\t:Order Cancellation", "Trigger Event Type\t\t:EVT.104",
                 "Version\t\t\t\t:2.1", "Description:", "Components Involved:",
                 "Execution Steps:", "Expected Final Result:", "Step 1"):
        assert line in pf.corrected_lines
        assert line in reference.document.lines
    assert pf.comparison.similarity_after > pf.comparison.similarity_before + 0.4


def test_validation_content_and_order_preserved(reference):
    pf = process_file(MISALIGNED, reference.profile, reference.document)
    v = pf.validation
    assert v.passed, v.summary()
    assert v.words_before == v.words_after == 144
    words_in = re.findall(r"\w+", "\n".join(pf.document.lines))
    words_out = re.findall(r"\w+", "\n".join(pf.corrected_lines))
    assert words_in == words_out
    # only whitespace and the ':' layout separators differ
    strip = lambda s: re.sub(r"\s|:", "", s)  # noqa: E731
    assert strip("".join(pf.document.lines)) == strip("".join(pf.corrected_lines))


def test_corrections_reported(reference):
    pf = process_file(MISALIGNED, reference.profile, reference.document)
    counts = pf.result.counts()
    assert counts["stacked-kv"] == 6
    assert counts["list-split"] == 2
    assert counts["heading"] == 6  # Description, Scenario, Components Involved, Execution Steps, 2 x Expected...
    report = pf.full_report()
    assert "VALIDATION: PASSED" in report and "CORRECTIONS MADE" in report


def test_output_is_stable(reference):
    """Correcting an already-corrected file changes nothing (idempotence)."""
    once = process_file(MISALIGNED, reference.profile).corrected_lines
    twice = AlignmentEngine(reference.profile).correct(once)
    assert twice.corrected_lines == once
    assert not twice.changes


# ------------------------------------------------------------- reference sample
def _normalised_reference(lines):
    """The reference itself, minus its stray trailing spaces, with its one double item split."""
    out = []
    for ln in lines:
        ln = ln.rstrip()
        start = re.match(r"(\d+)\.\s", ln)
        m = start and re.search(rf"(?<=\s){int(start[1]) + 1}\.\s", ln)
        if m:
            out += [ln[: m.start()].rstrip(), ln[m.start():]]
        else:
            out.append(ln)
    return out


def test_reference_is_already_aligned(reference):
    result = AlignmentEngine(reference.profile).correct(reference.document.lines)
    assert result.corrected_lines == _normalised_reference(reference.document.lines)
    assert set(result.counts()) == {"trailing-ws", "list-split"}
    assert validate(result).passed


def _scramble(lines):
    """Destroy the reference's alignment the same way the misaligned sample is broken."""
    out, items = [], []
    for ln in lines:
        s = ln.strip()
        if re.match(r"\d+\.\s", s):
            items.append(s)
            continue
        if items:
            out.append(" ".join(items))
            items = []
        if not s:
            continue
        kv = parse_kv(ln)
        if kv and kv.pad:
            out += [kv.label, kv.value]
        else:
            out.append(s[:-1] if s.endswith(":") else s)
    if items:
        out.append(" ".join(items))
    return out


def test_scrambled_reference_is_restored(reference):
    scrambled = _scramble(reference.document.lines)
    assert len(scrambled) < 25 and "\t" not in "".join(scrambled)
    result = AlignmentEngine(reference.profile).correct(scrambled)
    assert result.corrected_lines == _normalised_reference(reference.document.lines)
    assert validate(result).passed


# ------------------------------------------------------------- file handling
def test_saved_file_keeps_encoding_and_line_endings(reference, tmp_path):
    pf = process_file(MISALIGNED, reference.profile)
    out = save_processed(pf, tmp_path / "out.txt")
    raw = out.read_bytes()
    assert b"\r\n" in raw and raw.count(b"\n") == raw.count(b"\r\n")  # CRLF kept
    assert not raw.endswith(b"\n")  # original had no final newline
    assert read_text_file(out).lines == EXPECTED


def test_original_files_untouched(reference, tmp_path):
    before = (MISALIGNED.read_bytes(), ALIGNED.read_bytes())
    pf = process_file(MISALIGNED, reference.profile)
    save_processed(pf, tmp_path / "x.txt", extra_protected=(ALIGNED,))
    assert (MISALIGNED.read_bytes(), ALIGNED.read_bytes()) == before


def test_large_file_with_learned_profile_is_fast(reference):
    """Guards against quadratic behaviour (5,000 copies of the sample = 115k lines)."""
    import time

    big = read_text_file(MISALIGNED).lines * 5000
    t0 = time.perf_counter()
    result = AlignmentEngine(reference.profile).correct(big)
    assert validate(result).passed
    assert time.perf_counter() - t0 < 30
