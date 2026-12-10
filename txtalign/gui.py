"""Tkinter desktop application for the alignment corrector (fully offline)."""
from __future__ import annotations

import queue
import re
import threading
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .engine import BLANK
from .io_utils import (
    TxtAlignError,
    collect_txt_files,
    has_txt_in_subfolders,
    path_key,
    read_text_file,
    suggest_output_path,
)
from .profile import AlignmentProfile
from .service import ProcessedFile, ReferenceInfo, load_reference, process_document, save_processed

PREVIEW_LIMIT_CHARS = 3_000_000
HIGHLIGHT_LIMIT_LINES = 20_000
TXT_TYPES = [("Text files", "*.txt")]

COLORS = {
    "modified": "#fff3bf",  # line rewritten (spacing / alignment)
    "merged": "#d0ebff",  # label + value joined
    "split": "#d3f9d8",  # created by splitting an inline list
    "inserted": "#e9ecef",  # blank line added
    "orig_changed": "#ffe3e3",  # original line that was corrected
    "locate": "#ffd43b",
    "ws_tab": "#e7f5ff",
    "ws_trail": "#ffc9c9",
}


class ScrolledText(ttk.Frame):
    """Text widget with both scrollbars and tab stops matching the profile's tab size."""

    def __init__(self, master, font: tkfont.Font, tab_size: int = 8, **kw):
        super().__init__(master)
        self.text = tk.Text(self, wrap="none", font=font, undo=False, **kw)
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self.text.yview)
        self.hbar = ttk.Scrollbar(self, orient="horizontal", command=self.text.xview)
        self.text.configure(xscrollcommand=self.hbar.set)
        self.text.grid(row=0, column=0, sticky="nsew")
        self.vbar.grid(row=0, column=1, sticky="ns")
        self.hbar.grid(row=1, column=0, sticky="ew")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.font = font
        self.set_tab_size(tab_size)
        for tag, color in COLORS.items():
            self.text.tag_configure(tag, background=color)
        self.text.tag_raise("locate")

    def set_tab_size(self, tab_size: int) -> None:
        w = self.font.measure("0")
        self.text.configure(tabs=(w * tab_size, w * tab_size * 2), tabstyle="wordprocessor")

    def set_content(self, content: str) -> None:
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        if len(content) > PREVIEW_LIMIT_CHARS:
            content = content[:PREVIEW_LIMIT_CHARS] + "\n\n[... preview truncated - the saved file is complete ...]"
        self.text.insert("1.0", content)
        self.text.configure(state="disabled")

    def tag_line(self, tag: str, line_no: int) -> None:  # 1-based
        self.text.tag_add(tag, f"{line_no}.0", f"{line_no}.0 lineend+1c")


class AlignmentApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("TXT Alignment Corrector")
        self.geometry("1440x880")
        self.minsize(1000, 600)

        self.files: list[Path] = []
        self.docs: dict[Path, object] = {}
        self.roots: dict[Path, Path] = {}  # file -> folder it was uploaded with (for relative names / Save All)
        self._keys: set[str] = set()  # normalised paths already in the queue
        self.results: dict[Path, ProcessedFile] = {}
        self.reference: ReferenceInfo | None = None
        self.profile = AlignmentProfile()
        self.current: Path | None = None

        self._queue: queue.Queue = queue.Queue()
        self._busy = False
        self._syncing = False

        self.show_ws = tk.BooleanVar(value=True)
        self.sync_scroll = tk.BooleanVar(value=True)
        self.status = tk.StringVar(value="Add misaligned .txt file(s) and an aligned reference file to begin.")
        self.ref_label = tk.StringVar(value="Reference: (none - generic rules)")

        self.mono = tkfont.Font(family="Consolas", size=10)
        self._build_ui()
        self.after(100, self._poll_queue)

    # ================================================================= UI
    def _build_ui(self) -> None:
        style = ttk.Style(self)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Accent.TButton", font=("Segoe UI", 9, "bold"))

        bar = ttk.Frame(self, padding=(8, 6))
        bar.pack(fill="x")
        buttons = [
            ("Upload Misaligned TXT…", self.add_files, None),
            ("Upload Folder…", self.add_folder, None),
            ("Upload Aligned Reference TXT…", self.load_reference_file, None),
            ("Analyze", self.analyze, "Accent.TButton"),
            ("Correct Alignment", self.correct_all, "Accent.TButton"),
            ("Save Corrected TXT…", self.save_current, None),
            ("Save All to Folder…", self.save_all, None),
        ]
        for text, cmd, sty in buttons:
            b = ttk.Button(bar, text=text, command=cmd, **({"style": sty} if sty else {}))
            b.pack(side="left", padx=(0, 6))
        ttk.Checkbutton(bar, text="Show tabs / trailing spaces", variable=self.show_ws,
                        command=self._refresh_view).pack(side="right", padx=4)
        ttk.Checkbutton(bar, text="Sync scrolling", variable=self.sync_scroll).pack(side="right", padx=4)

        main = ttk.PanedWindow(self, orient="horizontal")
        main.pack(fill="both", expand=True, padx=8)

        # ---- left: file queue
        left = ttk.Frame(main, padding=(0, 0, 6, 0))
        ttk.Label(left, text="Misaligned files", font=("Segoe UI", 9, "bold")).pack(anchor="w")
        self.file_list = tk.Listbox(left, activestyle="dotbox", exportselection=False, width=34)
        self.file_list.pack(fill="both", expand=True, pady=(2, 4))
        self.file_list.bind("<<ListboxSelect>>", self._on_select_file)
        row = ttk.Frame(left)
        row.pack(fill="x")
        ttk.Button(row, text="Remove", command=self.remove_selected).pack(side="left")
        ttk.Button(row, text="Clear all", command=self.clear_files).pack(side="left", padx=4)
        ttk.Separator(left).pack(fill="x", pady=6)
        ttk.Label(left, textvariable=self.ref_label, wraplength=250, justify="left").pack(anchor="w")
        ttk.Button(left, text="Clear reference", command=self.clear_reference).pack(anchor="w", pady=4)
        main.add(left, weight=0)

        # ---- right: notebook
        self.nb = ttk.Notebook(main)
        main.add(self.nb, weight=1)

        cmp_tab = ttk.Frame(self.nb)
        legend = ttk.Frame(cmp_tab, padding=(2, 4))
        legend.pack(fill="x")
        for text, key in (("rewritten", "modified"), ("label+value merged", "merged"),
                          ("split from one line", "split"), ("blank line added", "inserted"),
                          ("changed in original", "orig_changed"), ("TAB", "ws_tab"), ("trailing space", "ws_trail")):
            tk.Label(legend, text=f" {text} ", background=COLORS[key], relief="solid", bd=1).pack(side="left", padx=2)
        ttk.Label(legend, text="   Click a line to locate its counterpart.").pack(side="left")
        panes = ttk.PanedWindow(cmp_tab, orient="horizontal")
        panes.pack(fill="both", expand=True)
        lf1 = ttk.LabelFrame(panes, text="Original (misaligned)")
        lf2 = ttk.LabelFrame(panes, text="Corrected")
        self.orig_view = ScrolledText(lf1, self.mono)
        self.corr_view = ScrolledText(lf2, self.mono)
        self.orig_view.pack(fill="both", expand=True)
        self.corr_view.pack(fill="both", expand=True)
        panes.add(lf1, weight=1)
        panes.add(lf2, weight=1)
        self.nb.add(cmp_tab, text="Side-by-side Comparison")

        self.ref_view = self._text_tab("Aligned Reference")
        self.analysis_view = self._text_tab("Analysis")
        self.report_view = self._text_tab("Validation & Summary")
        self.diff_view = self._text_tab("Diff")
        self.diff_view.text.tag_configure("add", foreground="#2b8a3e")
        self.diff_view.text.tag_configure("del", foreground="#c92a2a")
        self.diff_view.text.tag_configure("hunk", foreground="#1971c2")

        self._wire_scroll(self.orig_view, self.corr_view)
        self._wire_scroll(self.corr_view, self.orig_view)
        self.corr_view.text.bind("<ButtonRelease-1>", lambda e: self._locate(from_corrected=True))
        self.orig_view.text.bind("<ButtonRelease-1>", lambda e: self._locate(from_corrected=False))

        foot = ttk.Frame(self, padding=(8, 4))
        foot.pack(fill="x")
        self.progress = ttk.Progressbar(foot, mode="indeterminate", length=160)
        self.progress.pack(side="right")
        ttk.Label(foot, textvariable=self.status).pack(side="left")

    def _text_tab(self, title: str) -> ScrolledText:
        frame = ttk.Frame(self.nb)
        view = ScrolledText(frame, self.mono)
        view.pack(fill="both", expand=True)
        self.nb.add(frame, text=title)
        return view

    def _wire_scroll(self, view: ScrolledText, other: ScrolledText) -> None:
        def on_scroll(first, last):
            view.vbar.set(first, last)
            if self.sync_scroll.get() and not self._syncing:
                self._syncing = True
                try:
                    other.text.yview_moveto(first)
                finally:
                    self._syncing = False

        view.text.configure(yscrollcommand=on_scroll)

    # ========================================================== background
    def _run(self, label: str, work, done) -> None:
        if self._busy:
            messagebox.showinfo("Busy", "Please wait for the current operation to finish.")
            return
        self._busy = True
        self.status.set(label)
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)

        def worker():
            try:
                self._queue.put((done, work(), None))
            except Exception as exc:  # reported in the UI thread
                self._queue.put((done, None, exc))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_queue(self) -> None:
        try:
            while True:
                done, result, err = self._queue.get_nowait()
                self._busy = False
                self.progress.stop()
                self.progress.configure(mode="determinate", value=0)
                if err is not None:
                    self.status.set(f"Error: {err}")
                    messagebox.showerror("Error", str(err))
                else:
                    done(result)
        except queue.Empty:
            pass
        self.after(100, self._poll_queue)

    # ============================================================= actions
    def add_files(self, paths: list[str] | None = None) -> None:
        paths = paths or list(filedialog.askopenfilenames(title="Select misaligned .txt file(s)", filetypes=TXT_TYPES))
        if paths:
            self._load_paths([Path(p) for p in paths])

    def add_folder(self, folder: str | None = None, recursive: bool | None = None) -> None:
        """Queue every .txt file in a folder (optionally including its sub-folders)."""
        folder = folder or filedialog.askdirectory(title="Select a folder of misaligned .txt files")
        if not folder:
            return
        root = Path(folder)
        if recursive is None:
            recursive = False
            if has_txt_in_subfolders(root):
                answer = messagebox.askyesnocancel(
                    "Include sub-folders?",
                    f"'{root.name}' has sub-folders that contain .txt files.\n\n"
                    "Yes - include sub-folders\nNo - only this folder\nCancel - add nothing")
                if answer is None:
                    return
                recursive = answer
        ref = (self.reference.document.path,) if self.reference else ()
        try:
            scan = collect_txt_files(root, recursive, exclude=ref)
        except (TxtAlignError, OSError) as exc:
            messagebox.showerror("Folder not added", str(exc))
            return
        notes = []
        if scan.skipped_generated:
            notes.append(f"{len(scan.skipped_generated)} previously corrected *_aligned.txt file(s) skipped")
        if scan.skipped_excluded:
            notes.append("the reference file was skipped")
        if not scan.files:
            messagebox.showinfo("No files", f"No .txt files to add in '{root}'."
                                + (f"\n({'; '.join(notes)})" if notes else ""))
            return
        self._load_paths(scan.files, root, notes)

    def _display_name(self, p: Path) -> str:
        root = self.roots.get(p)
        return str(p.relative_to(root)) if root else p.name

    def _load_paths(self, paths: list[Path], root: Path | None = None, notes: list[str] | None = None) -> None:
        seen, new = set(self._keys), []
        for p in paths:
            k = path_key(p)
            if k not in seen:
                seen.add(k)
                new.append(p)
        dupes = len(paths) - len(new)
        if not new:
            self.status.set("All selected files are already in the queue.")
            return

        def work():
            loaded, errors = {}, []
            for p in new:
                try:
                    loaded[p] = read_text_file(p)
                except (TxtAlignError, OSError) as exc:
                    errors.append(f"{p.name}: {exc}")
            return loaded, errors

        def done(res):
            loaded, errors = res
            first = len(self.files)
            for p, doc in loaded.items():
                self.files.append(p)
                self.docs[p] = doc
                self._keys.add(path_key(p))
                if root is not None:
                    self.roots[p] = root
                self.file_list.insert("end", f"  {self._display_name(p)}")
            if errors:
                shown = errors[:15] + ([f"... and {len(errors) - 15} more"] if len(errors) > 15 else [])
                messagebox.showerror(f"{len(errors)} file(s) could not be read", "\n".join(shown))
            extra = list(notes or []) + ([f"{dupes} already queued"] if dupes else [])
            src = f" from '{root.name}'" if root else ""
            self.status.set(f"{len(loaded)} file(s) added{src}. {len(self.files)} in the queue."
                            + (f"  ({'; '.join(extra)})" if extra else ""))
            if loaded and self.current is None:
                self._select(first)

        self._run(f"Loading {len(new)} file(s)…", work, done)

    def load_reference_file(self, path: str | None = None) -> None:
        path = path or filedialog.askopenfilename(title="Select the aligned reference .txt", filetypes=TXT_TYPES)
        if not path:
            return

        def done(ref: ReferenceInfo):
            self.reference, self.profile = ref, ref.profile
            self.ref_label.set(f"Reference: {Path(path).name}\n{len(ref.profile.known_keys)} fields, "
                               f"{len(ref.profile.known_headings)} headings learned")
            for v in (self.orig_view, self.corr_view, self.ref_view):
                v.set_tab_size(ref.profile.tab_size)
            self.ref_view.set_content("\n".join(ref.document.lines))
            self._highlight_ws(self.ref_view, ref.document.lines)
            self.analysis_view.set_content(ref.profile.describe())
            self.results.clear()
            self._refresh_view()
            self.status.set(f"Reference loaded - alignment rules learned from {Path(path).name}.")

        self._run("Learning alignment rules…", lambda: load_reference(path), done)

    def clear_reference(self) -> None:
        self.reference, self.profile = None, AlignmentProfile()
        self.ref_label.set("Reference: (none - generic rules)")
        self.ref_view.set_content("")
        self.results.clear()
        self._refresh_view()

    def _process(self, paths: list[Path]) -> dict[Path, ProcessedFile]:
        ref_doc = self.reference.document if self.reference else None
        return {p: process_document(self.docs[p], self.profile, ref_doc) for p in paths}

    def _need_files(self) -> bool:
        if not self.files:
            messagebox.showwarning("No files", "Upload at least one misaligned .txt file first.")
            return False
        if self.reference is None and not messagebox.askyesno(
                "No reference", "No aligned reference file is loaded.\n\n"
                "Continue with generic rules (spacing, tables, lists, indentation only)?"):
            return False
        return True

    def analyze(self) -> None:
        if not self._need_files():
            return
        target = self.current or self.files[0]

        def done(res):
            self.results.update(res)
            pf = res[target]
            text = [f"FILE: {pf.name}  ({pf.document.describe()})", "", pf.issues_report()]
            if pf.comparison:
                text += ["", pf.comparison.summary()]
            text += ["", self.profile.describe()]
            self.analysis_view.set_content("\n".join(text))
            self._show(target)
            self.nb.select(2)
            n = len(pf.result.changes)
            self.status.set(f"Analysis of {pf.name}: {n} issue(s) found. Press 'Correct Alignment' to apply.")

        self._run(f"Analyzing {target.name}…", lambda: self._process([target]), done)

    def correct_all(self) -> None:
        if not self._need_files():
            return
        files = list(self.files)

        def done(res):
            self.results.update(res)
            ok = sum(1 for pf in res.values() if pf.validation.passed)
            for k, p in enumerate(self.files):
                if p in res:
                    mark = "✔" if res[p].validation.passed else "✖"
                    self.file_list.delete(k)
                    self.file_list.insert(k, f"{mark} {self._display_name(p)}")
            self._select(self.files.index(self.current) if self.current in self.files else 0)
            self.nb.select(0)
            self.status.set(f"Corrected {len(res)} file(s); {ok} passed validation. Review, then Save.")
            if ok < len(res):
                messagebox.showwarning("Validation", "Some files failed validation - see 'Validation & Summary'.")

        self._run(f"Correcting {len(files)} file(s)…", lambda: self._process(files), done)

    def _protected(self) -> tuple:
        ref = (self.reference.document.path,) if self.reference else ()
        return tuple(self.files) + ref

    def save_current(self) -> None:
        pf = self.results.get(self.current) if self.current else None
        if pf is None:
            messagebox.showinfo("Nothing to save", "Run 'Correct Alignment' first.")
            return
        if not pf.validation.passed and not messagebox.askyesno(
                "Validation failed", "Validation reported problems for this file. Save anyway?"):
            return
        default = suggest_output_path(pf.path)
        out = filedialog.asksaveasfilename(title="Save corrected file", defaultextension=".txt", filetypes=TXT_TYPES,
                                           initialdir=str(default.parent), initialfile=default.name)
        if not out:
            return
        try:
            path = save_processed(pf, out, extra_protected=self._protected())
        except (TxtAlignError, OSError) as exc:
            messagebox.showerror("Not saved", str(exc))
            return
        self.status.set(f"Saved {path}")

    def save_all(self, folder: str | None = None) -> None:
        """Save every corrected file into one folder, mirroring the uploaded folder's sub-folders."""
        ready = [p for p in self.files if p in self.results]
        if not ready:
            messagebox.showinfo("Nothing to save", "Run 'Correct Alignment' first.")
            return
        if folder is None:
            start = self.roots.get(ready[0], ready[0].parent)
            folder = filedialog.askdirectory(title="Folder for corrected files", initialdir=str(start))
        if not folder:
            return
        saved, skipped = [], []
        for p in ready:
            pf = self.results[p]
            if not pf.validation.passed:
                skipped.append(f"{self._display_name(p)} (validation failed)")
                continue
            root = self.roots.get(p)
            out_dir = Path(folder) / p.relative_to(root).parent if root else Path(folder)
            try:
                out = save_processed(pf, out_dir=out_dir, extra_protected=self._protected())
                saved.append(str(out.relative_to(folder)))
            except (TxtAlignError, OSError, ValueError) as exc:
                skipped.append(f"{self._display_name(p)}: {exc}")

        def listing(items: list[str]) -> str:
            return "\n  ".join(items[:15] + ([f"... and {len(items) - 15} more"] if len(items) > 15 else []))

        msg = f"Saved {len(saved)} file(s) to {folder}:\n  " + listing(saved)
        if skipped:
            msg += f"\n\nNot saved ({len(skipped)}):\n  " + listing(skipped)
        messagebox.showinfo("Save all", msg)
        self.status.set(f"Saved {len(saved)} file(s) to {folder}" + (f"; {len(skipped)} not saved" if skipped else ""))

    def remove_selected(self) -> None:
        sel = self.file_list.curselection()
        if not sel:
            return
        p = self.files.pop(sel[0])
        self.file_list.delete(sel[0])
        self.docs.pop(p, None)
        self.results.pop(p, None)
        self.roots.pop(p, None)
        self._keys.discard(path_key(p))
        self.current = None
        if self.files:
            self._select(min(sel[0], len(self.files) - 1))
        else:
            self._clear_views()

    def clear_files(self) -> None:
        self.files.clear()
        self.docs.clear()
        self.results.clear()
        self.roots.clear()
        self._keys.clear()
        self.file_list.delete(0, "end")
        self.current = None
        self._clear_views()

    # ============================================================== views
    def _clear_views(self) -> None:
        for v in (self.orig_view, self.corr_view, self.report_view, self.diff_view):
            v.set_content("")

    def _select(self, index: int) -> None:
        self.file_list.selection_clear(0, "end")
        self.file_list.selection_set(index)
        self.file_list.see(index)
        self._show(self.files[index])

    def _on_select_file(self, _event=None) -> None:
        sel = self.file_list.curselection()
        if sel:
            self._show(self.files[sel[0]])

    def _refresh_view(self) -> None:
        if self.current:
            self._show(self.current)

    def _show(self, path: Path) -> None:
        self.current = path
        doc = self.docs[path]
        self.orig_view.set_content("\n".join(doc.lines))
        pf = self.results.get(path)
        if pf is None:
            self.corr_view.set_content("")
            self.report_view.set_content(f"{path.name}: {doc.describe()}\n\nNot corrected yet.")
            self.diff_view.set_content("")
            self._highlight_ws(self.orig_view, doc.lines)
            return
        self.corr_view.set_content(pf.corrected_text)
        self.report_view.set_content(pf.full_report())
        self._fill_diff(pf)
        self._highlight_changes(pf)
        self._highlight_ws(self.orig_view, doc.lines)
        self._highlight_ws(self.corr_view, pf.corrected_lines)

    def _fill_diff(self, pf: ProcessedFile) -> None:
        text = pf.diff(show_ws=True)
        view = self.diff_view
        view.set_content(text or "(no differences)")
        for n, line in enumerate(text.splitlines()[:HIGHLIGHT_LIMIT_LINES], start=1):
            tag = ("hunk" if line.startswith("@@") else "add" if line.startswith("+") and not line.startswith("+++")
                   else "del" if line.startswith("-") and not line.startswith("---") else None)
            if tag:
                view.text.tag_add(tag, f"{n}.0", f"{n}.end")

    def _highlight_changes(self, pf: ProcessedFile) -> None:
        orig = pf.document.lines
        uses: dict[int, int] = {}
        for o in pf.result.lines:
            for s in set(o.sources):
                uses[s] = uses.get(s, 0) + 1
        changed_src: set[int] = set()
        for n, o in enumerate(pf.result.lines[:HIGHLIGHT_LIMIT_LINES], start=1):
            if o.inserted:
                self.corr_view.tag_line("inserted", n)
            elif len(o.sources) > 1:
                self.corr_view.tag_line("merged", n)
                changed_src.update(o.sources)
            elif o.sources and uses.get(o.sources[0], 0) > 1 and o.kind != BLANK:
                self.corr_view.tag_line("split", n)
                changed_src.add(o.sources[0])
            elif o.sources and o.text != orig[o.sources[0]]:
                self.corr_view.tag_line("modified", n)
                changed_src.add(o.sources[0])
        covered = {s for o in pf.result.lines for s in o.sources}
        changed_src |= {i for i in range(len(orig)) if i not in covered}  # dropped blank lines
        for i in sorted(changed_src):
            if i < HIGHLIGHT_LIMIT_LINES:
                self.orig_view.tag_line("orig_changed", i + 1)

    def _highlight_ws(self, view: ScrolledText, lines: list[str]) -> None:
        t = view.text
        t.tag_remove("ws_tab", "1.0", "end")
        t.tag_remove("ws_trail", "1.0", "end")
        if not self.show_ws.get():
            return
        for n, line in enumerate(lines[:HIGHLIGHT_LIMIT_LINES], start=1):
            if "\t" in line:
                for m in re.finditer(r"\t+", line):
                    t.tag_add("ws_tab", f"{n}.{m.start()}", f"{n}.{m.end()}")
            stripped = len(line.rstrip())
            if stripped < len(line):
                t.tag_add("ws_trail", f"{n}.{stripped}", f"{n}.{len(line)}")

    def _locate(self, from_corrected: bool) -> None:
        pf = self.results.get(self.current) if self.current else None
        if pf is None:
            return
        src_view, dst_view = (self.corr_view, self.orig_view) if from_corrected else (self.orig_view, self.corr_view)
        line_no = int(src_view.text.index("insert").split(".")[0])
        for v in (self.orig_view, self.corr_view):
            v.text.tag_remove("locate", "1.0", "end")
        if from_corrected:
            if line_no > len(pf.result.lines):
                return
            targets = [s + 1 for s in pf.result.lines[line_no - 1].sources]
        else:
            targets = [n for n, o in enumerate(pf.result.lines, start=1) if (line_no - 1) in o.sources]
        src_view.tag_line("locate", line_no)
        for t in targets:
            dst_view.tag_line("locate", t)
        if targets:
            self._syncing = True
            try:
                dst_view.text.see(f"{targets[0]}.0")
            finally:
                self._syncing = False


def main() -> None:
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp text on Windows high-DPI screens
    except Exception:
        pass
    AlignmentApp().mainloop()


if __name__ == "__main__":
    main()
