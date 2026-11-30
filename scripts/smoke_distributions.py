"""Install built artifacts separately and smoke their public commands outside the checkout."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from functools import partial
from pathlib import Path

VENV_TIMEOUT = 60
INSTALL_TIMEOUT = 300
COMMAND_TIMEOUT = 30

CHECK_ISOLATED_IMPORT = """
import importlib.util
import pathlib
import sys

import slopscope

artifact = sys.argv[1]
if not pathlib.Path(slopscope.__file__).is_relative_to(sys.prefix):
    sys.exit(f"{artifact}: isolated import resolved slopscope outside the test environment")
if importlib.util.find_spec("rich") is not None:
    sys.exit(f"{artifact}: isolated import unexpectedly found Rich")
"""


def run_stage(
    command: list[str],
    *,
    artifact: Path,
    stage: str,
    cwd: Path,
    timeout: float,
    env: dict[str, str] | None = None,
    capture_output: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            command, cwd=cwd, env=env, check=True, timeout=timeout, capture_output=capture_output
        )
    except subprocess.TimeoutExpired:
        raise SystemExit(f"{artifact.name}: {stage} timed out after {timeout:g}s") from None
    except subprocess.CalledProcessError as error:
        detail = error.stderr.decode(errors="replace").strip() if error.stderr else ""
        message = f"{artifact.name}: {stage} failed with exit code {error.returncode}"
        raise SystemExit(f"{message}: {detail}" if detail else message) from None


def smoke(artifact: Path) -> None:
    artifact = artifact.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="slopscope-package-") as temporary:
        root = Path(temporary)
        environment = root / "venv"
        run = partial(run_stage, artifact=artifact, cwd=root)
        run(
            ["uv", "venv", "--python", sys.executable, str(environment)],
            stage="virtual environment creation",
            timeout=VENV_TIMEOUT,
        )
        scripts = environment / ("Scripts" if os.name == "nt" else "bin")
        python = scripts / ("python.exe" if os.name == "nt" else "python")
        env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTHONHOME"}}
        run(
            ["uv", "pip", "install", "--python", str(python), "--no-deps", str(artifact)],
            stage="artifact installation",
            timeout=INSTALL_TIMEOUT,
            env=env,
        )
        run(
            [str(python), "-I", "-c", CHECK_ISOLATED_IMPORT, artifact.name],
            stage="isolated import",
            timeout=COMMAND_TIMEOUT,
            env=env,
        )
        fixture = root / "fixture"
        fixture.mkdir()
        (fixture / "example.py").write_text("answer = 42\nprint(answer)\n", encoding="utf-8")
        for name in ("slopscope", "count-lines-of-code"):
            command = scripts / (f"{name}.exe" if os.name == "nt" else name)
            run(
                [str(command), "--help"],
                stage=f"{name} --help",
                timeout=COMMAND_TIMEOUT,
                env=env,
                capture_output=True,
            )
            result = run(
                [str(command), "--engine", "python", "--format", "json", str(fixture)],
                stage=f"{name} JSON report",
                timeout=COMMAND_TIMEOUT,
                env=env,
                capture_output=True,
            )
            try:
                report = json.loads(result.stdout)
            except (json.JSONDecodeError, UnicodeDecodeError) as error:
                raise SystemExit(
                    f"{artifact.name}: {name} JSON report is invalid: {error}"
                ) from None
            expected_rows = [
                {"language": language, "files": 1, "blank": 0, "comment": 0, "code": 2}
                for language in ("Python", "SUM")
            ]
            if (
                not isinstance(report, dict)
                or report.get("engine") != "python"
                or report.get("language_rows") != expected_rows
            ):
                raise SystemExit(
                    f"{artifact.name}: {name} JSON report has unexpected engine or counts: "
                    f"{report!r}"
                )
        print(f"Installed commands passed: {artifact.name}", flush=True)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("usage: smoke_distributions.py ARTIFACT [ARTIFACT ...]")
    for argument in sys.argv[1:]:
        smoke(Path(argument))
