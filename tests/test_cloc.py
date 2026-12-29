from __future__ import annotations

import csv
import io
import shutil
import subprocess
import unicodedata
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from slopscope import cloc
from slopscope.report import FileRow, LanguageRow


def test_cloc_availability_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_which(executable: str) -> str:
        return f"/usr/bin/{executable}"

    monkeypatch.setattr("slopscope.cloc.shutil.which", fake_which)

    assert cloc.is_cloc_available()


def test_cloc_availability_detection_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_which(executable: str) -> None:
        return None

    monkeypatch.setattr("slopscope.cloc.shutil.which", fake_which)

    assert not cloc.is_cloc_available()


def test_build_language_summary_command() -> None:
    assert cloc.build_language_summary_command(Path(".")) == [
        "cloc",
        str(Path(".").resolve()),
        "--vcs=git",
        "--csv",
        "--csv-delimiter=\x1f",
        "--quiet",
    ]


def test_build_file_summary_command() -> None:
    assert cloc.build_file_summary_command(Path(".")) == [
        "cloc",
        str(Path(".").resolve()),
        "--vcs=git",
        "--by-file",
        "--csv",
        "--csv-delimiter=\x1f",
        "--quiet",
    ]


def test_build_file_summary_command_accepts_custom_executable() -> None:
    assert cloc.build_file_summary_command("src", executable="custom-cloc") == [
        "custom-cloc",
        str(Path("src").resolve()),
        "--vcs=git",
        "--by-file",
        "--csv",
        "--csv-delimiter=\x1f",
        "--quiet",
    ]


def test_run_file_summary_uses_file_summary_command(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run_command(command: Sequence[str]) -> cloc.ClocResult:
        calls.append(list(command))
        return cloc.ClocResult(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("slopscope.cloc.run_command", fake_run_command)

    result = cloc.run_file_summary("src", executable="custom-cloc")

    assert result == cloc.ClocResult(returncode=0, stdout="", stderr="")
    assert calls == [
        cloc.build_file_summary_command("src", executable="custom-cloc"),
    ]


def test_parse_language_summary_csv_preserves_sum_row() -> None:
    output = """language,filename,blank,comment,code
Python,2,10,4,90
Markdown,1,3,0,20
SUM,3,13,4,110
"""

    rows = cloc.parse_language_summary_csv(output)

    assert rows == [
        LanguageRow(language="Python", files=2, blank=10, comment=4, code=90),
        LanguageRow(language="Markdown", files=1, blank=3, comment=0, code=20),
        LanguageRow(language="SUM", files=3, blank=13, comment=4, code=110),
    ]


def test_parse_language_summary_csv_rejects_repeated_sum_rows() -> None:
    output = """language,filename,blank,comment,code
Python,2,10,4,90
SUM,2,10,4,90
" SUM ",99,0,0,999
"""

    with pytest.raises(cloc.ClocParseError, match="row 4: repeated SUM row"):
        cloc.parse_language_summary_csv(output)


def test_parse_language_summary_csv_accepts_files_column() -> None:
    output = (
        'files,language,blank,comment,code,"github.com/AlDanial/cloc v 2.08"\n'
        "2,Python,10,4,90\n"
        "1,TOML,3,0,20\n"
        "3,SUM,13,4,110\n"
    )

    rows = cloc.parse_language_summary_csv(output)

    assert rows == [
        LanguageRow(language="Python", files=2, blank=10, comment=4, code=90),
        LanguageRow(language="TOML", files=1, blank=3, comment=0, code=20),
        LanguageRow(language="SUM", files=3, blank=13, comment=4, code=110),
    ]


@pytest.mark.parametrize(
    "record", [",app.py,1,1,1", "Python,,1,1,1", "Python,1,0,0,bad", "Python,1,0,0"]
)
def test_parse_language_summary_csv_rejects_malformed_rows(record: str) -> None:
    output = "language,filename,blank,comment,code\n" + record + "\n"
    with pytest.raises(cloc.ClocParseError, match="invalid cloc CSV"):
        cloc.parse_language_summary_csv(output)


@pytest.mark.parametrize(
    "output",
    [
        "",
        "language,filename,blank,comment,code\n",
    ],
)
def test_parse_language_summary_csv_without_rows(output: str) -> None:
    assert cloc.parse_language_summary_csv(output) == []


def test_parse_file_summary_csv_returns_file_rows() -> None:
    output = """language,filename,blank,comment,code
Python,src/slopscope/cli.py,2,3,40
Markdown,README.md,4,0,20
SUM,,6,3,60
"""

    rows = cloc.parse_file_summary_csv(output)

    assert rows == [
        FileRow(language="Python", path="src/slopscope/cli.py", blank=2, comment=3, code=40),
        FileRow(language="Markdown", path="README.md", blank=4, comment=0, code=20),
    ]


def test_parse_file_summary_csv_accepts_cloc_metadata_column() -> None:
    output = (
        'language,filename,blank,comment,code,"github.com/AlDanial/cloc v 2.08"\n'
        "Python,src/slopscope/cli.py,2,3,40\n"
        "TOML,pyproject.toml,1,0,20\n"
        "SUM,,3,3,60\n"
    )

    rows = cloc.parse_file_summary_csv(output)

    assert rows == [
        FileRow(language="Python", path="src/slopscope/cli.py", blank=2, comment=3, code=40),
        FileRow(language="TOML", path="pyproject.toml", blank=1, comment=0, code=20),
    ]


@pytest.mark.parametrize(
    "record", [",app.py,1,1,1", "Python,,1,1,1", "Python,1,0,0,bad", "Python,1,0,0"]
)
def test_parse_file_summary_csv_rejects_malformed_rows(record: str) -> None:
    output = "language,filename,blank,comment,code\n" + record + "\n"
    with pytest.raises(cloc.ClocParseError, match="invalid cloc CSV"):
        cloc.parse_file_summary_csv(output)


@pytest.mark.parametrize(
    "output",
    [
        "",
        "language,filename,blank,comment,code\n",
    ],
)
def test_parse_file_summary_csv_without_rows(output: str) -> None:
    assert cloc.parse_file_summary_csv(output) == []


@pytest.mark.parametrize(
    "filename",
    ["hello\nworld.py", "hello\r\nworld.py", "a,b.py", "a\tb.py", " leading.py", "trailing.py "],
)
def test_parse_file_summary_csv_preserves_filename(filename: str) -> None:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["language", "filename", "blank", "comment", "code", "cloc metadata"])
    writer.writerow([" Python ", filename, " 1 ", " 2 ", " 3 ", ""])
    assert cloc.parse_file_summary_csv(output.getvalue()) == [
        FileRow(language="Python", path=filename, blank=1, comment=2, code=3)
    ]


@pytest.mark.parametrize(
    "columns,record",
    [
        ("language,filename,blank,comment,code,code", "Python,1,0,0,999,1"),
        ("language,filename,filename,blank,comment,code", "Python,999,1,0,0,1"),
        ("language,filename,blank,comment,code, Code ", "Python,1,0,0,999,1"),
        ("language,filename,files,blank,comment,code", "Python,999,1,0,0,1"),
    ],
)
@pytest.mark.parametrize("parser", [cloc.parse_language_summary_csv, cloc.parse_file_summary_csv])
def test_csv_rejects_ambiguous_headers(
    columns: str, record: str, parser: Callable[[str], object]
) -> None:
    with pytest.raises(cloc.ClocParseError, match="columns"):
        parser(columns + "\n" + record + "\n")


@pytest.mark.parametrize("file_report", [False, True])
def test_csv_record_budget_precedes_domain_conversion(
    monkeypatch: pytest.MonkeyPatch, file_report: bool
) -> None:
    monkeypatch.setattr(cloc, "MAX_CLOC_CSV_ROWS", 3, raising=False)
    parse = cloc.parse_file_summary_csv if file_report else cloc.parse_language_summary_csv
    row_parser = "_parse_file_row" if file_report else "_parse_language_row"
    original = getattr(cloc, row_parser)
    admitted = 0

    def counted(row: dict[str, str | None]) -> object:
        nonlocal admitted
        admitted += 1
        return original(row)

    monkeypatch.setattr(cloc, row_parser, counted)
    header = "language,filename,blank,comment,code\n"
    rows = "".join(f"Python,{i},0,0,1\n" for i in range(3))
    assert len(parse(header + rows)) == 3
    assert admitted == 3
    admitted = 0
    with pytest.raises(cloc.ClocParseError, match="row limit"):
        parse(header + rows + "Python,excess,0,0,1\n" * 100)
    assert admitted == 3


def test_file_summary_keeps_commas_in_file_names() -> None:
    output = (
        'language\x1ffilename\x1fblank\x1fcomment\x1fcode\x1f"cloc, v 2.12"\n'
        "Markdown\x1fdocs/Foo, Bar.md\x1f1\x1f0\x1f2\n"
        "SUM\x1f\x1f1\x1f0\x1f2\n"
    )

    assert cloc.parse_file_summary_csv(output) == [FileRow("Markdown", "docs/Foo, Bar.md", 1, 0, 2)]


@pytest.mark.skipif(
    shutil.which("cloc") is None or shutil.which("git") is None, reason="needs cloc and git"
)
def test_real_cloc_counts_files_with_non_ascii_and_comma_names(tmp_path: Path) -> None:
    names = {"src/größe/übersicht.py", "src/日本語.py", "docs/Foo, Bar.md", "src/plain.py"}
    for name in names:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {name}\nx = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)

    result = cloc.run_file_summary(tmp_path)
    rows = cloc.parse_file_summary_csv(result.stdout, root=tmp_path)

    assert {unicodedata.normalize("NFC", row.path) for row in rows} == names
