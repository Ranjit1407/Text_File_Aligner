"""CLI end-to-end and a GUI smoke test (skipped when no display is available)."""
import pytest
from conftest import ALIGNED, MISALIGNED

from txtalign.cli import main
from txtalign.io_utils import read_text_file


def test_cli_correct_writes_new_file(tmp_path, capsys):
    out = tmp_path / "result.txt"
    assert main(["correct", str(MISALIGNED), "-r", str(ALIGNED), "-o", str(out), "--report"]) == 0
    text = capsys.readouterr().out
    assert "VALIDATION: PASSED" in text
    assert read_text_file(out).lines[0] == "Test Case Id\t\t\t:TC_ORD_003"


def test_cli_refuses_to_overwrite_input(tmp_path, capsys):
    src = tmp_path / "m.txt"
    src.write_bytes(MISALIGNED.read_bytes())
    assert main(["correct", str(src), "-r", str(ALIGNED), "-o", str(src)]) == 2
    assert src.read_bytes() == MISALIGNED.read_bytes()
    assert "Refusing to overwrite" in capsys.readouterr().err


def test_cli_batch_out_dir(tmp_path):
    a, b = tmp_path / "one.txt", tmp_path / "two.txt"
    a.write_bytes(MISALIGNED.read_bytes())
    b.write_text("x   y\n", encoding="utf-8")
    out_dir = tmp_path / "out"
    assert main(["correct", str(a), str(b), "-r", str(ALIGNED), "-d", str(out_dir)]) == 0
    assert sorted(p.name for p in out_dir.iterdir()) == ["one_aligned.txt", "two_aligned.txt"]


def test_gui_smoke(tmp_path):
    tk = pytest.importorskip("tkinter")
    try:
        from txtalign.gui import AlignmentApp

        app = AlignmentApp()
    except tk.TclError:
        pytest.skip("no display")
    try:
        app.withdraw()
        app.load_reference_file(str(ALIGNED))
        _drain(app)
        app.add_files([str(MISALIGNED)])
        _drain(app)
        app.correct_all()
        _drain(app)
        pf = app.results[app.files[0]]
        assert pf.validation.passed
        corrected = app.corr_view.text.get("1.0", "end-1c")
        assert corrected.splitlines()[0] == "Test Case Id\t\t\t:TC_ORD_003"
        assert "VALIDATION: PASSED" in app.report_view.text.get("1.0", "end")
        assert app.corr_view.text.tag_ranges("merged")
    finally:
        app.destroy()


def _drain(app, timeout=10.0):
    import time

    end = time.time() + timeout
    while time.time() < end:
        app.update()
        if not app._busy and app._queue.empty():
            app.update()
            return
        time.sleep(0.02)
    raise AssertionError("GUI operation timed out")
