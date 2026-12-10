"""Uploading / processing a whole folder of .txt files (GUI and CLI)."""
import pytest
from conftest import ALIGNED, MISALIGNED

from txtalign.cli import main
from txtalign.io_utils import collect_txt_files, is_generated_output, read_text_file


@pytest.fixture
def folder(tmp_path):
    """in/
         a.txt, b.txt          (misaligned)
         a_aligned.txt         (output of an earlier run - must be skipped)
         reference.txt         (the reference - must be skipped when given)
         notes.pdf             (not .txt - ignored)
         sub/c.txt, sub/deeper/d.txt
    """
    root = tmp_path / "in"
    (root / "sub" / "deeper").mkdir(parents=True)
    data = MISALIGNED.read_bytes()
    for rel in ("a.txt", "b.txt", "sub/c.txt", "sub/deeper/d.txt"):
        (root / rel).write_bytes(data)
    (root / "a_aligned.txt").write_text("old output", encoding="utf-8")
    (root / "reference.txt").write_bytes(ALIGNED.read_bytes())
    (root / "notes.pdf").write_bytes(b"%PDF")
    return root


def names(root, paths):
    return [p.relative_to(root).as_posix() for p in paths]


def test_collect_top_level_only(folder):
    scan = collect_txt_files(folder, exclude=(folder / "reference.txt",))
    assert names(folder, scan.files) == ["a.txt", "b.txt"]
    assert names(folder, scan.skipped_generated) == ["a_aligned.txt"]
    assert names(folder, scan.skipped_excluded) == ["reference.txt"]


def test_collect_recursive(folder):
    scan = collect_txt_files(folder, recursive=True, exclude=(folder / "reference.txt",))
    assert names(folder, scan.files) == ["a.txt", "b.txt", "sub/c.txt", "sub/deeper/d.txt"]


@pytest.mark.parametrize("name,generated", [("x_aligned.txt", True), ("x_aligned_3.txt", True),
                                            ("x_ALIGNED.txt", True), ("aligned.txt", False), ("x.txt", False)])
def test_generated_output_detection(name, generated):
    assert is_generated_output(name) is generated


def test_cli_folder_recursive_mirrors_structure(folder, tmp_path, capsys):
    out = tmp_path / "out"
    rc = main(["correct", str(folder), "-R", "-r", str(folder / "reference.txt"), "-d", str(out)])
    assert rc == 0
    written = sorted(p.relative_to(out).as_posix() for p in out.rglob("*.txt"))
    assert written == ["a_aligned.txt", "b_aligned.txt", "sub/c_aligned.txt", "sub/deeper/d_aligned.txt"]
    assert read_text_file(out / "sub/deeper/d_aligned.txt").lines[0] == "Test Case Id\t\t\t:TC_ORD_003"
    assert "4 file(s) corrected" in capsys.readouterr().out
    assert (folder / "a.txt").read_bytes() == MISALIGNED.read_bytes()  # inputs untouched


def test_cli_folder_without_outdir_writes_next_to_inputs(folder):
    assert main(["correct", str(folder), "-r", str(folder / "reference.txt")]) == 0
    assert (folder / "b_aligned.txt").exists()
    assert (folder / "a_aligned_2.txt").exists()  # a_aligned.txt already existed: never overwritten
    assert (folder / "a_aligned.txt").read_text(encoding="utf-8") == "old output"


def test_cli_bad_file_does_not_stop_batch(folder, tmp_path, capsys):
    (folder / "broken.txt").write_bytes(b"\x00\x01\x02\x03" * 50)
    out = tmp_path / "out"
    assert main(["correct", str(folder), "-r", str(folder / "reference.txt"), "-d", str(out)]) == 1
    assert sorted(p.name for p in out.iterdir()) == ["a_aligned.txt", "b_aligned.txt"]
    assert "[ERROR]" in capsys.readouterr().out


def test_gui_upload_folder_and_save_all(folder, tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    from tkinter import messagebox

    from test_cli_gui import _drain

    try:
        from txtalign.gui import AlignmentApp

        app = AlignmentApp()
    except tk.TclError:
        pytest.skip("no display")
    shown = []
    monkeypatch.setattr(messagebox, "showinfo", lambda *a, **k: shown.append(a))
    try:
        app.withdraw()
        app.load_reference_file(str(folder / "reference.txt"))
        _drain(app)
        app.add_folder(str(folder), recursive=True)
        _drain(app)
        assert list(app.file_list.get(0, "end")) == ["  a.txt", "  b.txt", "  sub\\c.txt", "  sub\\deeper\\d.txt"]
        app.add_folder(str(folder), recursive=True)  # same folder again: no duplicates
        _drain(app)
        assert len(app.files) == 4
        app.correct_all()
        _drain(app)
        assert all(pf.validation.passed for pf in app.results.values())
        out = tmp_path / "saved"
        app.save_all(str(out))
        written = sorted(p.relative_to(out).as_posix() for p in out.rglob("*.txt"))
        assert written == ["a_aligned.txt", "b_aligned.txt", "sub/c_aligned.txt", "sub/deeper/d_aligned.txt"]
        assert shown and "Saved 4 file(s)" in shown[-1][1]
    finally:
        app.destroy()
