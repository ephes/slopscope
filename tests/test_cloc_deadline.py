from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

from slopscope import _git_env, cli, cloc


@pytest.mark.parametrize("engine", ["cloc", "auto"])
@pytest.mark.parametrize("profile", [False, True])
@pytest.mark.parametrize("file_only", [False, True])
def test_hanging_cloc_returns_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: str, profile: bool, file_only: bool
) -> None:
    def timeout_capture(*args: object, **kwargs: object) -> None:
        assert kwargs["timeout"] == 0.1
        raise subprocess.TimeoutExpired("cloc", 0.1)

    monkeypatch.setattr(cloc, "capture_process", timeout_capture)
    monkeypatch.setattr("slopscope.cloc.subprocess.Popen", lambda *a, **kw: object())
    monkeypatch.setattr(cloc, "CLOC_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(cloc, "is_cloc_available", lambda: True)
    monkeypatch.setattr(cloc, "build_language_summary_command", lambda path, **kwargs: ["cloc"])
    monkeypatch.setattr(cloc, "build_file_summary_command", lambda path, **kwargs: ["cloc"])
    if file_only:
        monkeypatch.setattr(
            cloc,
            "run_language_summary",
            lambda path: cloc.ClocResult(
                0, "language,filename,blank,comment,code\nPython,1,0,0,1\n", ""
            ),
        )
    args = ["--engine", engine, str(tmp_path)]
    if profile:
        (tmp_path / "pyproject.toml").write_text(
            '[[tool.slopscope.profiles]]\nname = "yaml"\ninclude_languages = ["YAML"]\n',
            encoding="utf-8",
        )
        args += ["--profile", "yaml", "--total-only"]
    out, err = io.StringIO(), io.StringIO()
    assert cli.run(args, stdout=out, stderr=err) == 2
    assert out.getvalue() == ""
    assert "slopscope: cloc timed out after 0.1 seconds" in err.getvalue()


@pytest.mark.parametrize("engine", ["cloc", "auto"])
@pytest.mark.parametrize("error", [FileNotFoundError("gone"), PermissionError("denied")])
def test_cloc_startup_failure_returns_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: OSError, engine: str
) -> None:
    monkeypatch.setattr(cloc, "is_cloc_available", lambda: True)

    def fail(*args: object, **kwargs: object) -> subprocess.Popen[str]:
        raise error

    monkeypatch.setattr("slopscope.cloc.subprocess.Popen", fail)
    out, err = io.StringIO(), io.StringIO()
    assert cli.run(["--engine", engine, str(tmp_path)], stdout=out, stderr=err) == 2
    assert out.getvalue() == ""
    assert "slopscope: could not run cloc:" in err.getvalue()


def test_cloc_supplies_finite_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    process = Mock()
    popen = Mock(return_value=process)

    def capture(child: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        assert child is process
        assert kwargs == {"timeout": 30, "max_bytes": 16 * 1024 * 1024, "label": "cloc"}
        return subprocess.CompletedProcess(["cloc"], 0, b"output\r\nnext\rlast", b"")

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(cloc, "capture_process", capture)
    assert cloc.run_command(["cloc"]) == cloc.ClocResult(0, "output\r\nnext\rlast", "")
    assert popen.call_args.kwargs == {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "start_new_session": os.name == "posix",
        "env": _git_env.hardened_git_env(),
    }


def test_cloc_capture_preserves_csv_filename_newlines(tmp_path: Path) -> None:
    stdout = (
        b"language,filename,blank,comment,code\r\n"
        b'Python,"split\rname.py",0,0,1\r'
        b'Python,"split\nname.py",0,0,2\n'
        b'Python,"split\r\nname.py",0,0,3\r\n'
    )
    stderr = b"first\r\nsecond\rthird\n"
    script = f"import sys; sys.stdout.buffer.write({stdout!r}); sys.stderr.buffer.write({stderr!r})"
    result = cloc.run_command([sys.executable, "-c", script])

    assert result.returncode == 0
    rows = cloc.parse_file_summary_csv(result.stdout, root=tmp_path)
    assert [(row.path, row.code) for row in rows] == [
        ("split\rname.py", 1),
        ("split\nname.py", 2),
        ("split\r\nname.py", 3),
    ]
    assert result.stderr == "first\nsecond\nthird\n"


@pytest.mark.parametrize("returncode", [0, 7])
def test_cloc_keeps_csv_and_status_with_undecodable_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int
) -> None:
    monkeypatch.setattr(io, "text_encoding", lambda _: "ascii")
    stdout = b"language,filename,blank,comment,code\nPython,app.py,0,0,3\n"
    stderr = b"cloc warning: \xff\r\n"
    script = (
        f"import sys; sys.stdout.buffer.write({stdout!r}); "
        f"sys.stderr.buffer.write({stderr!r}); sys.exit({returncode})"
    )

    result = cloc.run_command([sys.executable, "-c", script])

    assert result.returncode == returncode
    rows = cloc.parse_file_summary_csv(result.stdout, root=tmp_path)
    assert [(row.path, row.code) for row in rows] == [("app.py", 3)]
    assert result.stderr == "cloc warning: \ufffd\n"
