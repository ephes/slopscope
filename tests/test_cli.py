from __future__ import annotations

import io
import json
import os
import re
import signal
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

import pytest

from slopscope import cli, cloc, config, fallback, project
from slopscope.report import (
    FileAggregateReport,
    FileRow,
    LanguageRow,
    LanguageSummaryReport,
    SkippedProject,
)


def run_with_closed_stdout(*arguments: str) -> subprocess.CompletedProcess[str]:
    read_end, write_end = os.pipe()
    os.close(read_end)
    try:
        return subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; from slopscope import cli; sys.exit(cli.main(sys.argv[1:]))",
                *arguments,
            ],
            stdout=write_end,
            stderr=subprocess.PIPE,
            text=True,
            timeout=60,
            check=False,
        )
    finally:
        os.close(write_end)


@pytest.mark.skipif(os.name != "posix", reason="POSIX pipes")
@pytest.mark.parametrize("files", [1, 2000])
def test_closed_stdout_pipe_ends_quietly(tmp_path: Path, files: int) -> None:
    # The small report stays buffered until the final flush, the large one fails while writing.
    for index in range(files):
        directory = tmp_path / f"directory-{index}"
        directory.mkdir()
        (directory / "app.py").write_text("x = 1\n", encoding="utf-8")
    completed = run_with_closed_stdout("--engine", "python", "--format", "json", str(tmp_path))

    assert completed.stderr == ""
    assert completed.returncode == 141


@pytest.mark.skipif(os.name != "posix", reason="POSIX pipes")
def test_help_on_closed_stdout_pipe_ends_quietly() -> None:
    completed = run_with_closed_stdout("--help")

    assert completed.stderr == ""
    assert completed.returncode == 141


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
def test_interrupt_ends_without_traceback_and_by_signal() -> None:
    program = (
        "import sys; from slopscope import cli\n"
        "def interrupted(argv=None):\n"
        "    error = KeyboardInterrupt()\n"
        "    error.add_note('retained backup size-limits.json.backup')\n"
        "    raise error\n"
        "cli.run = interrupted; sys.exit(cli.main([]))"
    )
    completed = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, timeout=60, check=False
    )

    assert completed.stdout == ""
    assert completed.stderr == (
        "slopscope: interrupted\nslopscope: retained backup size-limits.json.backup\n"
    )
    assert completed.returncode == -signal.SIGINT


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize("mode", [[], ["--composition"], ["--size-limits"]])
@pytest.mark.parametrize(("columns", "expected"), [("40", 80), ("80", 80), ("90", 90)])
def test_rich_tables_fit_the_terminal_and_keep_full_names(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: list[str],
    columns: str,
    expected: int,
) -> None:
    pytest.importorskip("rich")
    monkeypatch.setenv("COLUMNS", columns)
    package = "package_" * 12 + "end"
    source = tmp_path / "src" / package / "module.py"
    source.parent.mkdir(parents=True)
    source.write_text("def long():\n" + "    x = 1\n" * 200, encoding="utf-8")
    arguments = [*(mode or ["--engine", "python"]), str(tmp_path)]

    def tables(stream: io.StringIO) -> list[str]:
        assert cli.run(arguments, stdout=stream, stderr=io.StringIO()) == 0
        text = re.sub(r"\x1b\[[0-9;]*m", "", stream.getvalue())
        return [line for line in text.splitlines() if line.startswith(("┏", "│", "└"))]

    narrow = tables(_Terminal())
    assert max(map(len, narrow)) == expected
    names = "".join(line[1:].partition("│")[0].strip() for line in narrow)
    if mode == ["--size-limits"]:
        names = "".join(line.rstrip("│").rpartition("│")[2].strip() for line in narrow)
    assert package in names
    # Files and pipes keep the fixed width, whatever COLUMNS says.
    assert max(map(len, tables(io.StringIO()))) == (120 if mode else 100)


def test_cli_smoke_with_cloc_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_is_cloc_available() -> bool:
        return True

    def fake_run_language_summary(_path: Path | str) -> cloc.ClocResult:
        return cloc.ClocResult(
            returncode=0,
            stdout="language,filename,blank,comment,code\nPython,1,2,3,4\nSUM,1,2,3,4\n",
            stderr="",
        )

    def fake_run_file_summary(_path: Path | str) -> cloc.ClocResult:
        return cloc.ClocResult(
            returncode=0,
            stdout="language,filename,blank,comment,code\nPython,src/app.py,2,3,4\n",
            stderr="",
        )

    monkeypatch.setattr("slopscope.cli.cloc.is_cloc_available", fake_is_cloc_available)
    monkeypatch.setattr("slopscope.cli.cloc.run_language_summary", fake_run_language_summary)
    monkeypatch.setattr("slopscope.cli.cloc.run_file_summary", fake_run_file_summary)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(["--engine", "cloc", "--format", "plain"], stdout=stdout, stderr=stderr)

    assert exit_code == 0
    assert "Python" in stdout.getvalue()
    assert "SUM" in stdout.getvalue()
    assert "Repository Areas" in stdout.getvalue()
    assert stderr.getvalue() == ""


def test_cli_help_includes_profile_options() -> None:
    help_text = cli.build_parser().format_help()

    assert "--project NAME" in help_text
    assert "--profile NAME" in help_text
    assert "--total-only" in help_text
    assert "--top N" in help_text


def test_cli_project_name_selects_configured_project_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.projects]]
name = "frontend"
path = "frontend"
""".strip(),
        encoding="utf-8",
    )
    seen_paths: list[Path] = []

    def fake_build_file_rows(path: Path | str, **_kwargs: object) -> list[FileRow]:
        seen_paths.append(Path(path))
        return [FileRow(language="Python", path="src/app.py", blank=0, comment=0, code=4)]

    monkeypatch.setattr("slopscope.cli.fallback.build_file_rows", fake_build_file_rows)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        [
            "--config",
            str(config_path),
            "--project",
            "frontend",
            "--engine",
            "python",
            "--format",
            "json",
        ],
        stdout=stdout,
        stderr=stderr,
    )

    data = json.loads(stdout.getvalue())
    assert exit_code == 0
    assert seen_paths == [frontend.resolve()]
    assert data["projects"][0]["name"] == "frontend"
    assert data["snapshot_rows"][0]["code"] == 4
    assert stderr.getvalue() == ""


def test_cli_project_all_selects_all_configured_projects(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    frontend = tmp_path / "frontend"
    backend = tmp_path / "backend"
    frontend.mkdir()
    backend.mkdir()
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.projects]]
name = "frontend"
path = "frontend"

[[tool.slopscope.projects]]
name = "backend"
path = "backend"
""".strip(),
        encoding="utf-8",
    )

    def fake_build_file_rows(path: Path | str, **_kwargs: object) -> list[FileRow]:
        name = Path(path).name
        code = 4 if name == "frontend" else 6
        return [FileRow(language="Python", path="src/app.py", blank=0, comment=0, code=code)]

    monkeypatch.setattr("slopscope.cli.fallback.build_file_rows", fake_build_file_rows)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        [
            "--config",
            str(config_path),
            "--project",
            "all",
            "--engine",
            "python",
            "--format",
            "json",
        ],
        stdout=stdout,
        stderr=stderr,
    )

    data = json.loads(stdout.getvalue())
    assert exit_code == 0
    assert [project["name"] for project in data["projects"]] == ["frontend", "backend"]
    assert [row["code"] for row in data["snapshot_rows"]] == [4, 6]
    assert stderr.getvalue() == ""


def test_cli_project_repeatable_selection_uses_config_order(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    frontend = tmp_path / "frontend"
    backend = tmp_path / "backend"
    docs = tmp_path / "docs"
    frontend.mkdir()
    backend.mkdir()
    docs.mkdir()
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.projects]]
name = "frontend"
path = "frontend"

[[tool.slopscope.projects]]
name = "backend"
path = "backend"

[[tool.slopscope.projects]]
name = "docs"
path = "docs"
""".strip(),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "slopscope.cli.fallback.build_file_rows",
        lambda _path, **_kwargs: [
            FileRow(language="Python", path="src/app.py", blank=0, comment=0, code=4)
        ],
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        [
            "--config",
            str(config_path),
            "--project",
            "docs",
            "--project",
            "frontend",
            "--engine",
            "python",
            "--format",
            "json",
        ],
        stdout=stdout,
        stderr=stderr,
    )

    data = json.loads(stdout.getvalue())
    assert exit_code == 0
    assert [project["name"] for project in data["projects"]] == ["frontend", "docs"]
    assert stderr.getvalue() == ""


def test_cli_project_unknown_name_returns_usage_error(tmp_path: Path) -> None:
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.projects]]
name = "frontend"
path = "frontend"
""".strip(),
        encoding="utf-8",
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--config", str(config_path), "--project", "backend", "--engine", "python"],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 2
    assert stdout.getvalue() == ""
    assert "slopscope: no configured project named 'backend'" in stderr.getvalue()


def test_cli_project_without_configured_projects_returns_usage_error(tmp_path: Path) -> None:
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--project", "frontend", "--engine", "python", str(tmp_path)],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 2
    assert stdout.getvalue() == ""
    assert "slopscope: no configured project named 'frontend'" in stderr.getvalue()


def test_cli_project_required_missing_path_fails(tmp_path: Path) -> None:
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.projects]]
name = "backend"
path = "backend"
""".strip(),
        encoding="utf-8",
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--config", str(config_path), "--project", "backend", "--engine", "python"],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 2
    assert stdout.getvalue() == ""
    assert "slopscope: project backend path not found:" in stderr.getvalue()


def test_cli_project_optional_missing_path_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.projects]]
name = "frontend"
path = "frontend"

[[tool.slopscope.projects]]
name = "docs"
path = "docs"
optional = true
""".strip(),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "slopscope.cli.fallback.build_file_rows",
        lambda _path, **_kwargs: [
            FileRow(language="Python", path="src/app.py", blank=0, comment=0, code=4)
        ],
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        [
            "--config",
            str(config_path),
            "--project",
            "all",
            "--engine",
            "python",
            "--format",
            "json",
        ],
        stdout=stdout,
        stderr=stderr,
    )

    data = json.loads(stdout.getvalue())
    assert exit_code == 0
    assert [project["name"] for project in data["projects"]] == ["frontend"]
    assert data["skipped_projects"] == [
        {
            "name": "docs",
            "path": str((tmp_path / "docs").resolve()),
            "reason": "missing optional project path",
        }
    ]
    assert "slopscope: skipping optional project docs:" in stderr.getvalue()


def test_cli_project_all_optional_missing_paths_render_json_success(tmp_path: Path) -> None:
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.projects]]
name = "docs"
path = "docs"
optional = true
""".strip(),
        encoding="utf-8",
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        [
            "--config",
            str(config_path),
            "--project",
            "all",
            "--engine",
            "python",
            "--format",
            "json",
        ],
        stdout=stdout,
        stderr=stderr,
    )

    data = json.loads(stdout.getvalue())
    assert exit_code == 0
    assert data["projects"] == []
    assert data["snapshot_rows"] == []
    assert data["skipped_projects"] == [
        {
            "name": "docs",
            "path": str((tmp_path / "docs").resolve()),
            "reason": "missing optional project path",
        }
    ]
    assert "slopscope: skipping optional project docs:" in stderr.getvalue()


def test_cli_project_with_profile_is_usage_error(tmp_path: Path) -> None:
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.projects]]
name = "frontend"
path = "frontend"

[[tool.slopscope.profiles]]
name = "yaml"
include_languages = ["YAML"]
""".strip(),
        encoding="utf-8",
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--config", str(config_path), "--project", "frontend", "--profile", "yaml"],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 2
    assert stdout.getvalue() == ""
    assert "slopscope: --project cannot be combined with --profile" in stderr.getvalue()


def test_cli_project_plain_output_includes_snapshot(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.projects]]
name = "frontend"
path = "frontend"
""".strip(),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "slopscope.cli.fallback.build_file_rows",
        lambda _path, **_kwargs: [
            FileRow(language="Python", path="src/app.py", blank=0, comment=0, code=4)
        ],
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        [
            "--config",
            str(config_path),
            "--project",
            "frontend",
            "--engine",
            "python",
            "--format",
            "plain",
        ],
        stdout=stdout,
        stderr=stderr,
    )

    output = stdout.getvalue()
    assert exit_code == 0
    assert "Slopscope Projects" in output
    assert "Project Snapshot" in output
    assert "Per-Project Reports" in output
    assert "Project: frontend" in output
    assert stderr.getvalue() == ""


def test_cli_project_cloc_engine_uses_cloc_for_each_project(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    frontend = tmp_path / "frontend"
    backend = tmp_path / "backend"
    frontend.mkdir()
    backend.mkdir()
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.projects]]
name = "frontend"
path = "frontend"

[[tool.slopscope.projects]]
name = "backend"
path = "backend"
""".strip(),
        encoding="utf-8",
    )
    language_calls: list[Path] = []
    file_calls: list[Path] = []

    def fake_run_language_summary(path: Path | str) -> cloc.ClocResult:
        language_calls.append(Path(path))
        return cloc.ClocResult(
            returncode=0,
            stdout="language,filename,blank,comment,code\nPython,1,0,0,10\nSUM,1,0,0,10\n",
            stderr="",
        )

    def fake_run_file_summary(path: Path | str) -> cloc.ClocResult:
        file_calls.append(Path(path))
        return cloc.ClocResult(
            returncode=0,
            stdout="language,filename,blank,comment,code\nPython,src/app.py,0,0,10\n",
            stderr="",
        )

    monkeypatch.setattr("slopscope.cli.cloc.is_cloc_available", lambda: True)
    monkeypatch.setattr("slopscope.cli.cloc.run_language_summary", fake_run_language_summary)
    monkeypatch.setattr("slopscope.cli.cloc.run_file_summary", fake_run_file_summary)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        [
            "--config",
            str(config_path),
            "--project",
            "all",
            "--engine",
            "cloc",
            "--format",
            "json",
        ],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 0
    assert language_calls == []
    assert file_calls == [frontend.resolve(), backend.resolve()]
    assert json.loads(stdout.getvalue())["engine"] == "cloc"
    assert stderr.getvalue() == ""


def test_cli_project_cloc_engine_normalizes_absolute_file_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Regression: configured projects can invoke cloc with an absolute root, and
    # cloc may echo absolute by-file paths that still need repo-relative buckets.
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    (frontend / "src").mkdir()
    (frontend / "tests").mkdir()
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.projects]]
name = "frontend"
path = "frontend"
""".strip(),
        encoding="utf-8",
    )

    def fake_run_language_summary(_path: Path | str) -> cloc.ClocResult:
        return cloc.ClocResult(
            returncode=0,
            stdout="language,filename,blank,comment,code\nPython,2,0,0,10\nSUM,2,0,0,10\n",
            stderr="",
        )

    def fake_run_file_summary(_path: Path | str) -> cloc.ClocResult:
        return cloc.ClocResult(
            returncode=0,
            stdout=(
                "language,filename,blank,comment,code\n"
                f"Python,{frontend / 'src' / 'app.py'},0,0,7\n"
                f"Python,{frontend / 'tests' / 'test_app.py'},0,0,3\n"
            ),
            stderr="",
        )

    monkeypatch.setattr("slopscope.cli.cloc.is_cloc_available", lambda: True)
    monkeypatch.setattr("slopscope.cli.cloc.run_language_summary", fake_run_language_summary)
    monkeypatch.setattr("slopscope.cli.cloc.run_file_summary", fake_run_file_summary)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        [
            "--config",
            str(config_path),
            "--project",
            "frontend",
            "--engine",
            "cloc",
            "--format",
            "json",
        ],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 0
    data = json.loads(stdout.getvalue())
    report = data["projects"][0]["report"]
    assert report["source_test_summary"] == {
        "source_files": 1,
        "source_code": 7,
        "test_files": 1,
        "test_code": 3,
    }
    assert report["directory_rows"] == [
        {"name": "src", "files": 1, "code": 7},
        {"name": "tests", "files": 1, "code": 3},
    ]
    assert stderr.getvalue() == ""


def test_cli_project_cloc_engine_fails_when_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.projects]]
name = "frontend"
path = "frontend"
""".strip(),
        encoding="utf-8",
    )
    monkeypatch.setattr("slopscope.cli.cloc.is_cloc_available", lambda: False)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--config", str(config_path), "--project", "frontend", "--engine", "cloc"],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 2
    assert stdout.getvalue() == ""
    assert "cloc engine requested, but cloc was not found" in stderr.getvalue()


def test_cli_project_cloc_failure_includes_project_context(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    frontend = tmp_path / "frontend"
    backend = tmp_path / "backend"
    frontend.mkdir()
    backend.mkdir()
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.projects]]
name = "frontend"
path = "frontend"

[[tool.slopscope.projects]]
name = "backend"
path = "backend"
""".strip(),
        encoding="utf-8",
    )

    def fake_run_file_summary(path: Path | str) -> cloc.ClocResult:
        if Path(path).name == "backend":
            return cloc.ClocResult(returncode=7, stdout="", stderr="cloc exploded\n")
        return cloc.ClocResult(
            returncode=0,
            stdout="language,filename,blank,comment,code\nPython,src/app.py,0,0,10\n",
            stderr="",
        )

    monkeypatch.setattr("slopscope.cli.cloc.is_cloc_available", lambda: True)
    monkeypatch.setattr("slopscope.cli.cloc.run_file_summary", fake_run_file_summary)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        [
            "--config",
            str(config_path),
            "--project",
            "all",
            "--engine",
            "cloc",
            "--format",
            "json",
        ],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 7
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == "cloc exploded\nslopscope: project backend failed\n"


def test_cli_project_auto_falls_back_to_python_when_cloc_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.projects]]
name = "frontend"
path = "frontend"
""".strip(),
        encoding="utf-8",
    )
    monkeypatch.setattr("slopscope.cli.cloc.is_cloc_available", lambda: False)
    monkeypatch.setattr(
        "slopscope.cli.fallback.build_file_rows",
        lambda _path, **_kwargs: [
            FileRow(language="Python", path="src/app.py", blank=0, comment=0, code=4)
        ],
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--config", str(config_path), "--project", "frontend", "--format", "json"],
        stdout=stdout,
        stderr=stderr,
    )

    data = json.loads(stdout.getvalue())
    assert exit_code == 0
    assert data["engine"] == "python"
    assert data["projects"][0]["report"]["engine"] == "python"
    assert stderr.getvalue() == ""


def test_cli_project_top_level_classification_applies_to_each_project(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        "slopscope.fallback.run_git_ls_files",
        lambda _path: fallback.GitLsFilesResult(returncode=128, stdout=b""),
    )
    app = tmp_path / "app"
    app.mkdir()
    (app / "pkg").mkdir()
    (app / "checks").mkdir()
    (app / "pkg" / "main.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
    (app / "checks" / "test_main.py").write_text("one\ntwo\n", encoding="utf-8")
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]
source_dirs = ["pkg"]
test_dirs = ["checks"]
areas = ["pkg", "checks"]
include_languages = ["Python"]

[[tool.slopscope.projects]]
name = "app"
path = "app"
""".strip(),
        encoding="utf-8",
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        [
            "--config",
            str(config_path),
            "--project",
            "app",
            "--engine",
            "python",
            "--format",
            "json",
        ],
        stdout=stdout,
        stderr=stderr,
    )

    summary = json.loads(stdout.getvalue())["projects"][0]["report"]["source_test_summary"]
    assert exit_code == 0
    assert summary == {
        "source_files": 1,
        "source_code": 3,
        "test_files": 1,
        "test_code": 2,
    }
    assert stderr.getvalue() == ""


def test_cli_missing_profile_returns_usage_error(tmp_path: Path) -> None:
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--profile", "yaml", "--format", "plain", str(tmp_path)],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 2
    assert stdout.getvalue() == ""
    assert "slopscope: no configured profile named 'yaml'" in stderr.getvalue()


def test_cli_total_only_requires_profile() -> None:
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(["--total-only"], stdout=stdout, stderr=stderr)

    assert exit_code == 2
    assert stdout.getvalue() == ""
    assert "slopscope: --total-only requires --profile" in stderr.getvalue()


def test_cli_yaml_profile_total_only_prints_integer_only(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        "slopscope.fallback.run_git_ls_files",
        lambda _path: fallback.GitLsFilesResult(returncode=128, stdout=b""),
    )
    (tmp_path / "a.yml").write_text("one\ntwo\n", encoding="utf-8")
    (tmp_path / "b.yaml").write_text("one\n\nthree\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("one\n", encoding="utf-8")
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.profiles]]
name = "yaml"
include_languages = ["YAML"]
include_globs = ["*.yml", "*.yaml"]
physical_lines = true
""".strip(),
        encoding="utf-8",
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "cloc", "--profile", "yaml", "--total-only", str(tmp_path)],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 0
    assert stdout.getvalue() == "5\n"
    assert stderr.getvalue() == ""


def test_cli_cloc_profile_total_uses_cloc_code_counts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("slopscope.cli.cloc.is_cloc_available", lambda: True)
    monkeypatch.setattr(
        "slopscope.profile.cloc.run_file_summary",
        lambda _path: cloc.ClocResult(
            returncode=0,
            stdout=(
                "language,filename,blank,comment,code\n"
                "YAML,a.yml,1,2,7\n"
                "YAML,b.yaml,0,1,11\n"
                "Markdown,README.md,0,0,5\n"
            ),
            stderr="",
        ),
    )
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.profiles]]
name = "yaml"
include_languages = ["YAML"]
include_globs = ["*.yml", "*.yaml"]
physical_lines = false
""".strip(),
        encoding="utf-8",
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "cloc", "--profile", "yaml", "--total-only", str(tmp_path)],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 0
    assert stdout.getvalue() == "18\n"
    assert stderr.getvalue() == ""


def test_cli_cloc_profile_failure_remains_clear(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("slopscope.cli.cloc.is_cloc_available", lambda: True)
    monkeypatch.setattr(
        "slopscope.profile.cloc.run_file_summary",
        lambda _path: cloc.ClocResult(returncode=8, stdout="", stderr="file summary failed\n"),
    )
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.profiles]]
name = "yaml"
include_languages = ["YAML"]
""".strip(),
        encoding="utf-8",
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "cloc", "--profile", "yaml", str(tmp_path)],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 8
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == "file summary failed\n"


def test_cli_auto_falls_back_to_python_when_cloc_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_is_cloc_available() -> bool:
        return False

    def fake_build_file_rows(_path: Path | str, **_kwargs: object) -> list[FileRow]:
        return [FileRow(language="Python", path="src/app.py", blank=0, comment=0, code=4)]

    monkeypatch.setattr("slopscope.cli.cloc.is_cloc_available", fake_is_cloc_available)
    monkeypatch.setattr("slopscope.cli.fallback.build_file_rows", fake_build_file_rows)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(["--format", "plain"], stdout=stdout, stderr=stderr)

    assert exit_code == 0
    assert "Engine: python (physical lines)" in stdout.getvalue()
    assert "Python" in stdout.getvalue()
    assert "src" in stdout.getvalue()
    assert stderr.getvalue() == ""


def test_cli_cloc_engine_still_fails_clearly_without_cloc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_is_cloc_available() -> bool:
        return False

    monkeypatch.setattr("slopscope.cli.cloc.is_cloc_available", fake_is_cloc_available)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(["--engine", "cloc"], stdout=stdout, stderr=stderr)

    assert exit_code == 2
    assert stdout.getvalue() == ""
    assert "cloc engine requested, but cloc was not found" in stderr.getvalue()


def test_cli_cloc_profile_still_fails_clearly_without_cloc(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("slopscope.cli.cloc.is_cloc_available", lambda: False)
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.profiles]]
name = "yaml"
include_languages = ["YAML"]
""".strip(),
        encoding="utf-8",
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "cloc", "--profile", "yaml", str(tmp_path)],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 2
    assert stdout.getvalue() == ""
    assert "cloc engine requested, but cloc was not found" in stderr.getvalue()


def test_cli_surfaces_cloc_failure_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_is_cloc_available() -> bool:
        return True

    def fake_run_file_summary(_path: Path | str) -> cloc.ClocResult:
        return cloc.ClocResult(returncode=7, stdout="", stderr="cloc exploded\n")

    monkeypatch.setattr("slopscope.cli.cloc.is_cloc_available", fake_is_cloc_available)
    monkeypatch.setattr("slopscope.cli.cloc.run_file_summary", fake_run_file_summary)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run([], stdout=stdout, stderr=stderr)

    assert exit_code == 7
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == "cloc exploded\n"


def test_cli_fails_when_cloc_returns_no_usable_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_is_cloc_available() -> bool:
        return True

    def fake_run_file_summary(_path: Path | str) -> cloc.ClocResult:
        return cloc.ClocResult(
            returncode=0,
            stdout="language,filename,blank,comment,code\n",
            stderr="",
        )

    monkeypatch.setattr("slopscope.cli.cloc.is_cloc_available", fake_is_cloc_available)
    monkeypatch.setattr("slopscope.cli.cloc.run_file_summary", fake_run_file_summary)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run([], stdout=stdout, stderr=stderr)

    assert exit_code == 1
    assert stdout.getvalue() == ""
    assert "no usable file rows" in stderr.getvalue()
    assert "tracked by Git" in stderr.getvalue()
    assert "--engine python" in stderr.getvalue()


@pytest.mark.parametrize("arguments", [[], ["--project", "app"]])
def test_cli_top_requires_profile(
    tmp_path: Path, arguments: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    exit_code = cli.run(["--top", "3", "--engine", "python", *arguments, str(tmp_path)])

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert captured.err == "slopscope: --top requires --profile\n"


def test_cloc_profile_refuses_an_empty_capture_instead_of_printing_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[[tool.slopscope.profiles]]\nname = "py"\ninclude_languages = ["Python"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr("slopscope.cloc.is_cloc_available", lambda: True)
    monkeypatch.setattr("slopscope.cloc.run_file_summary", lambda _path: cloc.ClocResult(0, "", ""))

    exit_code = cli.run(["--profile", "py", "--total-only", str(tmp_path)])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    assert "cloc returned no usable file rows" in captured.err


def test_language_summary_rendering_uses_report_rows() -> None:
    stdout = io.StringIO()
    language_report = LanguageSummaryReport.from_rows(
        engine="cloc",
        path=Path("."),
        language_rows=[
            LanguageRow(language="Python", files=1, blank=2, comment=3, code=4),
            LanguageRow(language="SUM", files=1, blank=2, comment=3, code=4),
        ],
    )

    cli._print_language_summary(language_report, stdout)

    assert "Language Summary" in stdout.getvalue()
    assert "Python               1        2        3        4" in stdout.getvalue()
    assert "SUM                  1        2        3        4" in stdout.getvalue()


def test_cli_python_engine_succeeds_with_physical_line_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_build_file_rows(_path: Path | str, **_kwargs: object) -> list[FileRow]:
        return [FileRow(language="Markdown", path="README.md", blank=0, comment=0, code=2)]

    monkeypatch.setattr("slopscope.cli.fallback.build_file_rows", fake_build_file_rows)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(["--engine", "python", "--format", "plain"], stdout=stdout, stderr=stderr)

    assert exit_code == 0
    assert "Engine: python (physical lines)" in stdout.getvalue()
    assert "Markdown" in stdout.getvalue()
    assert stderr.getvalue() == ""


def test_cli_uses_defaults_when_default_pyproject_is_absent(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("one\n", encoding="utf-8")
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "python", "--format", "json", str(tmp_path)],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 0
    languages = {row["language"] for row in json.loads(stdout.getvalue())["language_rows"]}
    assert "Python" in languages
    assert stderr.getvalue() == ""


def test_cli_uses_defaults_when_pyproject_has_no_slopscope_table(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("one\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "sample"\n', encoding="utf-8")
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "python", "--format", "json", str(tmp_path)],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 0
    languages = {row["language"] for row in json.loads(stdout.getvalue())["language_rows"]}
    assert "Python" in languages
    assert stderr.getvalue() == ""


def test_cli_explicit_config_path_applies_fallback_filters(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "src").mkdir()
    (repo / "generated").mkdir()
    (repo / "docs").mkdir()
    (repo / "src" / "app.py").write_text("one\ntwo\n", encoding="utf-8")
    (repo / "generated" / "skip.py").write_text("one\n", encoding="utf-8")
    (repo / "docs" / "index.md").write_text("one\n", encoding="utf-8")
    config_path = tmp_path / "slopscope.toml"
    config_path.write_text(
        """
[tool.slopscope]
include_languages = ["Python"]
exclude_languages = ["JSON"]
exclude_dirs = ["generated"]
include_globs = ["*.py", "docs/*.md"]
""".strip(),
        encoding="utf-8",
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "python", "--format", "json", "--config", str(config_path), str(repo)],
        stdout=stdout,
        stderr=stderr,
    )

    data = json.loads(stdout.getvalue())
    assert exit_code == 0
    assert data["language_rows"] == [
        {"language": "Python", "files": 1, "blank": 0, "comment": 0, "code": 2},
        {"language": "SUM", "files": 1, "blank": 0, "comment": 0, "code": 2},
    ]
    assert data["directory_rows"] == [{"name": "src", "files": 1, "code": 2}]
    assert stderr.getvalue() == ""


def test_cli_default_pyproject_config_applies_classification(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "checks").mkdir()
    (tmp_path / "infra").mkdir()
    (tmp_path / "app" / "main.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
    (tmp_path / "checks" / "test_main.py").write_text("one\ntwo\n", encoding="utf-8")
    (tmp_path / "infra" / "deploy.yml").write_text("one\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        """
[tool.slopscope]
source_dirs = ["app"]
test_dirs = ["checks"]
areas = ["infra"]
nested_bucket_dirs = ["app"]
""".strip(),
        encoding="utf-8",
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "python", "--format", "json", str(tmp_path)],
        stdout=stdout,
        stderr=stderr,
    )

    data = json.loads(stdout.getvalue())
    assert exit_code == 0
    assert data["source_test_summary"] == {
        "source_files": 1,
        "source_code": 3,
        "test_files": 1,
        "test_code": 2,
    }
    assert {"name": "infra", "files": 1, "code": 1} in data["area_rows"]
    assert stderr.getvalue() == ""


def test_cli_missing_explicit_config_returns_usage_error(tmp_path: Path) -> None:
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(["--config", str(tmp_path / "missing.toml")], stdout=stdout, stderr=stderr)

    assert exit_code == 2
    assert stdout.getvalue() == ""
    assert "slopscope: configuration file not found" in stderr.getvalue()


def test_cli_invalid_toml_returns_usage_error(tmp_path: Path) -> None:
    config_path = tmp_path / "broken.toml"
    config_path.write_text("[tool.slopscope\n", encoding="utf-8")
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(["--config", str(config_path)], stdout=stdout, stderr=stderr)

    assert exit_code == 2
    assert stdout.getvalue() == ""
    assert "slopscope: invalid TOML" in stderr.getvalue()


def test_cli_invalid_config_field_returns_usage_error(tmp_path: Path) -> None:
    config_path = tmp_path / "bad.toml"
    config_path.write_text('[tool.slopscope]\nexclude_dirs = "build"\n', encoding="utf-8")
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(["--config", str(config_path)], stdout=stdout, stderr=stderr)

    assert exit_code == 2
    assert stdout.getvalue() == ""
    assert "exclude_dirs must be an array of strings" in stderr.getvalue()


def test_cli_json_output_has_no_human_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_build_file_rows(_path: Path | str, **_kwargs: object) -> list[FileRow]:
        return [
            FileRow(language="Python", path="src/app.py", blank=0, comment=0, code=4),
            FileRow(language="Python", path="tests/test_app.py", blank=0, comment=0, code=2),
        ]

    monkeypatch.setattr("slopscope.cli.fallback.build_file_rows", fake_build_file_rows)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "python", "--format", "json"],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 0
    data = json.loads(stdout.getvalue())
    assert data["engine"] == "python"
    assert data["language_rows"][0]["language"] == "Python"
    assert data["source_test_summary"] == {
        "source_files": 1,
        "source_code": 4,
        "test_files": 1,
        "test_code": 2,
    }
    assert "Slopscope Report" not in stdout.getvalue()
    assert "Engine: python (physical lines)" not in stdout.getvalue()
    assert stderr.getvalue() == ""


def test_cli_plain_format_works_without_rich(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_build_file_rows(_path: Path | str, **_kwargs: object) -> list[FileRow]:
        return [FileRow(language="Python", path="src/app.py", blank=0, comment=0, code=4)]

    def fail_import_rich(_name: str) -> object:
        raise AssertionError("plain rendering should not import rich")

    monkeypatch.setattr("slopscope.cli.fallback.build_file_rows", fake_build_file_rows)
    monkeypatch.setattr("slopscope.render.importlib.import_module", fail_import_rich)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "python", "--format", "plain"],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 0
    assert "Language Summary" in stdout.getvalue()
    assert stderr.getvalue() == ""


def test_cli_rich_format_falls_back_to_plain_when_rich_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_build_file_rows(_path: Path | str, **_kwargs: object) -> list[FileRow]:
        return [FileRow(language="Python", path="src/app.py", blank=0, comment=0, code=4)]

    def fake_import_module(name: str) -> object:
        if name.startswith("rich."):
            raise ImportError(name)
        raise AssertionError(name)

    monkeypatch.setattr("slopscope.cli.fallback.build_file_rows", fake_build_file_rows)
    monkeypatch.setattr("slopscope.render.importlib.import_module", fake_import_module)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "python", "--format", "rich"],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 0
    assert "Slopscope Report" in stdout.getvalue()
    assert "Language Summary" in stdout.getvalue()
    assert stderr.getvalue() == ""


def test_cli_no_color_uses_plain_human_output(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_build_file_rows(_path: Path | str, **_kwargs: object) -> list[FileRow]:
        return [FileRow(language="Python", path="src/app.py", blank=0, comment=0, code=4)]

    def fail_import_rich(_name: str) -> object:
        raise AssertionError("--no-color should not import rich")

    monkeypatch.setattr("slopscope.cli.fallback.build_file_rows", fake_build_file_rows)
    monkeypatch.setattr("slopscope.render.importlib.import_module", fail_import_rich)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "python", "--format", "rich", "--no-color"],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 0
    assert "Slopscope Report" in stdout.getvalue()
    assert "\x1b[" not in stdout.getvalue()
    assert stderr.getvalue() == ""


def test_cli_cloc_path_invokes_only_file_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def fake_is_cloc_available() -> bool:
        return True

    def fake_run_language_summary(_path: Path | str) -> cloc.ClocResult:
        calls.append("language")
        return cloc.ClocResult(
            returncode=0,
            stdout="language,filename,blank,comment,code\nPython,1,0,0,10\nSUM,1,0,0,10\n",
            stderr="",
        )

    def fake_run_file_summary(_path: Path | str) -> cloc.ClocResult:
        calls.append("file")
        return cloc.ClocResult(
            returncode=0,
            stdout="language,filename,blank,comment,code\nPython,src/app.py,0,0,10\n",
            stderr="",
        )

    monkeypatch.setattr("slopscope.cli.cloc.is_cloc_available", fake_is_cloc_available)
    monkeypatch.setattr("slopscope.cli.cloc.run_language_summary", fake_run_language_summary)
    monkeypatch.setattr("slopscope.cli.cloc.run_file_summary", fake_run_file_summary)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "cloc", "--format", "json"],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 0
    assert calls == ["file"]
    assert json.loads(stdout.getvalue())["area_rows"] == [{"name": "src", "files": 1, "code": 10}]
    assert stderr.getvalue() == ""


def test_cli_cloc_report_applies_configured_filters(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def fake_is_cloc_available() -> bool:
        return True

    def fake_run_language_summary(_path: Path | str) -> cloc.ClocResult:
        return cloc.ClocResult(
            returncode=0,
            stdout=(
                "language,filename,blank,comment,code\n"
                "Python,2,0,0,15\n"
                "Markdown,1,0,0,2\n"
                "SUM,3,0,0,17\n"
            ),
            stderr="",
        )

    def fake_run_file_summary(_path: Path | str) -> cloc.ClocResult:
        return cloc.ClocResult(
            returncode=0,
            stdout=(
                "language,filename,blank,comment,code\n"
                "Python,src/app.py,0,0,10\n"
                "Python,generated/app.py,0,0,5\n"
                "Markdown,README.md,0,0,2\n"
            ),
            stderr="",
        )

    monkeypatch.setattr("slopscope.cli.cloc.is_cloc_available", fake_is_cloc_available)
    monkeypatch.setattr("slopscope.cli.cloc.run_language_summary", fake_run_language_summary)
    monkeypatch.setattr("slopscope.cli.cloc.run_file_summary", fake_run_file_summary)
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]
include_languages = ["Python"]
exclude_languages = ["JSON"]
exclude_dirs = ["generated"]
""".strip(),
        encoding="utf-8",
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "cloc", "--format", "json", "--config", str(config_path), str(tmp_path)],
        stdout=stdout,
        stderr=stderr,
    )

    data = json.loads(stdout.getvalue())
    assert exit_code == 0
    assert data["language_rows"] == [
        {"language": "Python", "files": 1, "blank": 0, "comment": 0, "code": 10},
        {"language": "SUM", "files": 1, "blank": 0, "comment": 0, "code": 10},
    ]
    assert data["area_rows"] == [{"name": "src", "files": 1, "code": 10}]
    assert stderr.getvalue() == ""


def test_cli_cloc_file_summary_failure_is_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_is_cloc_available() -> bool:
        return True

    def fake_run_language_summary(_path: Path | str) -> cloc.ClocResult:
        return cloc.ClocResult(
            returncode=0,
            stdout="language,filename,blank,comment,code\nPython,1,0,0,10\nSUM,1,0,0,10\n",
            stderr="",
        )

    def fake_run_file_summary(_path: Path | str) -> cloc.ClocResult:
        return cloc.ClocResult(returncode=9, stdout="", stderr="file summary exploded\n")

    monkeypatch.setattr("slopscope.cli.cloc.is_cloc_available", fake_is_cloc_available)
    monkeypatch.setattr("slopscope.cli.cloc.run_language_summary", fake_run_language_summary)
    monkeypatch.setattr("slopscope.cli.cloc.run_file_summary", fake_run_file_summary)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(["--engine", "cloc"], stdout=stdout, stderr=stderr)

    assert exit_code == 9
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == "file summary exploded\n"


def test_cli_cloc_empty_file_rows_refuse_a_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_is_cloc_available() -> bool:
        return True

    def fake_run_language_summary(_path: Path | str) -> cloc.ClocResult:
        return cloc.ClocResult(
            returncode=0,
            stdout="language,filename,blank,comment,code\nPython,1,0,0,10\nSUM,1,0,0,10\n",
            stderr="",
        )

    def fake_run_file_summary(_path: Path | str) -> cloc.ClocResult:
        return cloc.ClocResult(
            returncode=0,
            stdout="language,filename,blank,comment,code\n",
            stderr="",
        )

    monkeypatch.setattr("slopscope.cli.cloc.is_cloc_available", fake_is_cloc_available)
    monkeypatch.setattr("slopscope.cli.cloc.run_language_summary", fake_run_language_summary)
    monkeypatch.setattr("slopscope.cli.cloc.run_file_summary", fake_run_file_summary)
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "cloc", "--format", "plain"],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 1
    assert stdout.getvalue() == ""
    assert "no usable file rows" in stderr.getvalue()


def test_cli_grouped_profile_plain_output(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def fake_build_file_rows(_path: Path | str, **_kwargs: object) -> list[FileRow]:
        return [
            FileRow(language="YAML", path="roles/web/tasks.yml", blank=0, comment=0, code=8),
            FileRow(language="YAML", path="roles/web/meta.yml", blank=0, comment=0, code=2),
            FileRow(language="YAML", path="roles/db/tasks.yml", blank=0, comment=0, code=5),
            FileRow(language="YAML", path="playbook.yml", blank=0, comment=0, code=20),
        ]

    monkeypatch.setattr("slopscope.profile.fallback.build_file_rows", fake_build_file_rows)
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.profiles]]
name = "roles"
include_languages = ["YAML"]
group_by = "roles/*"
top = 20
""".strip(),
        encoding="utf-8",
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "python", "--format", "plain", "--profile", "roles", str(tmp_path)],
        stdout=stdout,
        stderr=stderr,
    )

    output = stdout.getvalue()
    assert exit_code == 0
    assert "Slopscope Profile" in output
    assert "Group: roles/*" in output
    assert "roles/web                    2       10" in output
    assert "roles/db                     1        5" in output
    assert "playbook.yml" not in output
    assert stderr.getvalue() == ""


def test_cli_grouped_profile_json_and_top_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def fake_build_file_rows(_path: Path | str, **_kwargs: object) -> list[FileRow]:
        return [
            FileRow(language="YAML", path="roles/web/tasks.yml", blank=0, comment=0, code=8),
            FileRow(language="YAML", path="roles/db/tasks.yml", blank=0, comment=0, code=5),
            FileRow(language="YAML", path="roles/api/tasks.yml", blank=0, comment=0, code=3),
        ]

    monkeypatch.setattr("slopscope.profile.fallback.build_file_rows", fake_build_file_rows)
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.profiles]]
name = "roles"
include_languages = ["YAML"]
group_by = "roles/*"
top = 20
""".strip(),
        encoding="utf-8",
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        [
            "--engine",
            "python",
            "--format",
            "json",
            "--profile",
            "roles",
            "--top",
            "1",
            str(tmp_path),
        ],
        stdout=stdout,
        stderr=stderr,
    )

    data = json.loads(stdout.getvalue())
    assert exit_code == 0
    assert data == {
        "engine": "python",
        "path": str(tmp_path),
        "profile": "roles",
        "group_by": "roles/*",
        "top": 1,
        "total": 16,
        "physical_lines": False,
        "rows": [{"name": "roles/web", "files": 1, "code": 8}],
    }
    assert stderr.getvalue() == ""


def test_cli_grouped_profile_total_only_sums_all_grouped_rows(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def fake_build_file_rows(_path: Path | str, **_kwargs: object) -> list[FileRow]:
        return [
            FileRow(language="YAML", path="roles/web/tasks.yml", blank=0, comment=0, code=8),
            FileRow(language="YAML", path="roles/db/tasks.yml", blank=0, comment=0, code=5),
            FileRow(language="YAML", path="playbook.yml", blank=0, comment=0, code=20),
        ]

    monkeypatch.setattr("slopscope.profile.fallback.build_file_rows", fake_build_file_rows)
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.profiles]]
name = "roles"
include_languages = ["YAML"]
group_by = "roles/*"
top = 1
""".strip(),
        encoding="utf-8",
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "python", "--profile", "roles", "--total-only", str(tmp_path)],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 0
    assert stdout.getvalue() == "13\n"
    assert stderr.getvalue() == ""


def test_cli_grouped_rich_output_falls_back_to_plain_when_rich_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def fake_build_file_rows(_path: Path | str, **_kwargs: object) -> list[FileRow]:
        return [FileRow(language="YAML", path="roles/web/tasks.yml", blank=0, comment=0, code=8)]

    def fake_import_module(name: str) -> object:
        if name.startswith("rich."):
            raise ImportError(name)
        raise AssertionError(name)

    monkeypatch.setattr("slopscope.profile.fallback.build_file_rows", fake_build_file_rows)
    monkeypatch.setattr("slopscope.render.importlib.import_module", fake_import_module)
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        """
[tool.slopscope]

[[tool.slopscope.profiles]]
name = "roles"
include_languages = ["YAML"]
group_by = "roles/*"
""".strip(),
        encoding="utf-8",
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = cli.run(
        ["--engine", "python", "--format", "rich", "--profile", "roles", str(tmp_path)],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 0
    assert "Slopscope Profile" in stdout.getvalue()
    assert "Grouped Lines" in stdout.getvalue()
    assert stderr.getvalue() == ""


def test_compatibility_entry_point_targets_same_callable() -> None:
    with Path("pyproject.toml").open("rb") as handle:
        pyproject = tomllib.load(handle)

    scripts = pyproject["project"]["scripts"]
    assert scripts["slopscope"] == "slopscope.cli:main"
    assert scripts["count-lines-of-code"] == scripts["slopscope"]


@pytest.mark.parametrize("root_kind", ["missing", "file"])
@pytest.mark.parametrize("mode", ["report", "profile", "composition", "size", "seed", "update"])
def test_invalid_repository_root_fails_closed(tmp_path: Path, root_kind: str, mode: str) -> None:
    root = tmp_path / "root"
    if root_kind == "file":
        root.write_text("not a directory")
    options = {
        "report": ["--engine", "python"],
        "profile": ["--profile", "yaml"],
        "composition": ["--composition"],
        "size": ["--size-limits", "--strict"],
        "seed": ["--size-limits", "--seed-allowlist"],
        "update": ["--size-limits", "--update-allowlist"],
    }
    out, err = io.StringIO(), io.StringIO()
    assert cli.run([str(root), *options[mode]], stdout=out, stderr=err) == 2
    assert out.getvalue() == ""
    assert str(root) in err.getvalue()
    assert "directory" in err.getvalue()
    assert not (root / "size-limits.json").exists()
    if root_kind == "missing":
        assert not root.exists()


def test_existing_empty_repository_is_allowed(tmp_path: Path) -> None:
    out, err = io.StringIO(), io.StringIO()
    assert cli.run([str(tmp_path), "--engine", "python"], stdout=out, stderr=err) == 0
    assert err.getvalue() == ""


@pytest.mark.parametrize("optional", [False, True])
@pytest.mark.parametrize("mode", [[], ["--composition"], ["--size-limits"]])
def test_configured_file_root_is_rejected(tmp_path: Path, optional: bool, mode: list[str]) -> None:
    (tmp_path / "file").write_text("not a directory")
    configuration = tmp_path / "pyproject.toml"
    configuration.write_text(
        '[[tool.slopscope.projects]]\nname = "bad"\npath = "file"\n'
        f"optional = {str(optional).lower()}\n"
    )
    out, err = io.StringIO(), io.StringIO()
    assert (
        cli.run(
            ["--config", str(configuration), "--project", "all", *mode],
            stdout=out,
            stderr=err,
        )
        == 2
    )
    assert out.getvalue() == ""
    assert "not a directory" in err.getvalue()


@pytest.mark.parametrize("change", ["retarget", "replace", "stable"])
@pytest.mark.parametrize("mode", ["report", "composition", "size-limits"])
def test_configured_project_keeps_admitted_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str, mode: str
) -> None:
    checkout = tmp_path / "checkout"
    replacement = tmp_path / "replacement"
    for root in (checkout, replacement):
        root.mkdir()
        (root / "app.py").write_text("value = 1\n", encoding="utf-8")
    alias = tmp_path / "alias"
    alias.symlink_to(checkout, target_is_directory=True)
    configuration = tmp_path / "workspace.toml"
    configuration.write_text(
        '[[tool.slopscope.projects]]\nname = "example"\npath = "alias"\noptional = true\n',
        encoding="utf-8",
    )

    partition = project.partition_existing_projects

    def partition_then_change(
        projects: Sequence[config.ProjectConfig],
    ) -> tuple[tuple[project.AdmittedProject, ...], tuple[SkippedProject, ...]]:
        result = partition(projects)
        if change == "retarget":
            alias.unlink()
            alias.symlink_to(replacement, target_is_directory=True)
        elif change == "replace":
            checkout.rename(tmp_path / "retired")
            replacement.rename(checkout)
        return result

    monkeypatch.setattr(project, "partition_existing_projects", partition_then_change)
    snapshot = tmp_path / "snapshot.json"
    options = {
        "report": ["--engine", "python"],
        "composition": ["--composition", "--snapshot", str(snapshot)],
        "size-limits": ["--size-limits", "--seed-allowlist"],
    }[mode]
    out, err = io.StringIO(), io.StringIO()
    code = cli.run(
        ["--config", str(configuration), "--project", "all", "--format", "json", *options],
        stdout=out,
        stderr=err,
    )
    if change == "stable":
        assert code == 0, err.getvalue()
        assert json.loads(out.getvalue())["projects"][0]["path"] == str(alias)
    else:
        assert code == 2
        assert out.getvalue() == ""
        assert "incomplete analysis: project example" in err.getvalue()
        assert str(alias) in err.getvalue()
        assert not snapshot.exists()
        assert not (alias / "size-limits.json").exists()


@pytest.mark.parametrize("relative_root", [False, True])
@pytest.mark.parametrize("absolute", [False, True])
@pytest.mark.parametrize("include_glob", ["src/**", "missing/**"])
def test_cloc_include_globs_match_python_selection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    absolute: bool,
    include_glob: str,
    relative_root: bool,
) -> None:
    filenames = ["src/app.py", "src/nested/helper.py", "tests/test_app.py", "vendor/lib.py"]
    for filename in filenames:
        target = tmp_path / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x = 1\n", encoding="utf-8")
    config_path = tmp_path / "pyproject.toml"
    config_path.write_text(
        f'[tool.slopscope]\ninclude_globs = ["{include_glob}"]\n', encoding="utf-8"
    )
    monkeypatch.setattr(cloc, "is_cloc_available", lambda: True)
    monkeypatch.setattr(
        cloc,
        "run_language_summary",
        lambda _path: cloc.ClocResult(
            0, "language,filename,blank,comment,code\nPython,4,0,0,4\nSUM,4,0,0,4\n", ""
        ),
    )
    csv_rows = "language,filename,blank,comment,code\n" + "".join(
        f"Python,{tmp_path / name if absolute else name},0,0,1\n" for name in filenames
    )

    def file_summary(root: Path | str) -> cloc.ClocResult:
        assert Path(root).is_absolute()
        return cloc.ClocResult(0, csv_rows, "")

    monkeypatch.setattr(cloc, "run_file_summary", file_summary)
    monkeypatch.chdir(tmp_path.parent)
    selected_root = tmp_path.name if relative_root else str(tmp_path)
    selected_paths: list[list[str]] = []
    build_aggregate = cli._build_aggregate_report

    def capture_aggregate(
        rows: Sequence[FileRow], settings: config.SlopscopeConfig
    ) -> FileAggregateReport:
        selected_paths.append([row.path for row in rows])
        return build_aggregate(rows, settings)

    monkeypatch.setattr(cli, "_build_aggregate_report", capture_aggregate)
    reports = []
    for engine in ("cloc", "python"):
        stdout, stderr = io.StringIO(), io.StringIO()
        assert (
            cli.run(
                ["--engine", engine, "--format", "json", selected_root],
                stdout=stdout,
                stderr=stderr,
            )
            == 0
        )
        assert stderr.getvalue() == ""
        reports.append(json.loads(stdout.getvalue()))
    expected_paths = ["src/app.py", "src/nested/helper.py"] if include_glob == "src/**" else []
    assert selected_paths == [expected_paths, expected_paths]
    for report in reports:
        assert report["source_test_summary"] == {
            "source_files": len(expected_paths),
            "source_code": len(expected_paths),
            "test_files": 0,
            "test_code": 0,
        }
    assert reports[0]["language_rows"] == reports[1]["language_rows"]


@pytest.mark.parametrize(
    "options",
    [
        ["--engine", "python"],
        ["--composition", "--snapshot", "snapshot.json"],
        ["--size-limits", "--seed-allowlist"],
        ["--profile", "physical", "--total-only"],
    ],
)
def test_git_discovery_timeout_fails_without_output_or_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: list[str]
) -> None:
    import subprocess

    calls = []

    class Process:
        def __init__(self, command: list[str], **kwargs: object) -> None:
            calls.append(command)

    def no_walk(*args: object, **kwargs: object) -> list[Path]:
        raise AssertionError("timeout must not trigger filesystem fallback")

    def timeout_capture(*args: object, **kwargs: object) -> None:
        assert kwargs["timeout"] == 30.0
        raise subprocess.TimeoutExpired("git", 30.0, output=b"partial.py\0")

    monkeypatch.setattr(fallback, "capture_process", timeout_capture)
    monkeypatch.setattr("slopscope.fallback.subprocess.Popen", Process)
    monkeypatch.setattr(fallback, "discover_filesystem_files", no_walk)
    (tmp_path / "pyproject.toml").write_text(
        '[[tool.slopscope.profiles]]\nname = "physical"\nphysical_lines = true\n', encoding="utf-8"
    )
    snapshot = tmp_path / "snapshot.json"
    if "--snapshot" in options:
        options = [*options[:-1], str(snapshot)]
    stdout, stderr = io.StringIO(), io.StringIO()
    allowlist = tmp_path / "allowlist.json"
    if "--size-limits" in options:
        options = [*options, "--allowlist", str(allowlist)]
    result = cli.run([str(tmp_path), *options], stdout=stdout, stderr=stderr)
    assert len(calls) == 1
    assert result == 2
    assert stdout.getvalue() == ""
    assert "Git file discovery timed out after 30 seconds" in stderr.getvalue()
    assert not allowlist.exists()
    assert not snapshot.exists()
    assert str(tmp_path) in stderr.getvalue()


@pytest.mark.parametrize("mode", ["report", "composition", "size-limits"])
def test_later_project_discovery_timeout_preserves_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    for name in ("first", "second"):
        (tmp_path / name).mkdir()
    (tmp_path / "pyproject.toml").write_text(
        '[[tool.slopscope.projects]]\nname = "first"\npath = "first"\n'
        '[[tool.slopscope.projects]]\nname = "second"\npath = "second"\n',
        encoding="utf-8",
    )
    calls: list[Path] = []

    def discover(path: Path | str) -> fallback.GitLsFilesResult:
        calls.append(Path(path))
        if Path(path).name == "second":
            raise fallback.GitDiscoveryError(f"Git file discovery timed out: {path}")
        return fallback.GitLsFilesResult(0, b"")

    monkeypatch.setattr(fallback, "run_git_ls_files", discover)
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text("previous snapshot", encoding="utf-8")
    allowlist = tmp_path / "first" / "size-limits.json"
    options = [str(tmp_path), "--project", "all"]
    if mode == "report":
        options += ["--engine", "python"]
    elif mode == "composition":
        options += ["--composition", "--snapshot", str(snapshot)]
    else:
        options += ["--size-limits", "--seed-allowlist"]
    out, err = io.StringIO(), io.StringIO()
    assert cli.run(options, stdout=out, stderr=err) == 2
    assert [path.name for path in calls] == ["first", "second"]
    assert out.getvalue() == ""
    assert "second" in err.getvalue()
    assert snapshot.read_text(encoding="utf-8") == "previous snapshot"
    assert not allowlist.exists()
    assert not (tmp_path / "second" / "size-limits.json").exists()


def _python_profile_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    source = tmp_path / "included.py"
    source.write_text("value = 1\n", encoding="utf-8")
    (tmp_path / "kept.py").write_text("value = 2\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[[tool.slopscope.profiles]]\nname = "python"\ninclude_languages = ["Python"]\n'
        "physical_lines = true\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        fallback,
        "run_git_ls_files",
        lambda _path: fallback.GitLsFilesResult(0, b"included.py\0kept.py\0"),
    )
    return source


def _fail_open(monkeypatch: pytest.MonkeyPatch, source: Path, error: OSError) -> list[Path]:
    original_open = Path.open
    attempts: list[Path] = []

    def fail_source_open(path: Path, *args: object, **kwargs: object) -> object:
        if path == source:
            attempts.append(path)
            if isinstance(error, FileNotFoundError):
                source.unlink()
            raise error
        return original_open(path, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(Path, "open", fail_source_open)
    return attempts


@pytest.mark.parametrize("mode", ["report", "profile"])
def test_unreadable_included_regular_file_fails_without_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    source = _python_profile_project(tmp_path, monkeypatch)
    attempts = _fail_open(monkeypatch, source, PermissionError("denied"))
    stdout, stderr = io.StringIO(), io.StringIO()
    options = ["--profile", "python", "--total-only"] if mode == "profile" else []
    code = cli.run(
        [str(tmp_path), "--engine", "python", "--format", "json", *options],
        stdout=stdout,
        stderr=stderr,
    )

    assert attempts == [source]
    assert code == 2
    assert stdout.getvalue() == ""
    assert "incomplete analysis" in stderr.getvalue()
    assert str(source) in stderr.getvalue()
    assert "Traceback" not in stderr.getvalue()


@pytest.mark.parametrize("mode", ["report", "profile"])
def test_source_removed_while_counting_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    source = _python_profile_project(tmp_path, monkeypatch)
    attempts = _fail_open(monkeypatch, source, FileNotFoundError("removed after discovery"))
    stdout, stderr = io.StringIO(), io.StringIO()
    options = ["--profile", "python", "--total-only"] if mode == "profile" else []
    code = cli.run(
        [str(tmp_path), "--engine", "python", "--format", "json", *options],
        stdout=stdout,
        stderr=stderr,
    )

    assert attempts == [source]
    assert code == 0
    assert "incomplete analysis" not in stderr.getvalue()
    assert "included.py" not in stdout.getvalue()
    assert json.loads(stdout.getvalue())
