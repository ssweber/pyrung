"""Shared structures and errors for Click ladder CSV export."""

from __future__ import annotations

import csv
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from laddercodec import Project, write_bundle

# ---- Shared issue payload ----
Issue = dict[str, str | int | None]


# ---- Public/raised errors ----
class LadderExportError(RuntimeError):
    """Raised when strict ladder export prevalidation or lowering fails."""

    def __init__(self, issues: list[Issue] | tuple[Issue, ...]):
        def _safe_int(value: Any) -> int | None:
            if value is None:
                return None
            try:
                return int(value)
            except (TypeError, ValueError):
                return None

        normalized: list[Issue] = []
        for issue in issues:
            normalized.append(
                {
                    "path": str(issue.get("path", "")),
                    "message": str(issue.get("message", "")),
                    "source_file": (
                        None if issue.get("source_file") is None else str(issue.get("source_file"))
                    ),
                    "source_line": _safe_int(issue.get("source_line")),
                }
            )
        self.issues: tuple[Issue, ...] = tuple(normalized)

        if self.issues:
            lines = [f"pyrung could not export the ladder. It found {len(self.issues)} problem(s)."]
            lines.extend(_issue_preview(issue) for issue in self.issues[:3])
            if len(self.issues) > 3:
                lines.append(
                    f"  ... and {len(self.issues) - 3} more. The exception's issues "
                    "attribute lists them all."
                )
            preview = "\n".join(lines)
        else:
            preview = "pyrung could not export the ladder."
        super().__init__(preview)


def _issue_place(issue: Issue) -> str:
    """Return ``file:line`` of the source that *issue* is about, or its path without one."""
    source_file = issue["source_file"]
    if source_file is None:
        return str(issue["path"])
    line = issue["source_line"]
    return str(source_file) if line is None else f"{source_file}:{line}"


def _issue_preview(issue: Issue) -> str:
    """Return the lines of the exception text for *issue*.

    A message with a `` --> `` frame line already names its place, so it prints with no
    place in front of it. Any other message prints after its place. The later lines of a
    message are indented so that they read as part of the issue.
    """
    message = str(issue["message"])
    if any(line.startswith(" --> ") for line in message.splitlines()):
        return "  " + message.replace("\n", "\n  ")
    return f"  {_issue_place(issue)}: " + message.replace("\n", "\n    ")


# ---- Export summary ----
@dataclass(frozen=True)
class ExportSummary:
    """Summary of transformations applied during ladder export."""

    renames: tuple[tuple[str, str], ...]  # (dsl_name, csv_name) pairs
    added_next: int  # number of for-loops closed with next()
    added_return: int  # number of subroutines given a return() tail
    added_end: bool  # whether end() was appended to main

    def summary(self) -> str:
        """Render a human-readable summary string."""
        lines: list[str] = []
        if self.renames:
            parts = [f"{dsl} -> {csv}" for dsl, csv in self.renames]
            lines.append(f"Renamed: {', '.join(parts)}")
        added: list[str] = []
        if self.added_next:
            s = "s" if self.added_next != 1 else ""
            added.append(f"next() closing {self.added_next} for-loop{s}")
        if self.added_return:
            s = "s" if self.added_return != 1 else ""
            added.append(f"return() on {self.added_return} subroutine{s}")
        if self.added_end:
            added.append("end() on main")
        if added:
            lines.append(f"Added:   {', '.join(added)}")
        return "\n".join(lines)

    def __str__(self) -> str:
        return self.summary()


# ---- Export payload ----
@dataclass(frozen=True)
class LadderSourceSpan:
    """Python source span that contributed to an exported ladder rung."""

    source_file: str | None
    source_line: int | None
    end_line: int | None

    def as_dict(self) -> dict[str, str | int | None]:
        """Return the stable JSON representation used by generated projects."""
        return {
            "source_file": self.source_file,
            "source_line": self.source_line,
            "end_line": self.end_line,
        }


@dataclass(frozen=True)
class LadderRungSource:
    """Source spans associated with one 1-based Click ladder rung."""

    rung: int
    sources: tuple[LadderSourceSpan, ...] = ()

    def as_dict(self) -> dict[str, int | list[dict[str, str | int | None]]]:
        """Return the stable JSON representation used by generated projects."""
        return {
            "rung": self.rung,
            "sources": [source.as_dict() for source in self.sources],
        }


@dataclass(frozen=True)
class LadderBundle:
    """Row-matrix CSV payload for Click ladder export."""

    main_rows: tuple[tuple[str, ...], ...]
    subroutine_rows: tuple[tuple[str, tuple[tuple[str, ...], ...]], ...]
    export_summary: ExportSummary = field(
        default_factory=lambda: ExportSummary(
            renames=(), added_next=0, added_return=0, added_end=False
        )
    )
    main_sources: tuple[LadderRungSource, ...] = ()
    subroutine_sources: tuple[tuple[str, tuple[LadderRungSource, ...]], ...] = ()
    # The rungs that the rows came from, with those rows. write() hands the rungs to
    # laddercodec while the rows are unchanged. It is None when a stand-in cell's text is
    # only in the rows.
    _rungs: tuple[Project, tuple[Any, ...], tuple[Any, ...]] | None = field(
        default=None, repr=False, compare=False
    )
    _index: bool = field(default=False, repr=False, compare=False)

    def write(self, directory: str | Path) -> None:
        output_dir = Path(directory)
        rungs = self._rungs
        # dataclasses.replace() can give the bundle new rows, which the rungs lack.
        if rungs is not None and rungs[1:] == (self.main_rows, self.subroutine_rows):
            write_bundle(output_dir, rungs[0], index=self._index)
        else:
            _write_rows(self, output_dir)

        source_manifest = {
            "version": 1,
            "main": [source.as_dict() for source in self.main_sources],
            "subroutines": {
                name: [source.as_dict() for source in sources]
                for name, sources in self.subroutine_sources
            },
        }
        with (output_dir / "rung_sources.json").open("w", encoding="utf-8") as handle:
            json.dump(source_manifest, handle, indent=2)
            handle.write("\n")

        summary_text = self.export_summary.summary()
        if summary_text:
            logging.getLogger("pyrung.click.ladder").info(summary_text)


# laddercodec writes only its own rungs, so the conformance export, whose rows hold stand-in
# text and drawn tees and formulas, needs this writer.
def _write_rows(bundle: LadderBundle, output_dir: Path) -> None:
    """Write the rows of *bundle* as they are, to ``main.csv`` and ``subroutines/``."""
    # Always create subroutines/, even with no subroutines. laddercodec's write_bundle()
    # does the same.
    subroutine_dir = output_dir / "subroutines"
    subroutine_dir.mkdir(parents=True, exist_ok=True)
    files = [(output_dir / "main.csv", bundle.main_rows)]
    files += [(subroutine_dir / f"{name}.csv", rows) for name, rows in bundle.subroutine_rows]
    for path, rows in files:
        with path.open("w", encoding="utf-8", newline="") as handle:
            csv.writer(handle).writerows(rows)


class _RenderError(RuntimeError):
    def __init__(self, issue: Issue):
        self.issue = issue
        super().__init__(f"{issue.get('path')}: {issue.get('message')}")


@dataclass(frozen=True)
class _RoughCell:
    """pyrung's own text for a cell that laddercodec could not build.

    Only an export that skips the checks, or the conformance build, writes one.
    """

    text: str


def _cell_csv(cell: Any) -> str:
    """Return the CSV text of *cell*: a laddercodec object, a ``_RoughCell`` or ``"NOP"``."""
    if isinstance(cell, _RoughCell):
        return cell.text
    if isinstance(cell, str):
        return cell
    return cell.to_csv()


__all__ = [
    "ExportSummary",
    "Issue",
    "LadderBundle",
    "LadderExportError",
    "LadderRungSource",
    "LadderSourceSpan",
    "_RenderError",
]
