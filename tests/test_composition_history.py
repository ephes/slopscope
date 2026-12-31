from __future__ import annotations

import io
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from slopscope import cli, composition, composition_render
from slopscope.composition_baseline import HEADLINE_METRICS
from slopscope.composition_history import history_point
from slopscope.report import CompositionFailure


class CompositionHistoryTest(TestCase):
    def test_snapshot_cannot_overwrite_a_history_record(self) -> None:
        with TemporaryDirectory() as workspace:
            directory = Path(workspace) / "history"
            args = ["--composition", "--record-history", str(directory), workspace]
            self.assertEqual(cli.run(args, stdout=io.StringIO()), 0)
            (record,) = directory.glob("slopscope-*.json")
            original = record.read_bytes()
            for path in (directory / "slopscope-report.json", record, directory):
                with self.subTest(path=path.name):
                    errors = io.StringIO()
                    status = cli.run(
                        [*args, "--snapshot", str(path)], stdout=io.StringIO(), stderr=errors
                    )
                    self.assertEqual(status, 2)
                    self.assertIn("reserved for composition history", errors.getvalue())
                    self.assertEqual(list(directory.iterdir()), [record])
                    self.assertEqual(record.read_bytes(), original)

    def test_staging_cleanup_failure_preserves_successful_capture(self) -> None:
        with TemporaryDirectory() as workspace:
            directory = Path(workspace) / "history"
            args = ["--composition", "--record-history", str(directory), workspace]
            with patch.object(Path, "unlink", side_effect=PermissionError("cleanup denied")):
                self.assertEqual(cli.run(args, stdout=io.StringIO()), 0)
            output = io.StringIO()
            self.assertEqual(
                cli.run(["--history", str(directory), "--format", "json"], stdout=output), 0
            )
            self.assertEqual(len(json.loads(output.getvalue())), 1)

    def test_capture_reports_whether_history_survived_output_failure(self) -> None:
        class ClosedPipe(io.StringIO):
            def flush(self) -> None:
                raise BrokenPipeError("closed pipe")

        with TemporaryDirectory() as workspace:
            directory = Path(workspace) / "history"
            args = ["--composition", "--record-history", str(directory), workspace]
            errors = io.StringIO()
            self.assertEqual(cli.run(args, stdout=ClosedPipe(), stderr=errors), 2)
            (record,) = directory.glob("slopscope-*.json")
            self.assertIn(f"history record {record} published", errors.getvalue())
            output = io.StringIO()
            self.assertEqual(
                cli.run(["--history", str(directory), "--format", "json"], stdout=output), 0
            )
            self.assertEqual(len(json.loads(output.getvalue())), 1)

            with patch("slopscope.composition_history.os.link", side_effect=OSError("link failed")):
                output, errors = io.StringIO(), io.StringIO()
                self.assertEqual(cli.run(args, stdout=output, stderr=errors), 2)
            self.assertIn("could not record composition history: link failed", errors.getvalue())
            self.assertEqual(output.getvalue(), "")
            self.assertEqual(list(directory.iterdir()), [record])

    def test_history_rejects_missing_or_mistyped_measurement_settings(self) -> None:
        with TemporaryDirectory() as workspace:
            directory = Path(workspace)
            report = composition.build_composition_report(
                directory, excluded_paths=(), admissions={}
            )
            point = history_point(
                report,
                root=report.path.resolve(),
                captured_at=datetime.fromisoformat("2026-05-01T00:00Z"),
            )
            for field, value in (
                ("include_globs", None),
                ("test_dirs", "tests"),
                ("min_duplicate_tokens", True),
            ):
                with self.subTest(field=field):
                    settings = report.settings.as_mapping()
                    if value is None:
                        del settings[field]
                    else:
                        settings[field] = value
                    record = {"history_version": 1, **point, "settings": settings}
                    (directory / "slopscope-run.json").write_text(json.dumps(record))
                    output, errors = io.StringIO(), io.StringIO()
                    status = cli.run(["--history", workspace], stdout=output, stderr=errors)
                    self.assertEqual(status, 2)
                    self.assertIn(field, errors.getvalue())
                    self.assertEqual(output.getvalue(), "")

    def test_cli_retains_concurrent_runs_and_preserves_prior_measurements(self) -> None:
        with TemporaryDirectory() as workspace:
            root = Path(workspace) / "repo"
            root.mkdir()
            directory = Path(workspace) / "history"
            args = [
                "--composition",
                "--record-history",
                str(directory),
                "--format",
                "json",
                str(root),
            ]

            def capture() -> None:
                errors = io.StringIO()
                status = cli.run(args, stdout=io.StringIO(), stderr=errors)
                self.assertEqual(status, 0, errors.getvalue())

            capture()
            first = next(directory.glob("slopscope-*.json"))
            original = first.read_bytes()
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(capture) for _ in range(2)]
                for future in futures:
                    future.result()
            records = list(directory.glob("slopscope-*.json"))
            self.assertEqual(len(records), 3)
            for record in records:
                point = json.loads(record.read_bytes())
                self.assertEqual(point["root"], str(root.resolve()))
                self.assertEqual(point["history_version"], 1)
            report = composition.build_composition_report(root, excluded_paths=(), admissions={})
            incomplete = replace(report, failures=(CompositionFailure("app.py", "syntax"),))
            with patch.object(cli, "_build_composition_report", return_value=incomplete):
                self.assertEqual(cli.run(args, stdout=io.StringIO(), stderr=io.StringIO()), 1)
            self.assertEqual(set(records), set(directory.glob("slopscope-*.json")))
            self.assertEqual(first.read_bytes(), original)

    def test_history_preserves_snapshot_measurements_and_context(self) -> None:
        report = composition.build_composition_report(Path("."), excluded_paths=(), admissions={})
        counts = composition.analyze_source("value = 1\n\n# comment\n").counts
        report = replace(report, total=replace(report.total, files=1, counts=counts))
        snapshot = json.loads(composition_render.render_composition_json(report))
        time = datetime.fromisoformat("2026-05-03T12:10:00+02:00")
        point = history_point(report, root=report.path.resolve(), captured_at=time)
        assert point["captured_at"] == "2026-05-03T10:10:00+00:00"
        assert point["total"] == {name: snapshot["total"][name] for name in HEADLINE_METRICS}
        for key in ("analyzer", "detectors", "settings", "schema_version"):
            assert point[key] == snapshot[key]
        assert point["kinds"] == {
            kind["name"]: {name: kind[name] for name in HEADLINE_METRICS}
            for kind in snapshot["kinds"]
        }
        assert "files" not in point
        with self.assertRaisesRegex(ValueError, "incomplete"):
            history_point(
                replace(report, failures=(CompositionFailure("app.py", "syntax"),)),
                root=report.path.resolve(),
                captured_at=time,
            )
        with self.assertRaisesRegex(ValueError, "time zone"):
            history_point(report, root=report.path.resolve(), captured_at=time.replace(tzinfo=None))

    def test_cli_history_orders_runs_and_marks_comparison_gaps(self) -> None:
        with TemporaryDirectory() as workspace:
            directory = Path(workspace)
            report = composition.build_composition_report(
                directory, excluded_paths=(), admissions={}
            )
            for day, count in ((4, 5), (2, 9), (1, 7), (3, 6)):
                time = datetime.fromisoformat(f"2026-05-0{day}T10:00:00+00:00")
                measurement = replace(
                    report,
                    total=replace(report.total, files=count),
                    kinds=tuple(
                        replace(kind, files=count) if kind.name == "source" else kind
                        for kind in report.kinds
                    ),
                )
                if day == 4:
                    measurement = replace(measurement, path=directory / "other")
                if day == 3:
                    measurement = replace(measurement, settings=replace(report.settings, limit=1))
                record = {
                    "history_version": 1,
                    **history_point(measurement, root=measurement.path, captured_at=time),
                }
                (directory / f"slopscope-{5 - day}.json").write_text(json.dumps(record))
            args = ["--history", str(directory), "--limit", "3"]
            output = io.StringIO()
            self.assertEqual(cli.run([*args, "--format", "json"], stdout=output), 0)
            rows = json.loads(output.getvalue())
            self.assertEqual([row["total"]["files"] for row in rows], [9, 6, 5])
            self.assertIsNone(rows[0]["delta"])
            self.assertEqual(rows[1]["delta"]["files"], -3)
            self.assertEqual(rows[2]["changed_context"], ["root"])
            self.assertIsNone(rows[2]["delta"])
            output = io.StringIO()
            self.assertEqual(cli.run(args, stdout=output), 0)
            self.assertIn("files 6 (-3)", output.getvalue())
            self.assertIn("Comparison gap: root", output.getvalue())
            lines = output.getvalue().splitlines()
            self.assertEqual(
                [line for line in lines if line.startswith("Repository: ")],
                [f"Repository: {rows[0]['root']}", f"Repository: {rows[2]['root']}"],
            )
            self.assertTrue(all(len(line) <= 90 for line in lines if line.startswith("  ")))
            path = directory / "slopscope-4.json"
            saved = json.loads(path.read_bytes())
            for defect in ("missing kind", "extra files", "missing files"):
                with self.subTest(defect=defect):
                    kinds = dict(saved["kinds"])
                    if defect == "missing kind":
                        del kinds["tests"]
                    else:
                        kinds["source"] = {
                            **kinds["source"],
                            "files": 8 if defect == "extra files" else 6,
                        }
                    path.write_text(json.dumps({**saved, "kinds": kinds}))
                    output, errors = io.StringIO(), io.StringIO()
                    self.assertEqual(cli.run(args, stdout=output, stderr=errors), 2)
                    self.assertIn(path.name, errors.getvalue())
                    self.assertEqual(output.getvalue(), "")
            path.write_text(json.dumps(saved))
            (directory / "slopscope-bad.json").write_text('{"history_version":true}')
            errors = io.StringIO()
            output = io.StringIO()
            self.assertEqual(cli.run(args, stderr=errors, stdout=output), 2)
            self.assertIn("slopscope-bad.json", errors.getvalue())
            self.assertEqual(output.getvalue(), "")
