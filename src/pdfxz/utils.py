"""Cross-platform utilities that don't belong to a single layer.

Covers logging setup, Ghostscript discovery, safe same-file detection,
output-directory creation and output-path planning. No Textual imports: the
CLI and TUI both depend on this module, not the other way around.
"""

from __future__ import annotations

import logging
import os
import platform
import shutil
from pathlib import Path

from .config import log_path

logger = logging.getLogger("pdfxz")


def configure_logging(debug: bool = False, *, tui: bool = False) -> None:
    """Configure the ``pdfxz`` logger.

    - CLI: warnings (or debug output with ``--debug``) go to stderr.
    - TUI: nothing is ever written to the terminal because it would corrupt
      the screen. With ``--debug`` the log goes to ``pdfxz.log`` in the config
      directory instead.
    """
    level = logging.DEBUG if debug else logging.WARNING
    handler: logging.Handler

    if tui:
        handler = logging.NullHandler()
        if debug:
            try:
                path = log_path()
                path.parent.mkdir(parents=True, exist_ok=True)
                handler = logging.FileHandler(path, encoding="utf-8")
            except OSError:
                handler = logging.NullHandler()
    else:
        handler = logging.StreamHandler()

    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)-8s %(name)s: %(message)s",
            "%H:%M:%S",
        )
    )

    root = logging.getLogger("pdfxz")
    for old in list(root.handlers):
        root.removeHandler(old)
        old.close()
    root.addHandler(handler)
    root.setLevel(level)
    root.propagate = False


# --------------------------------------------------------------------------
# Ghostscript discovery
# --------------------------------------------------------------------------

_CANDIDATE_NAMES_POSIX = ("gs",)

# gswin64c / gswin32c are the console builds; the non-"c" builds are GUI
# builds and unsuitable for subprocess use.
_CANDIDATE_NAMES_WINDOWS = ("gswin64c", "gswin32c", "gs")


def _executable_or_none(candidate: str) -> str | None:
    """Return a usable executable path for ``candidate``, or None."""
    found = shutil.which(candidate)
    if found is not None:
        return found

    path = Path(candidate)
    if path.is_file() and os.access(path, os.X_OK):
        return str(path)

    return None


def locate_ghostscript(explicit_path: str | None = None) -> str | None:
    """Find a usable Ghostscript executable.

    Resolution order: explicit argument, ``PDFXZ_GS_PATH``, then the usual
    executable names on PATH. Returns None if nothing usable is found.
    """
    if explicit_path:
        return _executable_or_none(explicit_path)

    env_override = os.environ.get("PDFXZ_GS_PATH")
    if env_override:
        found = _executable_or_none(env_override)
        if found:
            return found

        logger.warning(
            "PDFXZ_GS_PATH is set to '%s' but it is not usable; "
            "falling back to PATH lookup.",
            env_override,
        )

    names = (
        _CANDIDATE_NAMES_WINDOWS
        if platform.system() == "Windows"
        else _CANDIDATE_NAMES_POSIX
    )

    for name in names:
        found = shutil.which(name)
        if found:
            return found

    return None


# --------------------------------------------------------------------------
# Path safety
# --------------------------------------------------------------------------


def is_same_path(path_a: Path, path_b: Path) -> bool:
    """Robustly determine whether two paths refer to the same filesystem object."""
    try:
        if path_a.exists() and path_b.exists():
            return os.path.samefile(path_a, path_b)
    except OSError:
        pass

    try:
        return path_a.resolve() == path_b.resolve()
    except OSError:
        return os.path.normcase(str(path_a.absolute())) == os.path.normcase(
            str(path_b.absolute())
        )


def ensure_parent_dir(path: Path, create_parents: bool) -> None:
    """Ensure the parent directory of ``path`` exists.

    Raises OSError/FileNotFoundError with an actionable message on failure.
    """
    parent = path.parent

    if str(parent) in ("", ".") or parent.exists():
        return

    if not create_parents:
        raise FileNotFoundError(f"The output folder does not exist: {parent}")

    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise OSError(f"Could not create the output folder '{parent}': {exc}") from exc


# --------------------------------------------------------------------------
# Output naming / planning
# --------------------------------------------------------------------------


def default_output_name(input_path: Path) -> str:
    """The default output filename: ``paper.pdf`` -> ``paper_compressed.pdf``."""
    suffix = input_path.suffix or ".pdf"
    return f"{input_path.stem}_compressed{suffix}"


def looks_like_directory(path: Path) -> bool:
    """Whether an output argument should be treated as a folder.

    An existing directory always is. A path that doesn't exist yet is treated
    as a folder unless it ends in ``.pdf`` (then it is the exact target file).
    """
    if path.is_dir():
        return True

    return not path.exists() and path.suffix.lower() != ".pdf"


def plan_single_output(
    input_path: Path,
    output: Path | None,
    *,
    output_is_directory: bool = False,
) -> Path:
    """Resolve the output path for single-file mode.

    - No output given: a ``*_compressed.pdf`` sibling of the input.
    - Output is (or should be treated as) a folder: default-named file inside.
    - Otherwise the output is the exact target file.

    ``output_is_directory=True`` is used by the TUI, whose output field is
    always a folder.
    """
    if output is None:
        return input_path.with_name(default_output_name(input_path))

    if output_is_directory or looks_like_directory(output):
        return output / default_output_name(input_path)

    return output


def _key(path: Path) -> str:
    return os.path.normcase(str(path)).casefold()


def unique_output_path(path: Path, taken: set[str] | None = None) -> Path:
    """Return ``path`` if it is free, otherwise a free sibling like ``name (2).pdf``.

    ``taken`` holds case-folded paths already planned in the same batch, so
    two inputs can never be planned onto the same output (this matters on
    case-insensitive file systems, where ``a.pdf`` and ``a.PDF`` collide).
    The chosen path is added to ``taken``.
    """
    taken = taken if taken is not None else set()

    def is_free(candidate: Path) -> bool:
        return not candidate.exists() and _key(candidate) not in taken

    chosen = path
    if not is_free(chosen):
        parent, stem, suffix = path.parent, path.stem, path.suffix
        counter = 2

        while True:
            chosen = parent / f"{stem} ({counter}){suffix}"
            if is_free(chosen):
                break

            counter += 1

    taken.add(_key(chosen))
    return chosen


def plan_batch_outputs(
    inputs: list[Path],
    source_root: Path,
    output_root: Path,
) -> dict[Path, Path]:
    """Map each discovered input file to an output path.

    The output mirrors the input's folder structure relative to
    ``source_root``, so ``a/report.pdf`` and ``b/report.pdf`` never collide.
    """
    mapping: dict[Path, Path] = {}

    try:
        resolved_root = source_root.resolve()
    except OSError:
        resolved_root = source_root

    for input_path in inputs:
        try:
            relative = input_path.resolve().relative_to(resolved_root)
        except (ValueError, OSError):
            relative = Path(input_path.name)

        target_dir = output_root / relative.parent
        mapping[input_path] = target_dir / default_output_name(input_path)

    return mapping
