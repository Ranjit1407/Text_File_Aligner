# Text_File_Aligner: TXT Alignment Corrector

An offline Python desktop app and command-line tool. It finds misaligned text in `.txt` files and writes a correctly aligned copy. It learns the layout rules from an aligned **reference** file you provide. Only whitespace and layout separators change. The words, numbers, punctuation and line order stay as they were, and a validation step checks this on every run.

---

## 1. Quick start

```powershell
pip install -r requirements.txt        # optional extras only; the app itself is pure standard library
python main.py                         # open the desktop GUI
python -m pytest                       # run the 54 tests
```

Command line:

```powershell
python -m txtalign analyze input.txt -r reference.txt                # report problems, write nothing
python -m txtalign correct input.txt -r reference.txt --report       # writes input_aligned.txt
python -m txtalign correct a.txt b.txt c.txt -r reference.txt -d out\   # batch into a folder
python -m txtalign correct input_folder -r reference.txt -d out\        # every .txt in a folder
python -m txtalign correct input_folder -R -r reference.txt -d out\     # ...including sub-folders
python -m txtalign learn reference.txt -o rules.json                 # save learned rules
python -m txtalign correct new.txt --profile rules.json              # reuse them without the reference
```

The tool **never overwrites an input or the reference**. Output goes to `<name>_aligned.txt`. If that name is taken it uses `_aligned_2`, `_aligned_3`, and so on.

---

## 2. Correction algorithm

Nothing is hard-coded for a particular document. Field names, headings and sub-headings are all *learned* (`txtalign/profile.py`). The engine (`txtalign/engine.py`) only knows generic shapes.

1. **Learn** (`learn_profile`). In the reference, the tool:
   - Finds `label <pad> : value` lines and records the separator and the pad character (TAB or space).
   - Infers the tab size: it tries 8, 4 and 2 and picks the one where every separator lands in the same column.
   - Records the separator column, the spaces after the separator and the blank-line rhythm between fields.
   - Records section headings (`Title:`) and, for each one, whether a blank line precedes it.
   - Records short title-like lines that are *not* headings. Digits are generalised, so `Step 1` becomes `Step <n>`.
   - Records list style, the longest blank-line run, indentation unit and table column gap.
2. **Clean.** Remove trailing whitespace.
3. **Header zone.** If the file starts with known field labels, walk the lines up to the first heading or paragraph. Each label is paired with the next line as its value. Known labels re-synchronise the pairing, and a label with no value becomes an empty field (`Test Data Required :`). Inline `label : value` lines are re-aligned.
4. **Body.** Each line is classified, in priority order:
   1. Key/value runs.
   2. Tables: whitespace tables (same cell count on 2+ space/TAB gaps) and pipe tables.
   3. Headings: known, explicit `Title:`, or inferred (short title-like line, not a value such as `NA`, `1.0` or `v2.3`, and not a learned sub-heading).
   4. Numbered lists. `1. a 2. b 3. c` is split by following the numbering *sequence*, so tokens like `file.txt`, `1.0` or `v2.3` never trigger a split.
   5. Text, with internal runs of spaces and tabs collapsed to one space.
5. **Position.** Stand-alone lines that are roughly centred or right-aligned are snapped to exact positions. Remaining indentation is clustered into levels (3, 4 and 5 spaces count as the same level) and rewritten with the learned or detected unit. Tabs are expanded.
6. **Render.** Each key/value group gets one separator column: the larger of the learned column and the first tab stop that clears its longest label. Table columns are padded to the widest cell plus the learned gap.
7. **Layout.** The learned blank-line rules are applied (before or after headings, between fields), and blank runs are collapsed to the learned maximum. Blank lines between paragraphs are kept.

Every output line records which input line(s) it came from. Validation and the GUI's click-to-locate feature both use this.

### Validation (`txtalign/validator.py`)

| Check | How |
|---|---|
| Text content preserved | The non-whitespace character stream of input and output must be identical. The only extra characters allowed are the layout separators the tool adds (`:`), and they are counted |
| No words or values lost | The sequence of `\w+` tokens is identical |
| Line order unchanged | The source indices of the output lines never go backwards |
| Every non-blank line accounted for | Every non-blank input line maps to at least one output line |

If validation fails, the GUI asks before saving. The CLI skips the file unless you pass `--force`.

### Comparison engine (`txtalign/compare.py`, difflib)

- **Structural similarity to the reference.** Each line is reduced to its shape (field / heading / item / text / blank), and `difflib.SequenceMatcher` compares the two sequences. It rarely reaches 100% when the reference is a different document, because the two files have different numbers of lines of each kind.
- **Separator columns.** The columns used by the reference and by the corrected output are listed side by side.
- **Byte-identical lines.** Lines that exactly match the reference are counted and shown.
- **Unified diff** of original vs corrected, with `→` marking TABs and `·` marking spaces.

---

## 3. Desktop GUI

`python main.py` (Tkinter, part of standard Python on Windows).

| Control | What it does |
|---|---|
| **Upload Misaligned TXT…** | Add one or more files to the queue (batch processing) |
| **Upload Folder…** | Queue every `.txt` file in a folder. If sub-folders contain `.txt` files, you're asked whether to include them. Files are listed by relative path (`batch2\tc_101.txt`). Earlier output (`*_aligned.txt`), the reference file, duplicates and non-`.txt` files are skipped. An unreadable or binary file is reported without stopping the rest |
| **Upload Aligned Reference TXT…** | Learn the rules. The profile appears under *Analysis* |
| **Analyze** | Lists the detected issues for the selected file (by line number) and its similarity to the reference |
| **Correct Alignment** | Corrects every queued file in a background thread and marks each one ✔ / ✖ for validation |
| **Side-by-side Comparison** | Original and corrected text with synchronised scrolling. Colours: rewritten / merged / split / inserted line. TABs and trailing spaces are highlighted. Click a line to highlight its counterpart |
| **Aligned Reference / Analysis / Validation & Summary / Diff** | Reference text, learned profile and issues, full report, coloured unified diff |
| **Save Corrected TXT… / Save All to Folder…** | Keep the original encoding, BOM and line endings. Refuse to overwrite any input. *Save All* recreates the uploaded folder's sub-folders inside the chosen output folder, and skips files that failed validation |

Without a reference, the app warns you and uses generic rules only: spacing, tables, lists, indentation and inline `key : value` alignment. Merging stacked fields and adding heading colons need a reference, so ordinary prose is never rewritten into "fields".

---

## 4. Project structure

```
main.py                  GUI / CLI launcher
txtalign/
  patterns.py            shared regexes + predicates (title-like, value-like, key/value parsing)
  profile.py             AlignmentProfile + learn_profile() (rules learned from the reference)
  engine.py              correction pipeline (header zone, body classification, layout)
  tables.py              whitespace / pipe table detection and rendering
  validator.py           content / word / order / coverage checks
  compare.py             difflib structural comparison + unified diff
  io_utils.py            encoding detection, EOL handling, overwrite protection
  service.py             processing + reports, shared by the CLI and GUI
  cli.py, __main__.py    command line
  gui.py                 Tkinter desktop app
samples/                 small fictional input/reference pair used by the tests
tests/                   54 pytest tests
examples/                generated before/after output
```

## 5. Tests

`python -m pytest` runs 54 tests, all passing.

- **`test_samples.py`** (uses the pair in `samples/`):
  - The profile learned from the reference (tab size, separator column, labels, headings, sub-headings).
  - The misaligned sample → exact expected output, checked against a hand-written target.
  - Separator column equals the reference's. Shared lines are byte-identical to the reference.
  - Validation, the change report, and idempotence (correcting the output changes nothing).
  - The reference is already aligned: the only changes are its trailing spaces and its one line holding items 6 and 7.
  - Restore test: the reference is scrambled the same way the misaligned sample is broken, then corrected back to the reference.
  - Line endings and encoding are kept. The originals are never modified.
- **`test_engine.py`**: the table example from the spec, pipe tables, inline key/values, word spacing and tabs, indentation levels, centred and right-aligned lines, list-splitting edge cases, times and URLs not treated as fields, and roughly 105k lines processed in about a second.
- **`test_io.py`**: UTF-8 with and without BOM, UTF-16 LE/BE and cp1252 round trips; overwrite protection; binary files rejected; mixed line endings.
- **`test_folder.py`**: folder scanning (top level and recursive), skipping earlier output and the reference, mirrored sub-folders on CLI and GUI *Save All*, no overwrite of an existing `_aligned.txt`, one bad file not stopping a batch.
- **`test_cli_gui.py`**: CLI end to end, batch mode, refusal to overwrite, and a GUI smoke test that drives the real window.

## 6. Design notes and limits

- **pandas is not used.** Aligning a text table only needs the width of each cell. pandas would add about 30 MB of dependency and give nothing here. Everything else on the requested stack is used: `re`, `difflib`, Tkinter, string processing.
- **Only `.txt` files.** No PDF, OCR or image processing.
- **Separators.** `:` is added when joining a stacked label and value and when normalising headings, because that is the reference's convention. Validation counts these additions. Mixed `=` and `:` separators are kept as written unless `unify_separators` is enabled in a profile JSON.
- **Trailing spaces in the reference** are treated as noise and removed (set `strip_trailing_ws: false` in a profile to keep the input's).
- **Heuristics that can be wrong** on unusual documents: inferring an unknown heading versus a short value line, and two-column whitespace tables (these need at least 3 rows). Every change is listed with its line number in the report, so it is easy to review before saving.
