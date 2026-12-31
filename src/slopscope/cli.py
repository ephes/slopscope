"""Command-line interface for slopscope."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import errno
import json
import os
import shutil
import stat
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from types import TracebackType
from typing import Any, Never, TextIO

from slopscope import (
    _source,
    classify,
    cloc,
    composition,
    composition_baseline,
    composition_churn,
    composition_duplication,
    composition_history,
    composition_render,
    composition_semantics,
    fallback,
    paths,
    profile,
    render,
    size_limits,
    size_limits_render,
)
from slopscope import config as config_module
from slopscope import project as project_module
from slopscope._display import display_text
from slopscope.report import (
    CompositionProjectReport,
    CompositionReport,
    FileAggregateReport,
    FileRow,
    LanguageRow,
    LanguageSummaryReport,
    MultiProjectCompositionReport,
    MultiProjectSizeLimitsReport,
    ProjectReport,
    RepositoryReport,
    SizeLimitSettings,
    SizeLimitsProjectReport,
    SizeLimitsReport,
)

_BROKEN_PIPE_STATUS = 141  # 128 + SIGPIPE, as shells report a tool ended by a closed pipe.

_SIZE_LIMITS_CONFLICTS = (
    ("composition", "--composition"),
    ("engine", "--engine"),
    ("profile", "--profile"),
    ("total_only", "--total-only"),
    ("top", "--top"),
    ("limit", "--limit"),
    ("snapshot", "--snapshot"),
    ("record_history", "--record-history"),
    ("baseline", "--baseline"),
    ("churn", "--churn"),
)
_COMPOSITION_CONFLICTS = (
    ("engine", "--engine"),
    ("profile", "--profile"),
    ("total_only", "--total-only"),
    ("top", "--top"),
)


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        super().error(display_text(message))


def build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog="slopscope",
        description="Print a repository line-count report.",
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Repository path to inspect.",
    )
    parser.add_argument(
        "--engine",
        choices=("auto", "cloc", "python"),
        default=None,
        help="Counting engine to use (default: auto).",
    )
    parser.add_argument(
        "--format",
        choices=("rich", "plain", "json"),
        default="rich",
        help="Output format to use.",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable color in human-readable output.",
    )
    parser.add_argument(
        "--config",
        metavar="PATH",
        help="Read configuration from PATH instead of pyproject.toml under the inspected path.",
    )
    parser.add_argument(
        "--profile",
        metavar="NAME",
        help="Run the configured profile named NAME.",
    )
    parser.add_argument(
        "--project",
        metavar="NAME",
        action="append",
        help="Run the configured project named NAME. Repeatable; use 'all' for every project.",
    )
    parser.add_argument(
        "--total-only",
        action="store_true",
        help="Print only the selected profile total.",
    )
    parser.add_argument(
        "--top",
        metavar="N",
        type=_positive_int,
        help="Override a grouped profile top-N limit.",
    )
    parser.add_argument(
        "--composition",
        action="store_true",
        help="Print the Python composition report: lines by structural category.",
    )
    parser.add_argument(
        "--limit",
        metavar="N",
        type=_positive_int,
        help=(
            "Rows in the composition report's largest modules, classes, and functions lists "
            f"(default: {composition.DEFAULT_LIMIT}), or recent captures with --history "
            "(default: 20)."
        ),
    )
    parser.add_argument(
        "--snapshot",
        metavar="PATH",
        help="Also write the composition report as JSON to PATH.",
    )
    parser.add_argument(
        "--history", metavar="DIR", help="Show the latest saved composition runs (default: 20)."
    )
    parser.add_argument(
        "--record-history",
        metavar="DIR",
        help="Save a compact measurement of a complete single-root composition run in DIR.",
    )
    parser.add_argument(
        "--baseline",
        metavar="PATH",
        help="Compare the composition report with an earlier JSON snapshot at PATH.",
    )
    parser.add_argument(
        "--churn",
        action="store_true",
        help="Add monthly churn of Python lines from Git history to the composition report.",
    )
    parser.add_argument(
        "--size-limits",
        action="store_true",
        help="Check functions, classes, and test files against size limits and the allowlist.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="With --size-limits, exit 1 when a unit is new over its limit or grew.",
    )
    parser.add_argument(
        "--update-allowlist",
        action="store_true",
        help="With --size-limits, lower recorded sizes and drop entries that are gone or fit.",
    )
    parser.add_argument(
        "--seed-allowlist",
        action="store_true",
        help="With --size-limits, write a new allowlist from every unit over its limit.",
    )
    parser.add_argument(
        "--allowlist",
        metavar="PATH",
        help="With --size-limits, use the allowlist at PATH instead of the configured one.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Console-script entry point."""

    try:
        try:
            status = run(argv=argv)
        finally:
            # Flush here (also after ``--help``, which exits through SystemExit), where a
            # reader that closed early, such as ``head``, can still be handled.
            sys.stdout.flush()
    except BrokenPipeError:
        _discard_failed_display_stream(sys.stdout)
        return _BROKEN_PIPE_STATUS
    except KeyboardInterrupt:
        # Re-raise: the interpreter then still ends by SIGINT, which stops calling shell loops.
        sys.excepthook = _report_interrupt
        raise
    return status


def _report_interrupt(
    exception_type: type[BaseException],
    exception: BaseException,
    traceback: TracebackType | None,
) -> None:
    """Replace the traceback of an interruption by one line and any recovery notes."""

    if not issubclass(exception_type, KeyboardInterrupt):
        sys.__excepthook__(exception_type, exception, traceback)
        return
    print("slopscope: interrupted", file=sys.stderr)
    for note in getattr(exception, "__notes__", ()):
        print(display_text(f"slopscope: {note}"), file=sys.stderr)


def run(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Run the CLI with injectable streams for tests."""

    try:
        return _run(argv, stdout=stdout, stderr=stderr)
    except (
        fallback.GitDiscoveryError,
        fallback.CountingError,
        cloc.ClocParseError,
        project_module.ProjectError,
    ) as exc:
        print(display_text(f"slopscope: {exc}"), file=stderr if stderr is not None else sys.stderr)
        return 2


def _run(
    argv: Sequence[str] | None,
    *,
    stdout: TextIO | None,
    stderr: TextIO | None,
) -> int:
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.history is not None:
        allowed = {"history", "limit", "format", "no_color"}
        for name, value in vars(args).items():
            if name not in allowed and value != parser.get_default(name):
                parser.error(f"--history cannot be combined with {name.replace('_', '-')}")
        try:
            rows = composition_history.timeline(Path(args.history), args.limit or 20)
        except (ValueError, OSError) as exc:
            print(display_text(f"slopscope: could not read composition history: {exc}"), file=err)
            return 2
        if args.format == "json":
            print(json.dumps(rows, allow_nan=False), file=out)
        else:
            print(composition_history.render_timeline(rows), file=out)
        return 0
    _validate_size_limits_options(parser, args)
    _validate_composition_options(parser, args)
    selected_path = Path(args.path)
    if args.record_history is not None:
        try:
            selected_path = selected_path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            print(
                display_text(f"slopscope: could not resolve repository {selected_path}: {exc}"),
                file=err,
            )
            return 2
    if args.project is None and not selected_path.is_dir():
        print(
            display_text(f"slopscope: repository root is not a directory: {selected_path}"),
            file=err,
        )
        return 2

    try:
        slopscope_config = _load_selected_config(
            selected_path=selected_path,
            explicit_config_path=args.config,
        )
    except config_module.ConfigError as exc:
        print(display_text(f"slopscope: {exc}"), file=err)
        return 2

    if args.size_limits:
        return _run_size_limits(
            args=args,
            path=selected_path,
            slopscope_config=slopscope_config,
            out=out,
            err=err,
        )

    if args.composition:
        return _run_composition(
            args=args,
            path=selected_path,
            slopscope_config=slopscope_config,
            out=out,
            err=err,
        )

    if args.total_only and args.profile is None:
        print("slopscope: --total-only requires --profile", file=err)
        return 2

    if args.top is not None and args.profile is None:
        print("slopscope: --top requires --profile", file=err)
        return 2

    if args.project is not None and args.profile is not None:
        print("slopscope: --project cannot be combined with --profile", file=err)
        return 2

    if args.profile is not None:
        return _run_profile(
            args=args,
            path=selected_path,
            slopscope_config=slopscope_config,
            out=out,
            err=err,
        )

    engine = _select_engine(args.engine or "auto", err)
    if isinstance(engine, int):
        return engine

    if args.project is not None:
        return _run_projects(
            args=args,
            engine=engine,
            slopscope_config=slopscope_config,
            out=out,
            err=err,
        )

    report = _build_repository_report(
        path=selected_path,
        engine=engine,
        err=err,
        slopscope_config=slopscope_config,
    )
    if isinstance(report, int):
        return report

    out.write(
        render.render_report(
            report,
            output_format=args.format,
            color=not args.no_color,
            terminal_width=_terminal_width(out),
        )
    )
    return 0


def _validate_composition_options(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> None:
    if not args.composition:
        for value, flag in (
            (args.limit, "--limit"),
            (args.snapshot, "--snapshot"),
            (args.record_history, "--record-history"),
            (args.baseline, "--baseline"),
            (args.churn or None, "--churn"),
        ):
            if value is not None:
                parser.error(f"{flag} requires --composition")
        return
    if args.record_history is not None and args.project is not None:
        parser.error("--record-history requires a single repository path without --project")
    for attribute, flag in _COMPOSITION_CONFLICTS:
        value = getattr(args, attribute)
        if value is not None and value is not False:
            parser.error(f"--composition cannot be combined with {flag}")


def _validate_size_limits_options(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> None:
    if not args.size_limits:
        for value, flag in (
            (args.strict, "--strict"),
            (args.update_allowlist, "--update-allowlist"),
            (args.seed_allowlist, "--seed-allowlist"),
            (args.allowlist is not None, "--allowlist"),
        ):
            if value:
                parser.error(f"{flag} requires --size-limits")
        return
    for attribute, flag in _SIZE_LIMITS_CONFLICTS:
        value = getattr(args, attribute)
        if value is not None and value is not False:
            parser.error(f"--size-limits cannot be combined with {flag}")
    if args.update_allowlist and args.seed_allowlist:
        parser.error("--update-allowlist cannot be combined with --seed-allowlist")
    if args.allowlist is not None and args.project is not None:
        parser.error("--allowlist cannot be combined with --project; each project uses its own")


def _run_size_limits(
    *,
    args: argparse.Namespace,
    path: Path,
    slopscope_config: config_module.SlopscopeConfig,
    out: TextIO,
    err: TextIO,
) -> int:
    if args.seed_allowlist:
        action = size_limits.SEED
    elif args.update_allowlist:
        action = size_limits.UPDATE
    else:
        action = size_limits.REPORT

    rendered: SizeLimitsReport | MultiProjectSizeLimitsReport
    reports: list[SizeLimitsReport] = []
    try:
        if args.project is None:
            allowlist = (
                Path(args.allowlist)
                if args.allowlist is not None
                else _allowlist_path(path, slopscope_config)
            )
            with size_limits.allowlist_locks([allowlist], action=action) as destinations:
                report, pending = _plan_size_limits(
                    path,
                    allowlist,
                    action,
                    slopscope_config,
                    destination=destinations.get(allowlist),
                )
                if pending is not None:
                    size_limits.write_allowlist(
                        allowlist, pending, destination=destinations[allowlist]
                    )
            reports.append(report)
            rendered = report
        else:
            selected_projects = project_module.select_projects(slopscope_config, args.project)
            existing_projects, skipped_projects = project_module.partition_existing_projects(
                selected_projects
            )
            for configured_project in existing_projects:
                configured_project.verify_directory()
            for skipped_project in skipped_projects:
                print(
                    display_text(
                        f"slopscope: skipping optional project {skipped_project.name}: "
                        f"{skipped_project.path} not found"
                    ),
                    file=err,
                )
            allowlists = {
                configured_project.name: _allowlist_path(configured_project.path, slopscope_config)
                for configured_project in existing_projects
            }
            shared = _first_shared_allowlist(allowlists)
            if shared is not None and action != size_limits.REPORT:
                raise size_limits.SizeLimitsError(
                    f"projects {shared[0]} and {shared[1]} share the allowlist {shared[2]}"
                )
            with size_limits.allowlist_locks(
                list(allowlists.values()), action=action
            ) as destinations:
                # Plan every project first: all refusals happen before any allowlist is written.
                planned: list[tuple[str, SizeLimitsReport, size_limits.Units | None, Path]] = []
                for configured_project in existing_projects:
                    root = configured_project.verify_directory()
                    report, pending = _plan_size_limits(
                        root,
                        allowlists[configured_project.name],
                        action,
                        slopscope_config,
                        label=configured_project.name,
                        destination=destinations.get(allowlists[configured_project.name]),
                    )
                    configured_project.verify_directory()
                    report = dataclasses.replace(report, path=configured_project.path)
                    planned.append(
                        (
                            configured_project.name,
                            report,
                            pending,
                            allowlists[configured_project.name],
                        )
                    )
                size_limits.publish_allowlists(
                    [
                        (allowlist, pending)
                        for _, _, pending, allowlist in planned
                        if pending is not None
                    ],
                    destinations=destinations,
                    project_roots=existing_projects if action != size_limits.REPORT else (),
                )
            project_reports = [
                SizeLimitsProjectReport(name=name, report=report)
                for name, report, _pending, _allowlist in planned
            ]
            reports.extend(report for _name, report, _pending, _allowlist in planned)
            rendered = MultiProjectSizeLimitsReport(
                projects=tuple(project_reports), skipped_projects=skipped_projects
            )
    except size_limits.SizeLimitsError as exc:
        print(display_text(f"slopscope: {exc}"), file=err)
        return 2

    for report in reports:
        for failure in report.failures:
            print(
                display_text(
                    f"slopscope: could not analyze {report.path / failure.path}: {failure.error}"
                ),
                file=err,
            )
    out.write(
        size_limits_render.render_size_limits_report(
            rendered,
            output_format=args.format,
            color=not args.no_color,
            terminal_width=_terminal_width(out),
        )
    )
    if any(report.failures for report in reports):
        return 1
    if args.strict and any(report.check_failed for report in reports):
        return 1
    return 0


def _allowlist_path(root: Path, slopscope_config: config_module.SlopscopeConfig) -> Path:
    configured = slopscope_config.size_limits.allowlist or size_limits.DEFAULT_ALLOWLIST
    allowlist = Path(configured)
    return allowlist if allowlist.is_absolute() else root / allowlist


def _first_shared_allowlist(allowlists: dict[str, Path]) -> tuple[str, str, Path] | None:
    seen: dict[Path, str] = {}
    for name, allowlist in allowlists.items():
        resolved = allowlist.resolve()
        if resolved in seen:
            return seen[resolved], name, allowlist
        seen[resolved] = name
    return None


def _plan_size_limits(
    root: Path,
    allowlist: Path,
    action: str,
    slopscope_config: config_module.SlopscopeConfig,
    *,
    label: str | None = None,
    destination: size_limits.AllowlistDestination | None = None,
) -> tuple[SizeLimitsReport, size_limits.Units | None]:
    configured = slopscope_config.size_limits
    defaults = SizeLimitSettings()
    try:
        return size_limits.plan(
            root,
            allowlist_path=allowlist,
            destination=destination,
            settings=SizeLimitSettings(
                max_function_lines=configured.max_function_lines or defaults.max_function_lines,
                max_class_lines=configured.max_class_lines or defaults.max_class_lines,
                max_test_file_code_lines=configured.max_test_file_code_lines
                or defaults.max_test_file_code_lines,
            ),
            action=action,
            excluded_paths=_effective_fallback_excludes(slopscope_config),
            include_globs=slopscope_config.include_globs,
            source_dirs=slopscope_config.source_dirs,
            test_dirs=slopscope_config.test_dirs,
            max_source_bytes=slopscope_config.composition.max_source_bytes
            or composition.DEFAULT_MAX_SOURCE_BYTES,
            max_total_source_bytes=slopscope_config.composition.max_total_source_bytes,
        )
    except size_limits.SizeLimitsError as exc:
        if label is None:
            raise
        raise size_limits.SizeLimitsError(f"project {label}: {exc}") from exc


def _run_composition(
    *,
    args: argparse.Namespace,
    path: Path,
    slopscope_config: config_module.SlopscopeConfig,
    out: TextIO,
    err: TextIO,
) -> int:
    composition_config = slopscope_config.composition
    if args.limit is not None:
        limit = args.limit
    elif composition_config.limit is not None:
        limit = composition_config.limit
    else:
        limit = composition.DEFAULT_LIMIT
    baseline_path = None if args.baseline is None else Path(args.baseline)
    baseline: dict[str, Any] | None = None
    if baseline_path is not None:
        try:
            baseline = composition_baseline.load_baseline(
                baseline_path,
                expected_report_type=composition_baseline.SINGLE_REPORT_TYPE
                if args.project is None
                else composition_baseline.PROJECTS_REPORT_TYPE,
                schema_version=composition.SCHEMA_VERSION,
            )
        except composition_baseline.BaselineError as exc:
            print(display_text(f"slopscope: {exc}"), file=err)
            return 2

    roots = [path]
    if args.project is not None:
        selected_projects = project_module.select_projects(slopscope_config, args.project)
        existing_projects, skipped_projects = project_module.partition_existing_projects(
            selected_projects
        )
        if args.snapshot is not None:
            roots = [project.verify_directory() for project in existing_projects]

    snapshot_destination: _SnapshotDestination | None = None
    source_admissions: dict[Path, dict[str, _source.Admission]] = {}
    if args.snapshot is not None:
        snapshot_path = Path(args.snapshot)
        config_path = (
            Path(args.config)
            if args.config is not None
            else config_module.find_default_config_path(path)
        )
        try:
            if args.record_history is not None:
                history_dir = Path(args.record_history).resolve()
                destination = snapshot_path.parent.resolve() / snapshot_path.name
                if destination == history_dir or (
                    destination.parent == history_dir and destination.match("slopscope-*.json")
                ):
                    raise OSError("snapshot destination is reserved for composition history")
            snapshot_destination = _validate_snapshot_inputs(
                snapshot_path,
                roots,
                slopscope_config,
                config_path,
                baseline_path,
                source_admissions=source_admissions,
            )
        except OSError as exc:
            print(
                display_text(f"slopscope: could not write snapshot {snapshot_path}: {exc}"),
                file=err,
            )
            return 2

    rendered_report: CompositionReport | MultiProjectCompositionReport
    if args.project is None:
        report = _build_composition_report(
            path, slopscope_config, limit, admissions=source_admissions.get(path)
        )
        if args.churn:
            report = _with_churn(report, path, slopscope_config, err, label=None)
        if baseline is not None and baseline_path is not None:
            report = _with_baseline(report, baseline, baseline_path, err, label=None)
        for failure in report.failures:
            print(
                display_text(
                    f"slopscope: could not analyze {path / failure.path}: {failure.error}"
                ),
                file=err,
            )
        failed = bool(report.failures)
        rendered_report = (
            dataclasses.replace(report, path=Path(args.path))
            if args.record_history is not None
            else report
        )
    else:
        for skipped_project in skipped_projects:
            print(
                display_text(
                    f"slopscope: skipping optional project {skipped_project.name}: "
                    f"{skipped_project.path} not found"
                ),
                file=err,
            )

        project_reports: list[CompositionProjectReport] = []
        failed = False
        baseline_projects = (
            {} if baseline is None else composition_baseline.project_baselines(baseline)
        )
        for configured_project in existing_projects:
            root = configured_project.verify_directory()
            report = _build_composition_report(
                root,
                slopscope_config,
                limit,
                admissions=source_admissions.get(root),
            )
            if args.churn:
                report = _with_churn(
                    report,
                    root,
                    slopscope_config,
                    err,
                    label=configured_project.name,
                )
            configured_project.verify_directory()
            report = dataclasses.replace(report, path=configured_project.path)
            if baseline_path is not None:
                project_baseline = baseline_projects.get(configured_project.name)
                if project_baseline is None:
                    reason = f"project {configured_project.name} is not in the baseline"
                    print(display_text(f"slopscope: warning: {reason}"), file=err)
                    report = dataclasses.replace(
                        report,
                        baseline=composition_baseline.missing_baseline(
                            report, path=baseline_path, reason=reason
                        ),
                    )
                else:
                    report = _with_baseline(
                        report,
                        project_baseline,
                        baseline_path,
                        err,
                        label=configured_project.name,
                    )
            for failure in report.failures:
                print(
                    display_text(
                        f"slopscope: project {configured_project.name}: could not analyze "
                        f"{configured_project.path / failure.path}: {failure.error}"
                    ),
                    file=err,
                )
            failed = failed or bool(report.failures)
            project_reports.append(
                CompositionProjectReport(name=configured_project.name, report=report)
            )
        rendered_report = MultiProjectCompositionReport(
            analyzer=composition.ANALYZER_NAME,
            analyzer_version=composition.ANALYZER_VERSION,
            schema_version=composition.SCHEMA_VERSION,
            python_version=composition.python_version(),
            detectors=composition.DETECTORS,
            projects=tuple(project_reports),
            skipped_projects=skipped_projects,
        )

    published = []
    if snapshot_destination is not None and not failed:
        snapshot_path = Path(args.snapshot)
        try:
            _write_snapshot(
                snapshot_path,
                composition_render.render_composition_json(rendered_report),
                destination=snapshot_destination,
            )
        except _SnapshotDurabilityError as exc:
            print(display_text(f"slopscope: {exc}"), file=err)
            return 2
        except OSError as exc:
            print(
                display_text(f"slopscope: could not write snapshot {snapshot_path}: {exc}"),
                file=err,
            )
            return 2

        published.append(f"snapshot {snapshot_path} published")

    if (
        args.record_history is not None
        and not failed
        and isinstance(rendered_report, CompositionReport)
    ):
        try:
            record = composition_history.record_run(
                Path(args.record_history), rendered_report, root=path
            )
        except (ValueError, OSError) as exc:
            detail = "; ".join([*published, f"could not record composition history: {exc}"])
            print(display_text(f"slopscope: {detail}"), file=err)
            return 2
        published.append(f"history record {record} published")

    try:
        out.write(
            composition_render.render_composition_report(
                rendered_report,
                output_format=args.format,
                color=not args.no_color,
                terminal_width=_terminal_width(out),
            )
        )
        if published:
            out.flush()
    except Exception as exc:
        if not published:
            raise
        if isinstance(exc, OSError):
            _discard_failed_display_stream(out)
        print(
            display_text(
                f"slopscope: {'; '.join(published)}; could not display composition report: {exc}"
            ),
            file=err,
        )
        return 2
    return 1 if failed else 0


def _terminal_width(stream: TextIO) -> int | None:
    """Return the columns of an interactive display; files and pipes keep the fixed width."""

    return shutil.get_terminal_size().columns if stream.isatty() else None


def _discard_failed_display_stream(stream: TextIO) -> None:
    """Point a failed display descriptor at devnull so interpreter exit cannot retry it.

    Without this, CPython flushes the still-buffered report again at shutdown, prints
    ``Exception ignored ... BrokenPipeError`` and replaces the exit status with 120.
    """

    try:
        descriptor = stream.fileno()
    except (AttributeError, OSError, ValueError):
        return
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
    except OSError:
        return
    try:
        os.dup2(devnull, descriptor)
    except OSError:
        pass
    finally:
        os.close(devnull)


@dataclasses.dataclass(frozen=True)
class _SnapshotDestination:
    target: Path
    identity: tuple[int, int] | None
    parent_identity: tuple[int, int] | None
    generation: tuple[int, ...] | None


_SNAPSHOT_LOCK_TIMEOUT_SECONDS = 10.0
_SNAPSHOT_LOCK_POLL_SECONDS = 0.05


def _snapshot_identity(path: Path) -> tuple[int, int] | None:
    try:
        metadata = path.stat()
    except FileNotFoundError:
        return None
    return metadata.st_dev, metadata.st_ino


def _snapshot_generation(path: Path) -> tuple[int, ...] | None:
    """Identity plus size and change timestamps, so in-place edits are detected."""
    try:
        metadata = path.stat()
    except FileNotFoundError:
        return None
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _resolved_snapshot(path: Path) -> Path:
    try:
        return path.resolve()
    except RuntimeError as exc:
        raise OSError(errno.ELOOP, "snapshot path contains a symlink loop", str(path)) from exc


def _validate_snapshot_inputs(
    snapshot: Path,
    roots: Sequence[Path],
    slopscope_config: config_module.SlopscopeConfig,
    config_path: Path | None,
    baseline_path: Path | None,
    *,
    source_admissions: dict[Path, dict[str, _source.Admission]] | None = None,
) -> _SnapshotDestination:
    """Refuse input aliases and optionally retain the admissions checked by preflight."""
    target = _resolved_snapshot(snapshot)
    generation = _snapshot_generation(target)
    identity = None if generation is None else (generation[0], generation[1])
    destination = _SnapshotDestination(
        target, identity, _snapshot_identity(target.parent), generation
    )

    for input_path in (config_path, baseline_path):
        if input_path is None:
            continue
        if target == _resolved_snapshot(input_path) or (
            identity is not None and identity == _snapshot_identity(input_path)
        ):
            raise OSError(f"snapshot {snapshot} aliases input {input_path}")

    for root in dict.fromkeys(roots):
        resolved_root = _resolved_snapshot(root)
        admissions: dict[str, _source.Admission] = {}
        composition.discover_python_files(
            root,
            excluded_paths=_effective_fallback_excludes(slopscope_config),
            include_globs=slopscope_config.include_globs,
            admissions=admissions,
        )
        for relative_path, admission in admissions.items():
            source = admission[-1]
            if target == resolved_root / relative_path or identity == (
                source.st_dev,
                source.st_ino,
            ):
                raise OSError(f"snapshot {snapshot} aliases input {root / relative_path}")
        if source_admissions is not None:
            source_admissions[root] = admissions
    return destination


def _verify_snapshot_destination(path: Path, destination: _SnapshotDestination) -> None:
    if (
        _resolved_snapshot(path) != destination.target
        or _snapshot_generation(destination.target) != destination.generation
        or _snapshot_identity(destination.target.parent) != destination.parent_identity
    ):
        raise OSError(f"snapshot target changed after preflight: {path}")


class _SnapshotDurabilityError(OSError):
    """Replacement committed, but directory synchronization did not confirm durability."""


@contextlib.contextmanager
def _snapshot_lock(target: Path) -> Iterator[None]:
    # Never unlink: waiters must all acquire the same kernel lock inode.
    lock = target.with_name(f".{target.name}.lock")
    if not hasattr(os, "O_NOFOLLOW"):
        raise OSError("snapshot locks require O_NOFOLLOW")
    parent_identity = _snapshot_identity(target.parent)
    descriptor = os.open(
        lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0), 0o600
    )
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("snapshot lock must be a single-link regular file")
        _acquire_snapshot_lock(descriptor, lock)
        info, named = os.fstat(descriptor), lock.lstat()
        if (
            _snapshot_identity(target.parent) != parent_identity
            or not stat.S_ISREG(named.st_mode)
            or named.st_nlink != 1
            or info.st_nlink != 1
            or (named.st_dev, named.st_ino) != (info.st_dev, info.st_ino)
        ):
            raise OSError("snapshot lock changed while waiting")
        yield
    finally:
        os.close(descriptor)


def _acquire_snapshot_lock(descriptor: int, lock: Path) -> None:
    """Wait for the writer lock until a monotonic deadline instead of blocking forever."""
    import fcntl

    deadline = time.monotonic() + _SNAPSHOT_LOCK_TIMEOUT_SECONDS
    while True:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OSError(
                    f"snapshot lock busy: another writer held {lock.name} for more than "
                    f"{_SNAPSHOT_LOCK_TIMEOUT_SECONDS:g} s; retry when it finishes",
                ) from None
            time.sleep(min(_SNAPSHOT_LOCK_POLL_SECONDS, remaining))


def _write_snapshot(path: Path, text: str, *, destination: _SnapshotDestination) -> None:
    """Publish under a stable kernel lock, then synchronize the directory entry."""
    content = text.encode("utf-8")
    if len(content) > composition_baseline.MAX_BASELINE_BYTES:
        raise OSError(f"snapshot {path} exceeds {composition_baseline.MAX_BASELINE_BYTES} bytes")
    with _snapshot_lock(destination.target):
        _publish_snapshot(path, content, destination=destination)


def _publish_snapshot(path: Path, content: bytes, *, destination: _SnapshotDestination) -> None:
    _verify_snapshot_destination(path, destination)
    target = destination.target
    temporary: Path | None = None
    directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            metadata = target.stat()
        except FileNotFoundError:
            mode = None
        else:
            if not stat.S_ISREG(metadata.st_mode):
                raise OSError("snapshot destination must be a regular file")
            mode = stat.S_IMODE(metadata.st_mode)
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=target.parent, prefix=f".{target.name}.", delete=False
        ) as handle:
            temporary = Path(handle.name)
            written = handle.write(content)
            if written != len(content):
                raise OSError(
                    f"short write staging snapshot: wrote {written} of {len(content)} bytes"
                )
            handle.flush()
            if mode is not None:
                os.chmod(temporary, mode)
            os.fsync(handle.fileno())
        _verify_snapshot_destination(path, destination)
        os.replace(temporary, target)
        temporary = None
        try:
            os.fsync(directory)
        except OSError as exc:
            raise _SnapshotDurabilityError(
                f"snapshot {path} published; durability unconfirmed: {exc}"
            ) from exc
    finally:
        os.close(directory)
        if temporary is not None:
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)


def _with_churn(
    report: CompositionReport,
    path: Path,
    slopscope_config: config_module.SlopscopeConfig,
    err: TextIO,
    *,
    label: str | None,
) -> CompositionReport:
    composition_config = slopscope_config.composition
    churn = composition_churn.collect_churn(
        path,
        ref=composition_config.churn_branch or composition_churn.DEFAULT_REF,
        months=composition_config.churn_months or composition_churn.DEFAULT_MONTHS,
        excluded_paths=_effective_fallback_excludes(slopscope_config),
        include_globs=slopscope_config.include_globs,
        source_dirs=slopscope_config.source_dirs,
        test_dirs=slopscope_config.test_dirs,
    )
    if churn.status != "ok":
        prefix = "slopscope: " if label is None else f"slopscope: project {label}: "
        print(display_text(f"{prefix}skipping churn: {churn.reason}"), file=err)
    return dataclasses.replace(report, churn=churn)


def _with_baseline(
    report: CompositionReport,
    baseline: dict[str, Any],
    baseline_path: Path,
    err: TextIO,
    *,
    label: str | None,
) -> CompositionReport:
    comparison = composition_baseline.compare(report, baseline, path=baseline_path)
    prefix = "slopscope: warning: " if label is None else f"slopscope: warning: project {label}: "
    for warning in comparison.warnings:
        print(display_text(f"{prefix}{warning}"), file=err)
    return dataclasses.replace(report, baseline=comparison)


def _build_composition_report(
    path: Path,
    slopscope_config: config_module.SlopscopeConfig,
    limit: int,
    *,
    admissions: Mapping[str, _source.Admission] | None = None,
) -> CompositionReport:
    composition_config = slopscope_config.composition
    return composition.build_composition_report(
        path,
        excluded_paths=_effective_fallback_excludes(slopscope_config),
        include_globs=slopscope_config.include_globs,
        source_dirs=slopscope_config.source_dirs,
        test_dirs=slopscope_config.test_dirs,
        named_areas=slopscope_config.areas,
        limit=limit,
        min_duplicate_tokens=composition_config.min_duplicate_tokens
        or composition_duplication.DEFAULT_MIN_TOKENS,
        max_source_bytes=composition_config.max_source_bytes
        or composition.DEFAULT_MAX_SOURCE_BYTES,
        max_total_source_bytes=composition_config.max_total_source_bytes,
        max_source_tokens=composition_config.max_source_tokens,
        max_total_tokens=composition_config.max_total_tokens,
        max_total_anchors=composition_config.max_total_anchors,
        admissions=admissions,
        semantic_settings=composition_semantics.SemanticSettings.configured(
            qt_modules=composition_config.qt_modules,
            logging_patterns=composition_config.logging_patterns,
            compat_markers=composition_config.compat_markers,
        ),
    )


def _select_engine(requested_engine: str, err: TextIO) -> str | int:
    if requested_engine == "python":
        return "python"

    cloc_available = cloc.is_cloc_available()
    if requested_engine == "cloc" and not cloc_available:
        print(
            "slopscope: cloc engine requested, but cloc was not found on PATH",
            file=err,
        )
        return 2

    if requested_engine == "auto" and not cloc_available:
        return "python"
    return "cloc"


def _run_projects(
    *,
    args: argparse.Namespace,
    engine: str,
    slopscope_config: config_module.SlopscopeConfig,
    out: TextIO,
    err: TextIO,
) -> int:
    selected_projects = project_module.select_projects(slopscope_config, args.project)
    existing_projects, skipped_projects = project_module.partition_existing_projects(
        selected_projects
    )

    for skipped_project in skipped_projects:
        print(
            display_text(
                f"slopscope: skipping optional project {skipped_project.name}: "
                f"{skipped_project.path} not found"
            ),
            file=err,
        )

    project_reports: list[ProjectReport] = []
    for configured_project in existing_projects:
        root = configured_project.verify_directory()
        report = _build_repository_report(
            path=root,
            engine=engine,
            err=err,
            slopscope_config=slopscope_config,
        )
        configured_project.verify_directory()
        if isinstance(report, int):
            print(display_text(f"slopscope: project {configured_project.name} failed"), file=err)
            return report
        project_reports.append(
            ProjectReport(
                name=configured_project.name,
                report=dataclasses.replace(report, path=configured_project.path),
            )
        )

    multi_project_report = project_module.build_multi_project_report(
        engine=engine,
        project_reports=project_reports,
        skipped_projects=skipped_projects,
    )
    out.write(
        render.render_report(
            multi_project_report,
            output_format=args.format,
            color=not args.no_color,
            terminal_width=_terminal_width(out),
        )
    )
    return 0


def _build_repository_report(
    *,
    path: Path,
    engine: str,
    err: TextIO,
    slopscope_config: config_module.SlopscopeConfig,
) -> RepositoryReport | int:
    if engine == "python":
        return _build_python_report(path, slopscope_config)
    return _build_cloc_report(path, err, slopscope_config)


def _run_profile(
    *,
    args: argparse.Namespace,
    path: Path,
    slopscope_config: config_module.SlopscopeConfig,
    out: TextIO,
    err: TextIO,
) -> int:
    try:
        selected_profile, group = profile._find_prepared_profile(slopscope_config, args.profile)
    except profile.ProfileError as exc:
        print(display_text(f"slopscope: {exc}"), file=err)
        return 2

    if selected_profile.physical_lines or args.engine == "python":
        profile_engine = "python"
    elif args.engine == "cloc":
        if not cloc.is_cloc_available():
            print(
                "slopscope: cloc engine requested, but cloc was not found on PATH",
                file=err,
            )
            return 2
        profile_engine = "cloc"
    elif cloc.is_cloc_available():
        profile_engine = "cloc"
    else:
        profile_engine = "python"

    try:
        report = profile._build_prepared_profile_report(
            path=path,
            slopscope_config=slopscope_config,
            selected_profile=selected_profile,
            group=group,
            engine=profile_engine,
            top=args.top,
        )
    except profile.ProfileError as exc:
        print(display_text(f"slopscope: {exc}"), file=err)
        return 2
    except profile.ProfileCountError as exc:
        print(display_text(exc), file=err)
        return exc.returncode

    if args.total_only:
        out.write(f"{report.total}\n")
    else:
        out.write(
            render.render_report(
                report,
                output_format=args.format,
                color=not args.no_color,
                terminal_width=_terminal_width(out),
            )
        )
    return 0


def _print_language_summary(report: LanguageSummaryReport, out: TextIO) -> None:
    """Render a plain report from a language-only report for old internal callers."""

    aggregate = FileAggregateReport(
        source_tests=classify.aggregate_source_tests(()),
        area_rows=(),
        directory_rows=(),
    )
    repository_report = RepositoryReport.from_reports(
        language_report=report,
        aggregate_report=aggregate,
    )
    out.write(render.render_plain(repository_report))


def _load_selected_config(
    *,
    selected_path: Path,
    explicit_config_path: str | None,
) -> config_module.SlopscopeConfig:
    if explicit_config_path is not None:
        return config_module.load_config_from_pyproject(Path(explicit_config_path))
    return config_module.load_config(config_module.find_default_config_path(selected_path))


def _build_python_report(
    path: Path, slopscope_config: config_module.SlopscopeConfig
) -> RepositoryReport:
    file_rows = fallback.build_file_rows(
        path,
        excluded_paths=_effective_fallback_excludes(slopscope_config),
        include_globs=slopscope_config.include_globs,
        include_languages=slopscope_config.include_languages,
        exclude_languages=slopscope_config.exclude_languages,
    )
    language_report = fallback.build_language_summary_from_file_rows(
        path=path,
        file_rows=file_rows,
    )
    aggregate_report = _build_aggregate_report(file_rows, slopscope_config)
    return RepositoryReport.from_reports(
        language_report=language_report,
        aggregate_report=aggregate_report,
    )


def _build_cloc_report(
    path: Path,
    err: TextIO,
    slopscope_config: config_module.SlopscopeConfig,
) -> RepositoryReport | int:
    file_result = cloc.run_file_summary(path.resolve())
    if file_result.returncode != 0:
        message = file_result.stderr.strip() or "cloc file summary failed without stderr output"
        print(display_text(message), file=err)
        return file_result.returncode

    raw_file_rows = cloc.parse_file_summary_csv(file_result.stdout, root=path)
    if not raw_file_rows:
        print(display_text(cloc.no_file_rows_message(path)), file=err)
        return 1
    file_rows = _filter_file_rows(raw_file_rows, path=path, slopscope_config=slopscope_config)
    language_rows = _language_rows_from_file_rows(file_rows)

    language_report = LanguageSummaryReport.from_rows(
        engine="cloc",
        path=path,
        language_rows=language_rows,
    )
    aggregate_report = _build_aggregate_report(file_rows, slopscope_config)
    return RepositoryReport.from_reports(
        language_report=language_report,
        aggregate_report=aggregate_report,
    )


def _build_aggregate_report(
    file_rows: Sequence[FileRow],
    slopscope_config: config_module.SlopscopeConfig,
) -> FileAggregateReport:
    return classify.build_file_aggregate_report(
        file_rows,
        source_dirs=slopscope_config.source_dirs,
        test_dirs=slopscope_config.test_dirs,
        named_areas=slopscope_config.areas,
        nested_bucket_dirs=slopscope_config.nested_bucket_dirs,
    )


def _filter_file_rows(
    file_rows: Sequence[FileRow],
    *,
    path: Path,
    slopscope_config: config_module.SlopscopeConfig,
) -> tuple[FileRow, ...]:
    return tuple(
        _normalize_file_row(row, root=path)
        for row in file_rows
        if _language_is_included(row.language, slopscope_config)
        and not _row_is_excluded(row, path=path, slopscope_config=slopscope_config)
        and (
            not slopscope_config.include_globs
            or fallback.matches_include_globs(
                paths.row_filter_path(row.path, root=path), slopscope_config.include_globs
            )
        )
    )


def _normalize_file_row(row: FileRow, *, root: Path) -> FileRow:
    normalized_path = paths.row_filter_path(row.path, root=root)
    if str(normalized_path) == row.path:
        return row
    return FileRow(
        language=row.language,
        path=normalized_path.as_posix(),
        blank=row.blank,
        comment=row.comment,
        code=row.code,
    )


def _language_rows_from_file_rows(file_rows: Sequence[FileRow]) -> tuple[LanguageRow, ...]:
    totals: dict[str, tuple[int, int, int, int]] = {}
    for row in file_rows:
        files, blank, comment, code = totals.get(row.language, (0, 0, 0, 0))
        totals[row.language] = (
            files + 1,
            blank + row.blank,
            comment + row.comment,
            code + row.code,
        )

    rows = [
        LanguageRow(language=language, files=files, blank=blank, comment=comment, code=code)
        for language, (files, blank, comment, code) in totals.items()
    ]
    rows.sort(key=lambda row: (-row.code, row.language))
    return _language_rows_with_sum(tuple(rows))


def _language_rows_with_sum(language_rows: Sequence[LanguageRow]) -> tuple[LanguageRow, ...]:
    rows = tuple(language_rows)
    if not rows:
        return ()
    return (
        *rows,
        LanguageRow(
            language="SUM",
            files=sum(row.files for row in rows),
            blank=sum(row.blank for row in rows),
            comment=sum(row.comment for row in rows),
            code=sum(row.code for row in rows),
        ),
    )


def _language_is_included(
    language: str,
    slopscope_config: config_module.SlopscopeConfig,
) -> bool:
    if slopscope_config.include_languages and language not in slopscope_config.include_languages:
        return False
    return language not in slopscope_config.exclude_languages


def _row_is_excluded(
    row: FileRow,
    *,
    path: Path,
    slopscope_config: config_module.SlopscopeConfig,
) -> bool:
    if not slopscope_config.exclude_dirs:
        return False
    return fallback.is_excluded_path(
        paths.row_filter_path(row.path, root=path), slopscope_config.exclude_dirs
    )


def _effective_fallback_excludes(
    slopscope_config: config_module.SlopscopeConfig,
) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            (*sorted(fallback.DEFAULT_EXCLUDED_PATH_SEGMENTS), *slopscope_config.exclude_dirs)
        )
    )


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a positive integer") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed
