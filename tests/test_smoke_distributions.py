import subprocess
import sys
from pathlib import Path

import pytest

SMOKE_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "smoke_distributions.py"
FAKE_INSTALL = r"""
import json
import runpy
import subprocess
import sys
from unittest.mock import patch

script, artifact, scenario = sys.argv[1:]
run = subprocess.run

def fake_run(command, **kwargs):
    if command[0] == "uv" or "--help" in command:
        return subprocess.CompletedProcess(command, 0)
    if command[1:3] == ["-I", "-c"]:
        if scenario == "wrong-provenance":
            fake_module = (
                "import sys, types; "
                "package = types.ModuleType('slopscope'); "
                "package.__file__ = '/outside-venv/slopscope/__init__.py'; "
                "sys.modules['slopscope'] = package; "
            )
            return run(
                [sys.executable, "-I", "-O", "-c", fake_module + command[3], *command[4:]],
                **kwargs,
            )
        return subprocess.CompletedProcess(command, 0)
    if scenario == "failed-command":
        return run([sys.executable, "-c", "import sys; sys.exit('boom')"], **kwargs)
    if scenario == "stalled-command":
        rows = [
            {"language": language, "files": 1, "blank": 0, "comment": 0, "code": 2}
            for language in ("Python", "SUM")
        ]
        report = json.dumps({"engine": "python", "language_rows": rows})
        # Exercise the real subprocess timeout with a shorter deadline.
        if kwargs.get("timeout") is not None:
            kwargs["timeout"] = min(kwargs["timeout"], 0.25)
        stalled_report = f"import time; time.sleep(1); print({report!r})"
        return run([sys.executable, "-c", stalled_report], **kwargs)
    return run([sys.executable, "-c", "print('{\"engine\": \"wrong\"}')"], **kwargs)

sys.argv = [script, artifact]
with patch("subprocess.run", fake_run):
    runpy.run_path(script, run_name="__main__")
"""


@pytest.mark.parametrize(
    ("scenario", "diagnostic"),
    [
        ("wrong-report", "slopscope JSON report"),
        ("wrong-provenance", "isolated import"),
    ],
)
def test_optimized_smoke_rejects_bad_results(
    tmp_path: Path, scenario: str, diagnostic: str
) -> None:
    assert_smoke_failure(tmp_path, scenario, diagnostic)


def test_smoke_times_out_stalled_command(tmp_path: Path) -> None:
    assert_smoke_failure(tmp_path, "stalled-command", "slopscope JSON report timed out")


def test_smoke_names_artifact_and_stage_of_failed_command(tmp_path: Path) -> None:
    assert_smoke_failure(
        tmp_path, "failed-command", "slopscope JSON report failed with exit code 1: boom"
    )


def assert_smoke_failure(tmp_path: Path, scenario: str, diagnostic: str) -> None:
    artifact = tmp_path / "slopscope-test.whl"
    artifact.touch()
    result = subprocess.run(
        [sys.executable, "-O", "-c", FAKE_INSTALL, str(SMOKE_SCRIPT), str(artifact), scenario],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0, result.stdout
    assert artifact.name in result.stderr
    assert diagnostic in result.stderr
