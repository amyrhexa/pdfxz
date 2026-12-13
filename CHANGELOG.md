# Changelog

## [1.1.0]

### Fixed

- **Folder mode without `-p`:** `pdfxz ./papers` and `pdfxz ./papers -o ./new` used to
  fail every file when the output folder didn't exist. Output folders are now created
  automatically (`-p/--parents` is still accepted but no longer needed).
- **TUI single file + new destination folder:** a typed destination that didn't exist
  was treated as the output _file_ name (creating a file with no `.pdf`). It is now
  always a folder. On the CLI, a non-existent path that doesn't end in `.pdf` is also
  treated as a folder.
- **`--overwrite` no longer destroys the previous output** when compression fails, is
  cancelled or times out.
- **Truly atomic output:** Ghostscript writes to a hidden temp file that is validated
  and only then moved into place. Crashes or Ctrl+C leave no partial files.
- **Batch totals:** original/compressed/saved sizes and the reduction percentage now
  cover only files that were actually measured, so the numbers always add up.
- **Status wording:** "got bigger" results are labelled correctly everywhere; skipped or
  stopped files show "--" instead of "0.00 MB".
- **Stop button:** the message is accurate (the current file is stopped immediately)
  and no longer disappears after a second.
- **Parallel safety:** progress events carry the job index, so row updates stay correct
  regardless of completion order.
- **Output names containing `%`** (for example `50% done.pdf` or a `100%` folder) now work.
- **Two inputs mapping to one output** (for example `a.pdf` and `a.PDF` on a
  case-insensitive disk) are detected and renamed (TUI) or reported (CLI).
- **Quitting mid-batch** no longer leaves Ghostscript running in the background.
- **TUI display corruption:** log messages are never written to the terminal in the TUI
  (`--debug` writes `pdfxz.log` to the config folder).
- **PDF header check** now accepts the `%PDF-` marker anywhere in the first 1 KB, like
  common PDF readers.
- Invalid `PDFXZ_GS_PATH` now logs a warning instead of silently falling back.
- Minimum Textual version raised to the tested 8.2.8 (older releases lack the theme API).

### Added

- `--timeout SECONDS` (default 1800, `0` = no limit); the old fixed 10-minute limit was
  not configurable.
- 8 new colour themes (`pdfxz-aurora` is the new default) on top of Textual's built-ins;
  press **Ctrl+T** to cycle, or use the command palette.
- Friendlier TUI wording, a description under the quality slider, and a clearer results
  screen.
- GitHub Actions CI across Python 3.10-3.13 using `uv sync --locked`.

### Changed

- Version is single-sourced from `pdfxz.__version__`.
- Project is managed with uv (`uv.lock`).
- `ProgressCallback` now receives a `ProgressEvent` (result, job index, done, total).

## [1.0.0]

### Added

- Hardened worker exception handling in `ProcessingScreen`: unexpected runtime failures during batch execution now cleanly capture partial results, generate synthetic error records for remaining jobs, notify the user, and transition safely to the report screen instead of hanging.
- Comprehensive collision detection in `build_batch_jobs`: directory batches (both recursive and non-recursive) now strictly forbid output roots identical to or nested inside the input directory to prevent infinite discovery loops. Single-file mode now rejects identical input and output paths at the planning stage.
- Granular outcome counters in `BatchResult`: added `completed`, `succeeded`, `unchanged`, and `larger` properties, while retaining `successful` as a backwards-compatible alias to `completed`.
- Proportional click navigation for `QualitySlider`: clicking anywhere along the widget directly selects the corresponding compression profile based on relative horizontal position.
- Dedicated test suites covering worker crash resilience, input/output collisions, zero-byte file aggregations, and metric separation.

### Changed

- Renamed summary report metrics in CLI and TUI from "Successful" to "Completed" to accurately distinguish completed jobs from files that grew (`LARGER`) or remained unchanged (`UNCHANGED`).
- Unified compression ratio calculation into a single source of truth (`CompressionResult.ratio`) and removed unused formatting helper functions.
- Simplified byte formatting (`format_bytes`) using a straightforward unit-scaling loop.
- Renamed internal screen state attribute `ReportScreen.batch` to `batch_result` to eliminate attribute shadowing with Textual's DOM batch update context manager.
- Added visible note in `ConfigScreen` clarifying that folder selection always scans recursively.
- Documented Ghostscript 200ms subprocess polling and two-stage process reaping (`SIGTERM` -> `SIGKILL`) rationale.

### Fixed

- Fixed ghost savings calculation bug where failed or skipped jobs with unpopulated compressed sizes artificially inflated total saved bytes in `BatchResult.saved_bytes`.
- Fixed size aggregation checks in `BatchResult` to explicitly check `is not None`, preventing zero-byte (`0 B`) files from being skipped during summation.
- Fixed falsy fallback in CLI result formatting where compressed files of 0 bytes incorrectly defaulted to the original size.
- Restored `ConfigScreen` compress button and validation state when returning from `ReportScreen` via "New batch".
- Resolved all type-checking issues (DOM binding variance, `DirEntry` string path extraction, and widget attribute queries).

## [0.3.0]

### Added

- The TUI now persists the selected theme and restores it on the next launch.
- Theme preference is stored in a small JSON config file:
  `~/.config/pdfxz/config.json` on Linux/macOS, or `%APPDATA%/pdfxz/config.json`
  on Windows.
- Added `PDFXZ_CONFIG_DIR` environment variable support for overriding the
  config location.
- Added a filtered directory tree in the file browser that shows only
  directories and `.pdf` files.

### Changed

- Improved responsive behavior for small terminals, including 80x24 layouts.
- The processing screen and directory picker now use scrollable containers.
- Replaced fixed-width/fixed-height TUI rules with fluid sizing and
  min/max constraints.

### Fixed

- Reduced layout clipping in the TUI when the terminal is small.
- The file browser no longer displays non-PDF files.

## [0.2.0]

### Changed

- TUI redesigned to be more compact and minimal: smaller fields/buttons, a
  larger/bolder title, and a volume-control-style slider.
- TUI's Input/Output fields now have a **Browse…** button that opens a
  built-in folder/file picker (`textual.widgets.DirectoryTree`-based), so
  typing a full path is no longer required.
- TUI dropped the Recursive / Create-missing-directories / Overwrite
  checkboxes in favor of automatic, safe defaults: directories are always
  scanned recursively, missing output directories are always created, and
  an existing output file is never overwritten - a uniquely-named sibling
  file is written instead (`utils.unique_output_path`). The CLI's
  `-r/--recursive`, `-p/--parents`, and `--overwrite` flags are unchanged.
- TUI file sizes are now always shown in MB (`formatting.format_mb`)
  instead of switching units; the CLI's multi-unit report is unchanged.
- TUI filenames are now truncated to a fixed width with an ellipsis
  (`formatting.truncate_filename`); the full path is shown when a report
  table row is highlighted, since `DataTable` has no per-cell tooltip.
- Removed the built-in "Screenshot" command from the TUI's command
  palette (`PDFXZApp.get_system_commands`); all other default commands
  (Quit, Theme, etc.) are unchanged.

### Fixed

- Test collection failure (`ModuleNotFoundError: No module named 'tests'`)
  when running the suite via the bare `pytest` command instead of
  `python -m pytest`. Root cause: `tests/` has no `__init__.py`, so
  `tests.conftest` was only importable when the project root happened to
  already be on `sys.path`. Fixed by importing `conftest` directly, which
  pytest's own rootless-test-directory handling already supports
  regardless of invocation method or working directory.
- The processing screen's `Ctrl+C` cancel shortcut never actually fired:
  Textual's `App` binds `ctrl+c` to its own `help_quit` action with
  `priority=True`, which silently pre-empts any Screen-level binding for
  the same key. `Escape` was the only shortcut that ever worked; `Ctrl+C`
  is no longer advertised as a cancel shortcut since it wasn't one.

## [0.1.0] - Initial release

### Added

- Interactive Textual TUI: configuration screen, live processing screen with
  cancellable progress, and a scrollable final report screen.
- Non-interactive CLI supporting single-file and directory (batch) modes,
  with `-o/--output`, `-p/--parents`, `-q/--quality`, `-r/--recursive`,
  `--overwrite`, `--no-tui`, `--debug`, `--version`.
- Five explicit compression profiles (`maximum`, `high`, `balanced`,
  `strong`, `maximum-compression`) built on documented Ghostscript
  image-downsampling settings rather than the `/screen`-style presets.
- Ghostscript discovery across Linux, macOS, and Windows, including
  `PDFXZ_GS_PATH` override support.
- PDF signature (`%PDF-`) validation independent of file extension.
- Collision-safe batch output planning that preserves relative directory
  structure for recursive scans.
- Automatic partial-output cleanup on failure or cancellation; the
  original input file is never modified or deleted.
- Full pytest suite (scanner, compressor, profiles, formatting, CLI, and a
  TUI smoke test) that mocks Ghostscript and never requires it to be
  installed.
