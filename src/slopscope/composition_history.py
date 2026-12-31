"""Compact measurements for a local series of complete composition runs."""

from __future__ import annotations

import heapq
import json
import os
import stat
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from tempfile import mkstemp
from typing import Any

from slopscope._display import display_text
from slopscope._json import unique_object
from slopscope.composition import SOURCE_TEST_KINDS
from slopscope.composition_baseline import HEADLINE_METRICS, PRESENTATION_SETTINGS, headline_values
from slopscope.report import CompositionReport

MAX_RECORD_BYTES = 64 * 1024


def history_point(
    report: CompositionReport, *, root: Path, captured_at: datetime
) -> dict[str, object]:
    """Capture totals and their measurement context without retaining per-file detail."""
    if report.failures:
        raise ValueError("cannot record an incomplete composition report")
    if captured_at.utcoffset() is None:
        raise ValueError("capture time requires a time zone")
    return {
        "captured_at": captured_at.astimezone(UTC).isoformat(),
        "root": str(root),
        "schema_version": report.schema_version,
        "analyzer": {
            "name": report.analyzer,
            "version": report.analyzer_version,
            "python_version": report.python_version,
        },
        "detectors": [asdict(detector) for detector in report.detectors],
        "settings": report.settings.as_mapping(),
        "total": headline_values(report.total),
        "kinds": {kind.name: headline_values(kind) for kind in report.kinds},
    }


def record_run(directory: Path, report: CompositionReport, *, root: Path) -> Path:
    """Publish one compact JSON record without updating earlier runs."""
    point = history_point(report, root=root, captured_at=datetime.now(UTC))
    content = json.dumps({"history_version": 1, **point}, allow_nan=False).encode("utf-8") + b"\n"
    if len(content) > MAX_RECORD_BYTES:
        raise ValueError("composition history record exceeds 64 KiB")
    directory.mkdir(parents=True, exist_ok=True)
    descriptor, name = mkstemp(dir=directory, prefix=".slopscope-")
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as staged:
            staged.write(content)
            staged.flush()
            os.fsync(staged.fileno())
        destination = directory / f"{temporary.name[1:]}.json"
        os.link(temporary, destination)
        return destination
    finally:
        # A staging file is ignored by readers. Preserve the publication result.
        with suppress(OSError):
            temporary.unlink(missing_ok=True)


def _valid_counts(counts: object) -> bool:
    return isinstance(counts, dict) and all(
        type(counts.get(metric)) is int and counts[metric] >= 0 for metric in HEADLINE_METRICS
    )


def _valid_component(component: object, label: str) -> bool:
    return (
        isinstance(component, dict)
        and isinstance(component.get("name"), str)
        and type(component.get("version")) is int
        and isinstance(component.get(label), str)
    )


def _validate_settings(settings: object) -> None:
    if not isinstance(settings, dict) or settings.get("language") != "Python":
        raise ValueError("invalid composition settings")
    for name in (
        "limit",
        "max_source_bytes",
        "max_source_tokens",
        "max_total_source_bytes",
        "max_total_tokens",
        "max_total_anchors",
        "min_duplicate_tokens",
    ):
        value = settings.get(name)
        if type(value) is not int or value < 1:
            raise ValueError(f"invalid setting: {name}")
    for name in (
        "qt_modules",
        "logging_patterns",
        "compat_markers",
        "excluded_paths",
        "include_globs",
        "source_dirs",
        "test_dirs",
        "areas",
    ):
        value = settings.get(name)
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(f"invalid setting: {name}")


def _load_point(path: Path) -> dict[str, Any]:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        if path.is_symlink():
            raise ValueError("expected a regular record file")
        with os.fdopen(os.open(path, flags), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("expected a regular record file")
            content = stream.read(MAX_RECORD_BYTES + 1)
        if len(content) > MAX_RECORD_BYTES:
            raise ValueError("record exceeds 64 KiB")
        point = json.loads(content.decode("utf-8"), object_pairs_hook=unique_object)
        if not isinstance(point, dict) or type(point.get("history_version")) is not int:
            raise ValueError("missing history version")
        if point["history_version"] != 1:
            raise ValueError("unsupported history version")
        if not isinstance(point.get("captured_at"), str):
            raise ValueError("missing capture time")
        stamp = datetime.fromisoformat(point["captured_at"])
        if stamp.utcoffset() is None:
            raise ValueError("capture time requires a time zone")
        point["captured_at"] = stamp.astimezone(UTC).isoformat()
        if not isinstance(point.get("root"), str) or not point["root"]:
            raise ValueError("missing repository root")
        if type(point.get("schema_version")) is not int:
            raise ValueError("missing composition schema version")
        if not _valid_component(point.get("analyzer"), "python_version"):
            raise ValueError("invalid analyzer")
        detectors = point.get("detectors")
        if not isinstance(detectors, list) or not all(
            _valid_component(d, "kind") for d in detectors
        ):
            raise ValueError("invalid detectors")
        _validate_settings(point.get("settings"))
        kinds = point.get("kinds")
        if not _valid_counts(point.get("total")) or not isinstance(kinds, dict) or not kinds:
            raise ValueError("missing composition counts")
        if not all(_valid_counts(counts) for counts in kinds.values()):
            raise ValueError("invalid kind counts")
        if kinds.keys() != set(SOURCE_TEST_KINDS):
            raise ValueError("invalid composition kinds")
        for metric in HEADLINE_METRICS:
            if sum(counts[metric] for counts in kinds.values()) != point["total"][metric]:
                raise ValueError(f"kind counts do not sum to total.{metric}")
        json.dumps(point, allow_nan=False)
        return point
    except (ValueError, RecursionError, OverflowError) as exc:
        raise ValueError(f"{path.name}: {exc}") from exc


def timeline(directory: Path, limit: int) -> list[dict[str, Any]]:
    """Read complete points and compare adjacent captures in chronological order."""
    if limit < 1:
        raise ValueError("history limit must be positive")
    points = (
        (_load_point(path), path.name)
        for path in directory.iterdir()
        if path.match("slopscope-*.json")
    )
    latest = heapq.nlargest(limit, points, key=lambda item: (item[0]["captured_at"], item[1]))
    rows = []
    previous = None
    for point, _ in reversed(latest):
        changed: list[str] = []
        delta = None
        if previous is not None:
            for field in ("root", "schema_version", "analyzer", "detectors"):
                if point[field] != previous[field]:
                    changed.append(field)
            for name in sorted(point["settings"].keys() | previous["settings"].keys()):
                if name not in PRESENTATION_SETTINGS and (
                    point["settings"].get(name) != previous["settings"].get(name)
                ):
                    changed.append(f"settings.{name}")
            if not changed:
                delta = {m: point["total"][m] - previous["total"][m] for m in HEADLINE_METRICS}
        rows.append({**point, "delta": delta, "changed_context": changed})
        previous = point
    return rows


def render_timeline(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "No composition history records."
    lines = []
    previous_root = None
    for row in rows:
        if row["root"] != previous_root:
            lines.append(f"Repository: {display_text(row['root'])}")
            previous_root = row["root"]
        lines.append(row["captured_at"])
        if row["changed_context"]:
            lines.append(
                "  Comparison gap: " + ", ".join(map(display_text, row["changed_context"]))
            )
        metrics = []
        for name in HEADLINE_METRICS:
            change = "" if row["delta"] is None else f" ({row['delta'][name]:+d})"
            metrics.append(f"{name} {row['total'][name]}{change}")
        lines.append("  " + "  ".join(metrics[:3]))
        lines.append("  " + "  ".join(metrics[3:]))
    return "\n".join(lines)
