"""Encoding detection, line-ending preservation and overwrite protection."""
import pytest

from txtalign.io_utils import (
    OverwriteProtectionError,
    read_text_file,
    suggest_output_path,
    write_text_file,
)
from txtalign.service import process_file, save_processed
from txtalign.profile import AlignmentProfile

TEXT = "Name   :  José\nCity:Zürich\n"


@pytest.mark.parametrize(
    "encoding,bom",
    [("utf-8", b""), ("utf-8", b"\xef\xbb\xbf"), ("utf-16-le", b"\xff\xfe"), ("utf-16-be", b"\xfe\xff"), ("cp1252", b"")],
)
def test_encodings_roundtrip(tmp_path, encoding, bom):
    src = tmp_path / "in.txt"
    src.write_bytes(bom + TEXT.replace("\n", "\r\n").encode(encoding))
    doc = read_text_file(src)
    assert doc.lines == ["Name   :  José", "City:Zürich"]
    assert doc.eol == "\r\n" and doc.final_newline
    pf = process_file(src, AlignmentProfile())
    out = save_processed(pf)
    assert out.name == "in_aligned.txt"
    raw = out.read_bytes()
    assert raw.startswith(bom)
    assert raw[len(bom):].decode(encoding) == "Name : José\r\nCity : Zürich\r\n"


def test_refuses_to_overwrite_input(tmp_path):
    src = tmp_path / "a.txt"
    src.write_text("x", encoding="utf-8")
    with pytest.raises(OverwriteProtectionError):
        write_text_file(src, ["y"], protected=(src,))
    assert src.read_text(encoding="utf-8") == "x"


def test_suggested_output_never_clobbers(tmp_path):
    src = tmp_path / "a.txt"
    src.write_text("x", encoding="utf-8")
    first = suggest_output_path(src)
    first.write_text("old", encoding="utf-8")
    second = suggest_output_path(src)
    assert first.name == "a_aligned.txt" and second.name == "a_aligned_2.txt"


def test_binary_rejected(tmp_path):
    from txtalign.io_utils import UnsupportedFileError

    f = tmp_path / "b.txt"
    f.write_bytes(b"abc\x00\x01\x02" * 10 + b"\xff\xfe\x00")
    with pytest.raises(UnsupportedFileError):
        read_text_file(f)


def test_mixed_line_endings_normalised_to_dominant(tmp_path):
    f = tmp_path / "m.txt"
    f.write_bytes(b"a\r\nb\r\nc\nd")
    doc = read_text_file(f)
    assert doc.lines == ["a", "b", "c", "d"] and doc.eol == "\r\n" and doc.mixed_eol and not doc.final_newline
