"""Small cloc integration surface for language summaries."""

from __future__ import annotations

import csv
import io
import os
import shutil
import subprocess
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from slopscope._capture import CaptureError, capture_process
from slopscope._git_env import hardened_git_env
from slopscope.fallback import MAX_DISCOVERY_FILES
from slopscope.report import FileRow, LanguageRow

CLOC_TIMEOUT_SECONDS = 30
MAX_CLOC_OUTPUT_BYTES = 16 * 1024 * 1024
MAX_CLOC_CSV_ROWS = MAX_DISCOVERY_FILES
# cloc never quotes file names, so with the default delimiter a comma in a name splits the row.
CSV_DELIMITER = "\x1f"
_CSV_ARGUMENTS = ("--csv", f"--csv-delimiter={CSV_DELIMITER}", "--quiet")


@dataclass(frozen=True)
class ClocResult:
    """Completed cloc process data used by the CLI."""

    returncode: int
    stdout: str
    stderr: str


def is_cloc_available(executable: str = "cloc") -> bool:
    """Return whether the configured cloc executable can be found."""

    return shutil.which(executable) is not None


def build_language_summary_command(path: Path | str, executable: str = "cloc") -> list[str]:
    """Build argv with an absolute root operand, including option-like directory names."""

    return [executable, str(Path(path).resolve()), "--vcs=git", *_CSV_ARGUMENTS]


def build_file_summary_command(path: Path | str, executable: str = "cloc") -> list[str]:
    """Build file-summary argv; absolute roots also anchor emitted file identities."""

    return [executable, str(Path(path).resolve()), "--vcs=git", "--by-file", *_CSV_ARGUMENTS]


def run_command(command: Sequence[str]) -> ClocResult:
    """Run cloc with a finite deadline and normalize execution failures."""

    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=hardened_git_env(),
            start_new_session=os.name == "posix",
        )
    except OSError as exc:
        return ClocResult(2, "", f"slopscope: could not run cloc: {exc}")
    try:
        result = capture_process(
            process, timeout=CLOC_TIMEOUT_SECONDS, max_bytes=MAX_CLOC_OUTPUT_BYTES, label="cloc"
        )
    except subprocess.TimeoutExpired:
        return ClocResult(2, "", f"slopscope: cloc timed out after {CLOC_TIMEOUT_SECONDS} seconds")
    except CaptureError as exc:
        return ClocResult(2, "", f"slopscope: {exc}")
    # Use the locale encoding for both streams. Only diagnostics normalize newlines.
    encoding = io.text_encoding(None)
    try:
        stdout = io.TextIOWrapper(io.BytesIO(result.stdout), encoding=encoding, newline="").read()
    except UnicodeDecodeError:
        return ClocResult(
            2,
            "",
            "slopscope: could not decode cloc output with the locale encoding; "
            "use a matching locale or --engine python",
        )
    stderr = io.TextIOWrapper(io.BytesIO(result.stderr), encoding=encoding, errors="replace").read()
    return ClocResult(result.returncode, stdout, stderr)


def run_language_summary(path: Path | str, executable: str = "cloc") -> ClocResult:
    """Run cloc for a language summary at the selected path."""

    return run_command(build_language_summary_command(path, executable=executable))


def run_file_summary(path: Path | str, executable: str = "cloc") -> ClocResult:
    """Run cloc for file-level count rows at the selected path."""

    return run_command(build_file_summary_command(path, executable=executable))


def no_file_rows_message(path: Path | str) -> str:
    """Explain an empty file report, which cloc returns with a successful status."""

    return (
        f"slopscope: cloc returned no usable file rows for {path}: it found no known file types "
        "among the files tracked by Git; add new files with 'git add', "
        "or use --engine python outside a Git repository"
    )


class ClocParseError(ValueError):
    """A successful cloc process returned an unusable CSV report."""


def _csv_rows(output: str) -> Iterator[dict[str, str | None]]:
    header = output.partition("\n")[0]
    delimiter = CSV_DELIMITER if CSV_DELIMITER in header else ","
    reader = csv.DictReader(io.StringIO(output, newline=""), strict=True, delimiter=delimiter)
    try:
        headers = reader.fieldnames
        if headers is not None:
            required = {"language", "blank", "comment", "code"}
            if not required.issubset(headers) or not {"filename", "files"}.intersection(headers):
                raise ClocParseError("invalid cloc CSV: missing required columns")
            normalized = [header.strip().casefold() for header in headers]
            known = required | {"filename", "files"}
            if any(normalized.count(name) > 1 for name in known) or (
                "filename" in normalized and "files" in normalized
            ):
                raise ClocParseError("invalid cloc CSV: ambiguous columns")
        for count, row in enumerate(reader, start=1):
            if count > MAX_CLOC_CSV_ROWS:
                raise ClocParseError(f"invalid cloc CSV: row limit {MAX_CLOC_CSV_ROWS} exceeded")
            yield row
    except csv.Error as exc:
        raise ClocParseError(f"invalid cloc CSV near line {reader.line_num}: parser error") from exc


def parse_language_summary_csv(output: str) -> list[LanguageRow]:
    """Parse a complete cloc language report, refusing invalid records."""

    rows: list[LanguageRow] = []
    seen_total = False
    for index, row in enumerate(_csv_rows(output), start=2):
        try:
            parsed = _parse_language_row(row)
        except ValueError as exc:
            raise ClocParseError(f"invalid cloc CSV row {index}: language or counters") from exc
        if parsed.language == "SUM":
            if seen_total:
                raise ClocParseError(f"invalid cloc CSV row {index}: repeated SUM row")
            seen_total = True
        rows.append(parsed)
    return rows


def parse_file_summary_csv(output: str, *, root: Path | None = None) -> list[FileRow]:
    """Parse a complete cloc file report, excluding only recognized summary rows."""

    rows: list[FileRow] = []
    seen: set[str] = set()
    resolved_parents: dict[str, Path] = {}
    resolved_root = root.resolve() if root is not None else None
    for index, row in enumerate(_csv_rows(output), start=2):
        try:
            parsed = _parse_file_row(row)
            if parsed is not None:
                identity = Path(parsed.path)
                if resolved_root is not None:
                    # Resolve only the parent: a file symlink keeps its own name and
                    # counts like cloc counts it, while parent-relative paths and
                    # linked directories that leave the root are refused.
                    if ".." in identity.parts or not identity.name:
                        raise ValueError("file outside root")
                    candidate = resolved_root / identity
                    parent = candidate.parent
                    # Keep the exact spelling, even where Path equality folds case.
                    parent_key = str(parent)
                    resolved_parent = resolved_parents.get(parent_key)
                    if resolved_parent is None:
                        resolved_parent = parent.resolve()
                        resolved_parents[parent_key] = resolved_parent
                    identity = (resolved_parent / candidate.name).relative_to(resolved_root)
                else:
                    identity = Path(os.path.normpath(parsed.path))
                    if not identity.is_absolute() and ".." in identity.parts:
                        raise ValueError("file outside root")
                normalized = identity.as_posix()
                if normalized in seen or normalized == ".":
                    raise ValueError("duplicate or empty file identity")
                seen.add(normalized)
                parsed = FileRow(
                    parsed.language, normalized, parsed.blank, parsed.comment, parsed.code
                )
        except (ValueError, OSError, RuntimeError) as exc:
            raise ClocParseError(
                f"invalid cloc CSV row {index}: file identity or counters"
            ) from exc
        if parsed is not None:
            rows.append(parsed)

    # Recheck each observed parent before publishing normalized identities.
    for parent_key, resolved_parent in resolved_parents.items():
        try:
            current_parent = Path(parent_key).resolve()
        except (ValueError, OSError, RuntimeError) as exc:
            raise ClocParseError("invalid cloc CSV: could not recheck file parent") from exc
        if str(current_parent) != str(resolved_parent):
            raise ClocParseError("invalid cloc CSV: file parent changed during parsing")
    return rows


def _parse_language_row(row: dict[str, str | None]) -> LanguageRow:
    language = _clean(row.get("language"))
    if not language or None in row:
        raise ValueError("invalid language record")
    return LanguageRow(
        language=language,
        # cloc summary CSV has used both "filename" and "files" for file counts.
        files=_parse_int(row.get("filename") or row.get("files")),
        blank=_parse_int(row.get("blank")),
        comment=_parse_int(row.get("comment")),
        code=_parse_int(row.get("code")),
    )


def _parse_file_row(row: dict[str, str | None]) -> FileRow | None:
    language = _clean(row.get("language"))
    if language == "SUM":
        return None
    path = row.get("filename")
    if not language or not path or None in row:
        raise ValueError("invalid file record")
    return FileRow(
        language=language,
        path=path,
        blank=_parse_int(row.get("blank")),
        comment=_parse_int(row.get("comment")),
        code=_parse_int(row.get("code")),
    )


def _clean(value: str | None) -> str:
    if value is None:
        return ""
    return value.strip()


def _parse_int(value: str | None) -> int:
    cleaned = _clean(value)
    if not cleaned:
        raise ValueError("missing integer")
    if not cleaned.isascii() or not cleaned.isdecimal():
        raise ValueError("invalid nonnegative integer")
    return int(cleaned)
