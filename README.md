# pdfxz

Make your PDFs smaller — from a friendly terminal UI or a scriptable CLI. pdfxz is a thin,
careful wrapper around [Ghostscript](https://ghostscript.com/).

Your original files are never modified or deleted.

<p align="center">
  <img src="image/screenshot.png" alt="pdfxz TUI Screenshot" height="70%">
  <br>
  <em>Interactive Terminal UI (TUI)</em>
</p>

## Install

pdfxz needs **Python 3.10+** and **Ghostscript** (`gs`, or `gswin64c` on Windows).

| System          | Install Ghostscript                                                                                                |
| --------------- | ------------------------------------------------------------------------------------------------------------------ |
| Debian / Ubuntu | `sudo apt install ghostscript`                                                                                     |
| macOS           | `brew install ghostscript`                                                                                         |
| Windows         | Install from [ghostscript.com](https://ghostscript.com/releases/gsdnld.html) and make sure `gswin64c` is on `PATH` |

```bash
pip install pdfxz            # or:  uv tool install pdfxz
```

To work on pdfxz itself (dependencies are pinned in `uv.lock`):

```bash
git clone https://github.com/amyrhexa/pdfxz.git
cd pdfxz
uv sync --all-extras --locked
uv run pytest
uv run pdfxz
```

## Quick start

```bash
pdfxz                                    # open the interactive TUI
pdfxz paper.pdf                          # -> paper_compressed.pdf next to the original
pdfxz paper.pdf small/                   # -> small/paper_compressed.pdf (folder is created)
pdfxz paper.pdf out.pdf                  # -> exactly out.pdf
pdfxz ~/papers -o ~/small -r             # a whole folder tree, keeping its structure
pdfxz ~/papers -o ~/small -q strong -r --jobs 4
```

Output rules:

- A path ending in `.pdf` is the exact output file (single-file mode only).
- Any other path that doesn't exist yet is treated as a **folder** and created for you.
- With a folder as input and no output, results go to `<folder>_compressed`.

## The TUI

1. Pick a PDF or a folder (type, paste or **Browse…**).
2. Optionally pick where the new files go (leave empty to save next to the originals).
3. Choose how small with **← →** and read the description underneath.
4. Press **Shrink my PDFs**. Press **Esc** to stop at any time.

Themes: press **Ctrl+T** to cycle, or **Ctrl+P → “Change theme”**. Your choice is remembered.
pdfxz ships eight themes of its own — `pdfxz-aurora` (default), `pdfxz-midnight`,
`pdfxz-forest`, `pdfxz-sunset`, `pdfxz-rose`, `pdfxz-mono`, `pdfxz-paper` (light) and
`pdfxz-sky` (light) — plus all of Textual's built-ins (nord, gruvbox, dracula, tokyo-night,
catppuccin, solarized, …). The TUI always includes sub-folders.

## CLI options

| Option                       | Meaning                                                                       |
| ---------------------------- | ----------------------------------------------------------------------------- |
| `INPUT [OUTPUT]` / `-o PATH` | Input file/folder and optional output                                         |
| `-q, --quality LEVEL`        | `maximum`, `high`, `balanced` (default), `strong`, `maximum-compression`      |
| `-r, --recursive`            | Include sub-folders (default: top level only)                                 |
| `--overwrite`                | Replace existing outputs (otherwise they're reported as errors)               |
| `--jobs N`                   | Run N Ghostscript jobs in parallel                                            |
| `--timeout SECONDS`          | Per-file limit (default 1800, `0` = no limit)                                 |
| `--no-tui`                   | Never open the TUI; error if `INPUT` is missing                               |
| `--debug`                    | Verbose logging (stderr; `pdfxz.log` in the config folder when using the TUI) |

Exit code: `0` if every file was handled, `1` if any file failed, was skipped or stopped,
`130` on Ctrl+C.

## How it keeps your files safe

- Ghostscript writes to a hidden temporary file next to the destination. Only a validated
  result is moved into place, so a crash, Ctrl+C, timeout or Stop never leaves a partial
  file and never destroys an existing one (even with `--overwrite`).
- Existing outputs are never replaced without `--overwrite`; input and output can never be
  the same file; an output folder can't be inside the input folder.
- Files are checked for a real `%PDF-` header — the extension alone isn't trusted.
- Ghostscript runs with `-dSAFER`, with an argument list (no shell).
- A result that is _larger_ than the original is kept and labelled “Got bigger” so you can decide.

## Good to know

- Quality levels change image **resolution** only. JPEG quality and filters use Ghostscript's
  defaults, so exact sizes can differ a little between Ghostscript versions.
- Ghostscript rewrites the whole PDF. Digital signatures, PDF/A conformance, tagging
  (accessibility) and some form features may not survive. Check important documents.
- Password-protected PDFs can't be compressed and are reported as problems.

## Configuration

| Variable                      | Purpose                                                                   |
| ----------------------------- | ------------------------------------------------------------------------- |
| `PDFXZ_GS_PATH`               | Full path to a specific Ghostscript executable                            |
| `PDFXZ_CONFIG_DIR`            | Folder for `config.json` (theme) and `pdfxz.log`                          |
| `XDG_CONFIG_HOME` / `APPDATA` | Used for the default config folder (`~/.config/pdfxz`, `%APPDATA%\pdfxz`) |

## Project layout

```
src/pdfxz/
  cli.py          argument parsing, non-interactive runs
  app.py          Textual TUI (config, progress and results screens)
  themes.py       extra colour themes
  workers.py      batch planning + BatchRunner (shared by CLI and TUI)
  compressor.py   the only Ghostscript-aware module
  profiles.py     quality levels -> explicit Ghostscript settings
  scanner.py      PDF discovery and validation
  utils.py        Ghostscript lookup, path planning, logging
  config.py       persisted theme / config paths
  models.py, formatting.py
tests/            pytest suite (fake Ghostscript + real Ghostscript when installed)
```

## License

This project is licensed under the **MIT License**. See the [LICENSE](LICENSE) file for details.

_Disclaimer: `pdfxz` is an independent tool and is not affiliated with or endorsed by Artifex Software, Inc. (the developers of Ghostscript)._
