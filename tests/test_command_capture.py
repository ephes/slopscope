"""Portable, synthetic command output budget regressions."""

from __future__ import annotations

import contextlib
import io
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from process_helpers import (
    CHILD_SECONDS,
    HANG_GUARD_SECONDS,
    assert_process_gone,
    wait_for_pid,
)

from slopscope import cli, cloc, fallback


@pytest.mark.parametrize("command", ["cloc", "git"])
@pytest.mark.parametrize("channel", ["stdout", "stderr"])
def test_command_output_overflow_discards_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, channel: str
) -> None:
    popen = subprocess.Popen
    children: list[subprocess.Popen[bytes]] = []
    code = f"import sys; sys.{channel}.buffer.write(b'x' * 65537)"

    def launch(args: list[str], **kwargs: object) -> subprocess.Popen[bytes]:
        child = popen(args if args[0] == "taskkill" else [sys.executable, "-c", code], **kwargs)  # type: ignore[call-overload]
        children.append(child)
        return child  # type: ignore[no-any-return]

    monkeypatch.setattr(subprocess, "Popen", launch)
    if command == "cloc":
        monkeypatch.setattr(cloc, "MAX_CLOC_OUTPUT_BYTES", 65536, raising=False)
        result = cloc.run_command(["synthetic-cloc"])
        assert result.returncode == 2
        assert result.stdout == ""
        assert "output exceeded 65536 bytes" in result.stderr
    else:
        monkeypatch.setattr(fallback, "MAX_GIT_DISCOVERY_OUTPUT_BYTES", 65536, raising=False)
        with pytest.raises(fallback.GitDiscoveryError, match="output exceeded 65536 bytes"):
            fallback.run_git_ls_files(tmp_path)
    assert len(children) == 1
    child = children[0]
    assert child.poll() is not None
    assert child.stdout is not None and child.stdout.closed
    assert child.stderr is not None and child.stderr.closed


@pytest.mark.parametrize("command", ["cloc", "git"])
def test_exact_combined_budget_preserves_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    popen = subprocess.Popen
    output = b"space name.py\0line\nname.py\0"
    error = b"diagnostic"
    code = f"import sys; sys.stdout.buffer.write({output!r}); sys.stderr.buffer.write({error!r})"
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda args, **kw: popen(
            args if args[0] == "taskkill" else [sys.executable, "-c", code], **kw
        ),
    )
    budget = len(output) + len(error)
    if command == "git":
        monkeypatch.setattr(fallback, "MAX_GIT_DISCOVERY_OUTPUT_BYTES", budget, raising=False)
        result = fallback.run_git_ls_files(tmp_path)
        assert result == fallback.GitLsFilesResult(0, output)
        assert fallback.parse_git_ls_files_output(result.stdout) == [
            Path("space name.py"),
            Path("line\nname.py"),
        ]
    else:
        monkeypatch.setattr(cloc, "MAX_CLOC_OUTPUT_BYTES", budget, raising=False)
        assert cloc.run_command(["cloc"]) == cloc.ClocResult(0, output.decode(), error.decode())


@pytest.mark.parametrize("terminated", [False, True])
def test_successful_git_capture_requires_nul_termination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, terminated: bool
) -> None:
    popen = subprocess.Popen
    output = b"app.py\0app.py\0" if terminated else b"app.py\0truncated.py"
    code = f"import sys; sys.stdout.buffer.write({output!r})"
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda args, **kw: popen(
            args if args[0] == "taskkill" else [sys.executable, "-c", code], **kw
        ),
    )
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "truncated.py").write_text("y = 2\n", encoding="utf-8")

    out, err = io.StringIO(), io.StringIO()
    status = cli.run(
        [str(tmp_path), "--engine", "python", "--format", "json"], stdout=out, stderr=err
    )
    if terminated:
        assert status == 0
        assert json.loads(out.getvalue())["language_rows"][0]["files"] == 1
    else:
        assert status == 2
        assert out.getvalue() == ""
        assert f"Git file discovery output is missing its final NUL: {tmp_path}" in err.getvalue()


@pytest.mark.parametrize("mode", ["report", "profile", "composition", "seed", "update"])
@pytest.mark.parametrize("channel", ["stdout", "stderr"])
def test_discovery_overflow_never_falls_back_or_publishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, channel: str
) -> None:
    popen = subprocess.Popen
    code = f"import sys; sys.{channel}.buffer.write(b'app.py\\0' * 1000)"
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda args, **kw: popen(
            args if args[0] == "taskkill" else [sys.executable, "-c", code], **kw
        ),
    )
    monkeypatch.setattr(fallback, "MAX_GIT_DISCOVERY_OUTPUT_BYTES", 100, raising=False)

    def no_walk(*args: object, **kwargs: object) -> list[Path]:
        raise AssertionError("overflow must not trigger filesystem fallback")

    monkeypatch.setattr(fallback, "discover_filesystem_files", no_walk)
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[[tool.slopscope.profiles]]\nname = "physical"\nphysical_lines = true\n',
        encoding="utf-8",
    )
    snapshot, allowlist = tmp_path / "snapshot.json", tmp_path / "size-limits.json"
    snapshot.write_bytes(b"old snapshot")
    if mode != "seed":
        allowlist.write_bytes(b"{}\n")
    previous = allowlist.read_bytes() if allowlist.exists() else None
    options = {
        "report": ["--engine", "python"],
        "profile": ["--profile", "physical", "--total-only"],
        "composition": ["--composition", "--snapshot", str(snapshot)],
        "seed": ["--size-limits", "--seed-allowlist"],
        "update": ["--size-limits", "--update-allowlist"],
    }[mode]
    out, err = io.StringIO(), io.StringIO()
    assert cli.run([str(tmp_path), *options], stdout=out, stderr=err) == 2
    assert out.getvalue() == ""
    assert "output exceeded 100 bytes" in err.getvalue()
    assert snapshot.read_bytes() == b"old snapshot"
    assert (allowlist.read_bytes() if allowlist.exists() else None) == previous


@pytest.mark.parametrize("engine", ["cloc", "auto"])
@pytest.mark.parametrize("profile", [False, True])
@pytest.mark.parametrize("channel", ["stdout", "stderr"])
def test_cloc_overflow_never_publishes_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: str, profile: bool, channel: str
) -> None:
    popen = subprocess.Popen
    code = f"import sys; sys.{channel}.buffer.write(b'x' * 1000)"
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda args, **kw: popen(
            args if args[0] == "taskkill" else [sys.executable, "-c", code], **kw
        ),
    )
    monkeypatch.setattr(cloc, "MAX_CLOC_OUTPUT_BYTES", 100, raising=False)
    monkeypatch.setattr(cloc, "is_cloc_available", lambda: True)
    (tmp_path / "pyproject.toml").write_text(
        '[[tool.slopscope.profiles]]\nname = "code"\n', encoding="utf-8"
    )
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_bytes(b"old snapshot")
    options = ["--profile", "code", "--total-only"] if profile else []
    out, err = io.StringIO(), io.StringIO()
    assert cli.run([str(tmp_path), "--engine", engine, *options], stdout=out, stderr=err) == 2
    assert out.getvalue() == ""
    assert "output exceeded 100 bytes" in err.getvalue()
    assert snapshot.read_bytes() == b"old snapshot"


@pytest.mark.parametrize("platform", ["posix", "nt"])
@pytest.mark.parametrize("wrapper_exited", [False, True])
@pytest.mark.parametrize("failure", ["overflow", "timeout", "interrupt", "exit"])
def test_capture_failure_kills_tree_and_reaps_wrapper(
    monkeypatch: pytest.MonkeyPatch, platform: str, wrapper_exited: bool, failure: str
) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from slopscope import _capture

    process = Mock(
        pid=12345, args=["synthetic"], stdout=io.BytesIO(b"x" * 60), stderr=io.BytesIO(b"y" * 60)
    )
    if wrapper_exited:
        process.kill.side_effect = ProcessLookupError
    error = {
        "overflow": _capture.CaptureError,
        "timeout": subprocess.TimeoutExpired,
        "interrupt": KeyboardInterrupt,
        "exit": SystemExit,
    }[failure]
    if failure != "overflow":
        exception = subprocess.TimeoutExpired("synthetic", 1) if failure == "timeout" else error()
        monkeypatch.setattr(_capture, "_wait_for_exit", Mock(side_effect=exception))
    group_kill, tree_kill = Mock(), Mock()
    monkeypatch.setattr(_capture, "os", SimpleNamespace(name=platform, killpg=group_kill))
    monkeypatch.setattr(subprocess, "run", tree_kill)
    with pytest.raises(error):
        _capture.capture_process(
            process, timeout=1, max_bytes=100 if failure == "overflow" else 120, label="synthetic"
        )
    assert process.stdout.closed and process.stderr.closed
    process.kill.assert_called_once_with()
    assert process.wait.call_args.kwargs == {"timeout": 5}
    process.communicate.assert_not_called()
    if platform == "posix":
        group_kill.assert_called_once()
        tree_kill.assert_not_called()
    else:
        tree_kill.assert_called_once_with(
            ["taskkill", "/PID", "12345", "/T", "/F"], capture_output=True, check=False, timeout=5
        )


@pytest.mark.parametrize("command", ["cloc", "git"])
@pytest.mark.parametrize("channel", ["stdout", "stderr"])
def test_overflow_stops_descendant_retaining_pipes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, channel: str
) -> None:
    import time

    ready, completed = tmp_path / "ready", tmp_path / "completed"
    # Windows has no harmless existence probe: there a short-lived holder must not finish.
    holder_seconds = CHILD_SECONDS if os.name == "posix" else 1
    holder = (
        "import os,pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); "
        f"time.sleep({holder_seconds}); pathlib.Path(sys.argv[2]).touch()"
    )
    wrapper = (
        "import pathlib,subprocess,sys,time; "
        "subprocess.Popen([sys.executable, '-c', sys.argv[1], *sys.argv[2:]]); "
        "ready=pathlib.Path(sys.argv[2]); "
        f"deadline=time.monotonic()+{HANG_GUARD_SECONDS}; "
        "\nwhile not (ready.exists() and ready.stat().st_size): "
        "assert time.monotonic()<deadline; time.sleep(0.01)\n"
        f"sys.{channel}.buffer.write(b'x'*65537); sys.{channel}.buffer.flush(); "
        f"time.sleep({CHILD_SECONDS})"
    )
    popen = subprocess.Popen
    children: list[subprocess.Popen[bytes]] = []

    def launch(args: list[str], **kwargs: object) -> subprocess.Popen[bytes]:
        process = popen(
            args
            if args[0] == "taskkill"
            else [sys.executable, "-c", wrapper, holder, str(ready), str(completed)],
            **kwargs,
        )  # type: ignore[call-overload]
        children.append(process)
        return process  # type: ignore[no-any-return]

    monkeypatch.setattr(subprocess, "Popen", launch)
    if command == "cloc":
        monkeypatch.setattr(cloc, "MAX_CLOC_OUTPUT_BYTES", 65536)
        assert "output exceeded" in cloc.run_command(["cloc"]).stderr
    else:
        monkeypatch.setattr(fallback, "MAX_GIT_DISCOVERY_OUTPUT_BYTES", 65536)
        with pytest.raises(fallback.GitDiscoveryError, match="output exceeded"):
            fallback.run_git_ls_files(tmp_path)
    assert ready.exists()
    assert children[0].poll() is not None
    assert children[0].stdout is not None and children[0].stdout.closed
    assert children[0].stderr is not None and children[0].stderr.closed
    # The tree must stop the holder before it finishes its bounded task.
    if os.name == "posix":
        assert_process_gone(wait_for_pid(ready))
    else:
        time.sleep(1.2)
    assert not completed.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="owned POSIX process groups")
@pytest.mark.parametrize("returncode", [0, 7])
@pytest.mark.parametrize("ignore_term", [False, True])
def test_wrapper_exit_retires_redirected_descendant(
    tmp_path: Path, returncode: int, ignore_term: bool
) -> None:
    import os
    import signal
    import time

    from slopscope import _capture

    ready = tmp_path / "child.pid"
    holder = (
        "import os,pathlib,signal,sys,time; "
        + ("signal.signal(signal.SIGTERM, signal.SIG_IGN); " if ignore_term else "")
        + "pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)"
    )
    wrapper = (
        "import pathlib,subprocess,sys,time; "
        "subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]], "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
        "ready=pathlib.Path(sys.argv[2]); deadline=time.monotonic()+5; "
        "\nwhile not ready.exists() and time.monotonic()<deadline: time.sleep(0.01)\n"
        "assert ready.exists(); print('result'); print('diagnostic', file=sys.stderr); "
        "sys.exit(int(sys.argv[3]))"
    )
    unrelated = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True
    )
    process = subprocess.Popen(
        [sys.executable, "-c", wrapper, holder, str(ready), str(returncode)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    cleaned = False
    try:
        started = time.monotonic()
        result = _capture.capture_process(process, timeout=5, max_bytes=100, label="synthetic")
        assert result.args == process.args
        assert result.returncode == returncode
        assert result.stdout == b"result\n"
        assert result.stderr == b"diagnostic\n"
        assert time.monotonic() - started < 8
        child_pid = int(ready.read_text())
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.01)
        else:
            pytest.fail("redirected descendant survived wrapper completion")
        cleaned = True
        assert unrelated.poll() is None
    finally:
        if not cleaned:
            with contextlib.suppress(OSError):
                os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=5)
        unrelated.kill()
        unrelated.wait(timeout=5)


@pytest.mark.parametrize("failure", ["permission", "survivor"])
def test_unconfirmed_group_cleanup_is_bounded_domain_error(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from slopscope import _capture

    process = Mock(pid=12345, args=["synthetic"], stdout=io.BytesIO(), stderr=io.BytesIO())
    group_kill = Mock(
        side_effect=PermissionError("private detail") if failure == "permission" else None
    )
    monkeypatch.setattr(_capture, "os", SimpleNamespace(name="posix", killpg=group_kill))
    # Fake PIDs: keep membership unknown so the probe semantics stay under test.
    monkeypatch.setattr(_capture, "_group_has_other_members", lambda pgid, **_: True)
    monkeypatch.setattr(_capture, "_wait_for_exit", Mock())
    monkeypatch.setattr(_capture, "_GROUP_TERM_SECONDS", 0.01)
    monkeypatch.setattr(_capture, "_GROUP_KILL_SECONDS", 0.01)
    with pytest.raises(
        _capture.CaptureError, match="could not confirm synthetic process-group cleanup"
    ):
        _capture.capture_process(process, timeout=1, max_bytes=100, label="synthetic")
    process.kill.assert_not_called()  # A failed post-reap probe must never trigger signalling.
    assert group_kill.call_count < 20


def test_group_cleanup_retries_transient_probe_permission_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from slopscope import _capture

    process = Mock(
        pid=12345,
        args=["synthetic"],
        returncode=7,
        stdout=io.BytesIO(b"output"),
        stderr=io.BytesIO(),
    )
    group_kill = Mock(
        side_effect=[None, PermissionError("transient"), ProcessLookupError(), ProcessLookupError()]
    )
    monkeypatch.setattr(_capture, "os", SimpleNamespace(name="posix", killpg=group_kill))
    # Fake PIDs: keep membership unknown so the probe semantics stay under test.
    monkeypatch.setattr(_capture, "_group_has_other_members", lambda pgid, **_: True)
    monkeypatch.setattr(_capture, "_wait_for_exit", Mock())
    result = _capture.capture_process(process, timeout=1, max_bytes=100, label="synthetic")
    assert result.returncode == 7 and result.stdout == b"output"
    assert group_kill.call_count == 4  # One final harmless absence probe follows reap.


def test_group_cleanup_retries_transient_signal_permission_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from slopscope import _capture

    process = Mock(
        pid=12345,
        args=["synthetic"],
        returncode=0,
        stdout=io.BytesIO(b"output"),
        stderr=io.BytesIO(),
    )
    # SIGTERM delivery is refused once (zombie-only group), then succeeds; the
    # group is gone at the next probe.
    group_kill = Mock(
        side_effect=[PermissionError("transient"), None, ProcessLookupError(), ProcessLookupError()]
    )
    monkeypatch.setattr(_capture, "os", SimpleNamespace(name="posix", killpg=group_kill))
    # Fake PIDs: keep membership unknown so the probe semantics stay under test.
    monkeypatch.setattr(_capture, "_group_has_other_members", lambda pgid, **_: True)
    monkeypatch.setattr(_capture, "_wait_for_exit", Mock())
    result = _capture.capture_process(process, timeout=1, max_bytes=100, label="synthetic")
    assert result.returncode == 0 and result.stdout == b"output"
    assert [call.args[1] for call in group_kill.call_args_list] == [
        signal.SIGTERM,
        signal.SIGTERM,
        0,
        0,
    ]
