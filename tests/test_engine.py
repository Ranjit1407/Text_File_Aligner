"""Generic engine behaviour (no reference-specific knowledge)."""
import time

import pytest

from txtalign.engine import AlignmentEngine, split_numbered
from txtalign.profile import AlignmentProfile, learn_profile
from txtalign.validator import validate


def run(lines, profile=None):
    result = AlignmentEngine(profile or AlignmentProfile()).correct(lines)
    assert validate(result).passed, validate(result).summary()
    return result.corrected_lines


def column_starts(line, cells):
    pos, out = 0, []
    for c in cells:
        pos = line.index(c, pos)
        out.append(pos)
        pos += len(c)
    return out


def test_table_from_prompt_example():
    lines = ["Name       Age    Department", "Ranjit    21     CSE", "Arun        22   ECE", "Kumar    23       IT"]
    out = run(lines)
    rows = [l.split() for l in lines]
    starts = {tuple(column_starts(o, r)) for o, r in zip(out, rows)}
    assert len(starts) == 1, out  # every column starts at the same position in every row
    assert out[0] == "Name    Age  Department"
    assert out[1] == "Ranjit  21   CSE"


def test_table_gap_learned_from_reference():
    ref = ["Name    Age    Department", "Ranjit  21     CSE", "Arun    22     ECE"]
    p = learn_profile(ref)
    assert p.table_gap == 2
    out = run(["Name Age Department", "Ranjit 21 CSE"], p)  # single-spaced: not a table, left alone
    assert out == ["Name Age Department", "Ranjit 21 CSE"]


def test_pipe_table():
    out = run(["| a | bbb |", "|cccc|d|"])
    assert out == ["| a    | bbb |", "| cccc | d   |"]


def test_inline_key_values_realigned():
    out = run(["Name   :   Ranjit", "Age:21", "Department     :CSE"])
    seps = {line.index(":") for line in out}
    assert len(seps) == 1
    assert out[1] == "Age        : 21"


def test_learned_tab_kv_style_applied_to_other_fields():
    p = learn_profile(["Alpha\t\t\t:1", "Beta Gamma Delta\t:2"])
    assert (p.kv_pad_char, p.kv_column, p.kv_space_after) == ("\t", 24, 0)
    out = run(["Name  :  Ranjit", "Department Name : CSE"], p)
    assert out == ["Name\t\t\t:Ranjit", "Department Name\t\t:CSE"]


def test_inconsistent_word_spacing_and_tabs():
    out = run(["This   sentence\thas  irregular    spacing.", "  "])
    assert out == ["This sentence has irregular spacing.", ""]


def test_indentation_levels_normalised():
    lines = ["Root", "   child a", "    child b", "\tgrandchild", "        grandchild 2", "end"]
    out = run(lines)
    assert out == ["Root", "    child a", "    child b", "        grandchild", "        grandchild 2", "end"]


def test_centred_and_right_aligned_lines():
    body = "x" * 60
    out = run([" " * 25 + "TITLE", body, "", " " * 52 + "Page 1", "      indented note"])
    assert out[0] == " " * 27 + "TITLE"  # roughly centred -> exactly centred: (60 - 5) // 2
    assert out[4] == "      indented note"  # ordinary indentation is not mistaken for centring
    assert out[3] == " " * 54 + "Page 1"  # flush right at column 60


def test_numbered_list_split_follows_sequence():
    text = "1. receives msg.204 2. version 1.0 is used 3. done"
    assert split_numbered(text) == ["1. receives msg.204", "2. version 1.0 is used", "3. done"]
    assert split_numbered("1. only item with 3. out of sequence") is None
    assert split_numbered("Version 1.0") is None


def test_blank_line_runs_collapsed_but_kept():
    out = run(["a", "", "", "", "", "b"])
    assert out == ["a", "", "", "b"]  # default profile allows 2 in a row


def test_times_and_urls_are_not_fields():
    lines = ["Meeting at 10:30", "Lunch at 12:00", "See http://example.com"]
    assert run(lines) == lines


def test_prose_with_colon_left_alone():
    lines = ["Note: the system retries three times before giving up on the request."]
    assert run(lines) == lines


def test_empty_input():
    assert run([]) == []


def test_profile_roundtrip(tmp_path):
    p = learn_profile(["Key\t\t:Value", "", "Other key\t:X", "", "Heading:", "text"])
    f = tmp_path / "p.json"
    p.save(f)
    assert AlignmentProfile.load(f) == p


def test_large_file_is_fast():
    block = ["Name       Age    Department", "Ranjit    21     CSE", "Arun        22   ECE", "",
             "Some   text  with   spaces.", "1. one 2. two 3. three", ""]
    lines = block * 15000  # ~105k lines
    t0 = time.perf_counter()
    result = AlignmentEngine().correct(lines)
    v = validate(result)
    elapsed = time.perf_counter() - t0
    assert v.passed
    assert elapsed < 20, f"too slow: {elapsed:.1f}s"


@pytest.mark.parametrize("bad", ["notes.pdf", "image.png", "data.csv"])
def test_only_txt_supported(bad, tmp_path):
    from txtalign.io_utils import UnsupportedFileError, read_text_file

    f = tmp_path / bad
    f.write_bytes(b"x")
    with pytest.raises(UnsupportedFileError):
        read_text_file(f)
