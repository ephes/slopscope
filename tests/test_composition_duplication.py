from __future__ import annotations

import gc
import io
import textwrap
import tokenize
import weakref
from collections.abc import Iterator, Sequence
from pathlib import Path
from types import GeneratorType
from typing import Any

import pytest

from slopscope import composition, composition_duplication, fallback
from slopscope.report import (
    CompositionDuplicateBlock,
    CompositionDuplicateOccurrence,
    CompositionFileRow,
)

EXCLUDES = tuple(sorted(fallback.DEFAULT_EXCLUDED_PATH_SEGMENTS))

BLOCK = """
def build(values):
    total = 0
    for value in values:
        if value > 10:
            total += value * 2
        else:
            total -= value
    return {"total": total, "count": len(values)}
""".lstrip("\n")


def segments(source: str, interner: dict[str, int]) -> tuple[composition_duplication.Segment, ...]:
    text = textwrap.dedent(source).lstrip("\n")
    analysis = composition.analyze_source(text)
    tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    return composition_duplication.token_segments(tokens, analysis.line_categories, interner)


def write(root: Path, relative_path: str, text: str) -> None:
    path = root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")


def test_segments_skip_comments_layout_and_break_at_docstrings() -> None:
    interner: dict[str, int] = {}
    result = segments(
        '''
        x = 1  # comment

        def f():
            """Docstring."""
            return x
        ''',
        interner,
    )

    words = {token_id: word for word, token_id in interner.items()}
    assert [[words[token_id] for token_id in segment.ids] for segment in result] == [
        ["x", "=", "1", "def", "f", "(", ")", ":"],
        ["return", "x"],
    ]
    assert [list(segment.anchors) for segment in result] == [[0, 3], [0]]


def test_search_skips_non_anchor_positions_on_long_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    source = "values = (" + "1, " * 2048 + ")\nstop = 2\npass\n"
    interner: dict[str, int] = {}
    first = segments(source, interner)
    second = segments(source, interner)
    scanned_positions = 0
    hashed_windows = 0

    def track_positions(stop: int) -> Iterator[int]:
        nonlocal scanned_positions
        for position in range(stop):
            scanned_positions += 1
            yield position

    def track_hash(value: bytes) -> int:
        nonlocal hashed_windows
        hashed_windows += 1
        return hash(value)

    monkeypatch.setattr(composition_duplication, "range", track_positions, raising=False)
    monkeypatch.setattr(composition_duplication, "hash", track_hash, raising=False)
    result = composition_duplication.find_duplicates([first, second], min_tokens=4)

    occurrence = composition_duplication.Occurrence
    assert result.blocks == (
        composition_duplication.Block(
            len(first[0].ids), (occurrence(0, 1, 3), occurrence(1, 1, 3))
        ),
    )
    assert result.intervals == {0: [(1, 3)], 1: [(1, 3)]}
    # Line two has exactly enough tokens left for its window; line three is too short.
    assert hashed_windows == 4
    assert scanned_positions <= hashed_windows


def test_identical_blocks_are_found_once_with_every_occurrence(tmp_path: Path) -> None:
    write(tmp_path, "src/a.py", BLOCK)
    write(tmp_path, "src/b.py", "import os\n\n" + BLOCK.replace("build", "build"))
    write(tmp_path, "tests/test_c.py", "# copy\n" + BLOCK)

    report = composition.build_composition_report(
        tmp_path, excluded_paths=EXCLUDES, min_duplicate_tokens=20
    )

    assert len(report.duplicates) == 1
    block = report.duplicates[0]
    assert [(o.path, o.start_line, o.end_line) for o in block.occurrences] == [
        ("src/a.py", 1, 8),
        ("src/b.py", 3, 10),
        ("tests/test_c.py", 2, 9),
    ]
    assert block.lines == 8
    assert block.tokens == 42
    rows = {row.path: row.counts.duplicated_lines for row in report.files}
    assert rows == {"src/a.py": 8, "src/b.py": 8, "tests/test_c.py": 8}
    assert report.total.counts.duplicated_lines == 24


@pytest.mark.parametrize("lines", [8, 128])
def test_duplicate_continuations_reuse_block_intervals(
    monkeypatch: pytest.MonkeyPatch, lines: int
) -> None:
    source = "".join(f"v{index} = {index}\n" for index in range(lines))
    copy = segments(source, {})
    files = [copy] * 3
    merge = composition_duplication._merge

    def merge_block_only(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
        assert spans == [(1, lines)]
        return merge(spans)

    monkeypatch.setattr(composition_duplication, "_merge", merge_block_only)
    # One block, one occurrence and interval per file, and one membership per later anchor.
    output_budget = 1 + len(files) * (2 + lines - 2)
    monkeypatch.setattr(composition_duplication, "MAX_DUPLICATE_OUTPUT_ITEMS", output_budget)
    result = composition_duplication.find_duplicates(files, min_tokens=6)

    assert result.intervals == {index: [(1, lines)] for index in range(len(files))}
    assert result.blocks == (
        composition_duplication.Block(
            tokens=3 * lines,
            occurrences=tuple(
                composition_duplication.Occurrence(index, 1, lines) for index in range(len(files))
            ),
        ),
    )
    monkeypatch.setattr(composition_duplication, "MAX_DUPLICATE_OUTPUT_ITEMS", output_budget - 1)
    with pytest.raises(composition_duplication.BudgetExceeded, match="duplicate output limit"):
        composition_duplication.find_duplicates(files, min_tokens=6)


def test_formatting_and_comments_do_not_hide_duplicates(tmp_path: Path) -> None:
    write(tmp_path, "src/a.py", BLOCK)
    reformatted = BLOCK.replace(
        'return {"total": total, "count": len(values)}',
        'return {\n        "total": total,  # note\n\n        "count": len(values),\n    }',
    ).replace('"count": len(values),\n', '"count": len(values)\n')
    write(tmp_path, "src/b.py", reformatted)

    report = composition.build_composition_report(
        tmp_path, excluded_paths=EXCLUDES, min_duplicate_tokens=20
    )

    assert len(report.duplicates) == 1
    assert [o.end_line for o in report.duplicates[0].occurrences] == [8, 12]
    rows = {row.path: row.counts.duplicated_lines for row in report.files}
    # The blank and comment lines inside the reformatted copy are not code lines.
    assert rows == {"src/a.py": 8, "src/b.py": 11}


def test_composition_materializes_only_the_top_ranked_duplicate_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = ("src/a.py", "tests/test_b.py", "tools/c.py")
    kinds = ("source", "tests", "other")
    for path, line_count in zip(paths, (2010, 2010, 5), strict=True):
        write(tmp_path, path, "x = 1\n" * line_count)

    block, copy = composition_duplication.Block, composition_duplication.Occurrence
    filler = tuple(block(1, (copy(0, n, n), copy(1, n, n))) for n in range(11, 2011))
    longest = block(10, (copy(0, 6, 10), copy(1, 1, 10)))
    most_copies = block(10, (copy(0, 1, 5), copy(1, 1, 5), copy(2, 1, 5)))
    most_tokens = block(40, (copy(0, 1, 5), copy(1, 1, 5)))
    first_tie = block(30, (copy(0, 1, 5), copy(1, 2, 6)))
    second_tie = block(30, (copy(0, 1, 5), copy(1, 1, 5)))
    later_line = block(30, (copy(0, 2, 6), copy(1, 1, 5)))
    later_path = block(30, (copy(1, 1, 5), copy(2, 1, 5)))
    detection = composition_duplication.DuplicationResult(
        intervals={0: [(1, 2010)], 1: [(1, 2010)], 2: [(1, 5)]},
        blocks=(
            *filler,
            later_path,
            later_line,
            first_tie,
            second_tie,
            most_tokens,
            most_copies,
            longest,
        ),
    )
    monkeypatch.setattr(composition_duplication, "find_duplicates", lambda *a, **kw: detection)

    blocks_created = occurrences_created = 0

    def record_block(*args: Any, **kwargs: Any) -> CompositionDuplicateBlock:
        nonlocal blocks_created
        blocks_created += 1
        return CompositionDuplicateBlock(*args, **kwargs)

    def record_occurrence(*args: Any, **kwargs: Any) -> CompositionDuplicateOccurrence:
        nonlocal occurrences_created
        occurrences_created += 1
        return CompositionDuplicateOccurrence(*args, **kwargs)

    monkeypatch.setattr(composition, "CompositionDuplicateBlock", record_block)
    monkeypatch.setattr(composition, "CompositionDuplicateOccurrence", record_occurrence)
    report = composition.build_composition_report(tmp_path, excluded_paths=EXCLUDES, limit=5)

    assert report.duplicates == tuple(
        CompositionDuplicateBlock(
            item.tokens,
            tuple(
                CompositionDuplicateOccurrence(
                    paths[o.file], o.start_line, o.end_line, kinds[o.file]
                )
                for o in item.occurrences
            ),
        )
        for item in (longest, most_copies, most_tokens, first_tie, second_tie)
    )
    assert [row.counts.duplicated_lines for row in report.files] == [2010, 2010, 5]
    assert report.total.counts.duplicated_lines == 4025
    assert (blocks_created, occurrences_created) == (5, 11)


def test_composition_retains_only_compact_duplicate_line_eligibility(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blank_lines = 16_000
    paths = [f"src/copy_{index}.py" for index in range(4)]
    text = '"""Module\ndocstring."""\n' + BLOCK.replace(
        "    total = 0\n", "    total = 0\n    # note\n" + "\n" * blank_lines
    )
    for path in paths:
        write(tmp_path, path, text)

    analyses: list[weakref.ReferenceType[composition.FileAnalysis]] = []
    analyze_file = composition.analyze_file
    apply_duplication = composition._apply_duplication

    def record_analysis(*args: Any, **kwargs: Any) -> composition.FileAnalysis:
        result = analyze_file(*args, **kwargs)
        analyses.append(weakref.ref(result))
        return result

    def measure_duplication(
        inputs: Sequence[composition._DuplicationInput],
        rows: list[CompositionFileRow],
        min_tokens: int,
        limit: int,
    ) -> list[CompositionDuplicateBlock]:
        assert len(analyses) == len(paths)
        gc.collect()
        assert all(ref() is None for ref in analyses)
        for item, row in zip(inputs, rows, strict=True):
            mask = item.eligible_lines
            assert isinstance(mask, bytes)
            assert len(mask) == row.counts.physical
        return apply_duplication(inputs, rows, min_tokens, limit)

    monkeypatch.setattr(composition, "analyze_file", record_analysis)
    monkeypatch.setattr(composition, "_apply_duplication", measure_duplication)
    report = composition.build_composition_report(
        tmp_path, excluded_paths=EXCLUDES, min_duplicate_tokens=20
    )

    assert not report.failures
    counts = report.total.counts
    assert counts.physical == len(paths) * (blank_lines + 11)
    assert counts.code == counts.duplicated_lines == len(paths) * 8
    assert len(report.duplicates) == 1
    block = report.duplicates[0]
    assert block.tokens == 42
    assert [(o.path, o.start_line, o.end_line) for o in block.occurrences] == [
        (path, 3, blank_lines + 11) for path in paths
    ]


def test_short_or_different_code_is_not_duplicated(tmp_path: Path) -> None:
    write(tmp_path, "src/a.py", BLOCK)
    write(tmp_path, "src/b.py", BLOCK.replace("value * 2", "value * 3"))

    report = composition.build_composition_report(
        tmp_path, excluded_paths=EXCLUDES, min_duplicate_tokens=40
    )

    assert report.duplicates == ()
    assert report.total.counts.duplicated_lines == 0


def test_matches_stop_at_docstrings(tmp_path: Path) -> None:
    head = "a = 1\nb = 2\nc = 3\n\n\ndef g():\n"
    body = "    d = 4\n    e = 5\n    f = 6\n"
    write(tmp_path, "src/a.py", head + '    """Doc."""\n' + body)
    write(tmp_path, "src/b.py", head + body)

    report = composition.build_composition_report(
        tmp_path, excluded_paths=EXCLUDES, min_duplicate_tokens=12
    )

    # Without the docstring break the match would run on through ``f = 6``.
    assert len(report.duplicates) == 1
    block = report.duplicates[0]
    assert block.tokens == 14
    assert [(o.path, o.start_line, o.end_line) for o in block.occurrences] == [
        ("src/a.py", 1, 6),
        ("src/b.py", 1, 6),
    ]


def test_duplicates_within_one_file_and_overlap_limits(tmp_path: Path) -> None:
    write(tmp_path, "src/a.py", BLOCK + "\n" + BLOCK.replace("def build", "def build_again"))

    report = composition.build_composition_report(
        tmp_path, excluded_paths=EXCLUDES, min_duplicate_tokens=20
    )

    assert len(report.duplicates) == 1
    occurrences = report.duplicates[0].occurrences
    assert [(o.start_line, o.end_line) for o in occurrences] == [(2, 8), (11, 17)]


def test_repeated_block_groups_are_not_enumerated_pairwise(tmp_path: Path) -> None:
    for index in range(30):
        write(tmp_path, f"src/m{index:02}.py", BLOCK)

    report = composition.build_composition_report(
        tmp_path, excluded_paths=EXCLUDES, min_duplicate_tokens=20
    )

    assert len(report.duplicates) == 1
    assert len(report.duplicates[0].occurrences) == 30
    assert report.total.counts.duplicated_lines == 30 * 8


def test_find_duplicates_is_deterministic(tmp_path: Path) -> None:
    write(tmp_path, "src/a.py", BLOCK)
    write(tmp_path, "src/b.py", BLOCK)

    first = composition.build_composition_report(
        tmp_path, excluded_paths=EXCLUDES, min_duplicate_tokens=20
    )
    second = composition.build_composition_report(
        tmp_path, excluded_paths=EXCLUDES, min_duplicate_tokens=20
    )

    assert first == second


@pytest.mark.parametrize("threshold", [0, -1, 1.0, True])
def test_find_duplicates_rejects_invalid_threshold_before_reading_files(threshold: Any) -> None:
    with pytest.raises(ValueError, match="^min_tokens must be a positive integer$"):
        composition_duplication.find_duplicates([], min_tokens=threshold)


def test_copies_that_share_more_are_reported_as_their_own_longer_block() -> None:
    interner: dict[str, int] = {}
    shared = "".join(f"v{index} = {index}\n" for index in range(10))
    longer = "".join(f"w{index} = {index}\n" for index in range(10))
    first = segments(shared + longer, interner)
    second = segments(shared + longer, interner)
    third = segments(shared + "other = call()\n", interner)

    result = composition_duplication.find_duplicates([first, second, third], min_tokens=15)

    spans = sorted((block.tokens, len(block.occurrences)) for block in result.blocks)
    assert spans == [(30, 3), (60, 2)]


def test_overlapping_windows_in_one_file_are_not_separate_copies() -> None:
    interner: dict[str, int] = {}
    repeated = segments("x = 1\n" * 12, interner)

    result = composition_duplication.find_duplicates([repeated], min_tokens=9)

    for block in result.blocks:
        ends = [(o.start_line, o.end_line) for o in block.occurrences]
        for (_start, end), (next_start, _end) in zip(ends, ends[1:], strict=False):
            assert next_start > end
    assert result.intervals == {0: [(1, 12)]}


def test_overlap_keeps_short_block_and_extends_compatible_copies() -> None:
    from array import array

    segment = composition_duplication.Segment
    first = segment(array("i", [1, 2, 1, 2, 1, 9]), array("i", [1, 1, 2, 2, 2, 2]))
    longer = segment(array("i", [1, 2, 1, 2, 8]), array("i", [1, 1, 1, 1, 1]))

    other = segment(array("i", [1, 2, 1, 2, 7]), array("i", [1, 1, 1, 1, 1]))

    result = composition_duplication.find_duplicates([[first], [longer], [other]], min_tokens=2)

    occurrence = composition_duplication.Occurrence
    block = composition_duplication.Block
    assert result.blocks == (
        block(
            2, (occurrence(0, 1, 1), occurrence(0, 2, 2), occurrence(1, 1, 1), occurrence(2, 1, 1))
        ),
        block(4, (occurrence(0, 1, 2), occurrence(1, 1, 1), occurrence(2, 1, 1))),
    )
    assert result.intervals == {0: [(1, 2)], 1: [(1, 1)], 2: [(1, 1)]}


def test_subgroups_limited_by_overlap_are_not_reported_again() -> None:
    interner: dict[str, int] = {}
    unit = "a = b + c\n"  # five tokens per line
    # Three adjacent copies in one file, exactly one window apart, and a fourth copy elsewhere
    # that diverges. The first two copies still share their next token, but the overlap limit
    # keeps them at the same length, so they are not reported as a second block.
    first = segments(unit * 3, interner)
    second = segments(unit + "z = 0\n", interner)

    result = composition_duplication.find_duplicates([first, second], min_tokens=5)

    assert [(block.tokens, len(block.occurrences)) for block in result.blocks] == [(5, 4)]


def test_interleaved_subgroups_preserve_copy_order_without_sorting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    interner: dict[str, int] = {}
    first = segments("a = x\na = y\n", interner)
    second = segments("a = y\na = x\n", interner)
    copy_sorts: list[list[int]] = []

    def track_sorts(values: list[Any]) -> list[Any]:
        if values and isinstance(values[0], int):
            copy_sorts.append(values)
        return sorted(values)

    monkeypatch.setattr(composition_duplication, "sorted", track_sorts, raising=False)
    result = composition_duplication.find_duplicates([first, second], min_tokens=2)

    occurrence = composition_duplication.Occurrence
    block = composition_duplication.Block
    assert result.blocks == (
        block(
            2, (occurrence(0, 1, 1), occurrence(0, 2, 2), occurrence(1, 1, 1), occurrence(1, 2, 2))
        ),
        block(3, (occurrence(0, 1, 1), occurrence(1, 2, 2))),
        block(3, (occurrence(0, 2, 2), occurrence(1, 1, 1))),
    )
    assert result.intervals == {0: [(1, 2)], 1: [(1, 2)]}
    assert copy_sorts == []


def test_extension_compares_only_within_segments() -> None:
    from array import array
    from typing import cast

    comparisons = 0

    class SegmentId(int):
        def __eq__(self, other: object) -> bool:
            nonlocal comparisons
            comparisons += 1
            return super().__eq__(other)

        __hash__ = int.__hash__

    count = 4000
    segment_ids = cast("array[int]", [SegmentId(index) for index in range(count)])
    token_segments = [
        (index, composition_duplication.Segment(array("i", [1, 2]), array("i", [1, 2])))
        for index in range(count)
    ]
    result = composition_duplication._extend_blocks(
        list(range(count)), 1, segment_ids, array("i", [0] * count), token_segments
    )

    assert result == [(list(range(count)), 2)]
    assert comparisons < count * 4


def test_staircase_subgroups_preserve_exact_output_order() -> None:
    from array import array

    files = [
        [composition_duplication.Segment(array("i", ids), array("i", range(1, len(ids) + 1)))]
        for ids in ([1, 2, 3, 4], [1, 2, 3, 5], [1, 2, 6], [1, 7])
    ]
    result = composition_duplication.find_duplicates(files, min_tokens=1)
    occurrence = composition_duplication.Occurrence
    block = composition_duplication.Block
    assert result.blocks == (
        block(1, tuple(occurrence(index, 1, 1) for index in range(4))),
        block(2, tuple(occurrence(index, 1, 2) for index in range(3))),
        block(3, tuple(occurrence(index, 1, 3) for index in range(2))),
    )
    assert result.intervals == {0: [(1, 3)], 1: [(1, 3)], 2: [(1, 2)], 3: [(1, 1)]}


def test_extension_reuses_member_tail_per_group(monkeypatch: pytest.MonkeyPatch) -> None:
    from array import array
    from gc import get_referents

    shared_length = 64
    files = [
        [
            composition_duplication.Segment(
                array("i", [*range(shared_length), shared_length + index % 2]),
                array("i", [index + 1] * shared_length + [index + 2]),
            )
        ]
        for index in range(8)
    ]
    compared_tails: list[object] = []

    def count_tail(comparisons: GeneratorType[bool, None, None]) -> bool:
        # Keep each iterator's backing list alive so separate copies have distinct identities.
        frame = comparisons.gi_frame
        assert frame is not None
        # Python 3.15 passes the list itself; earlier versions pass its iterator.
        source = frame.f_locals[".0"]
        (tail,) = [source] if isinstance(source, list) else get_referents(source)
        compared_tails.append(tail)
        return any(comparisons)

    monkeypatch.setattr(composition_duplication, "any", count_tail, raising=False)
    result = composition_duplication.find_duplicates(files, min_tokens=2)
    occurrence = composition_duplication.Occurrence
    block = composition_duplication.Block
    assert result.blocks == (
        block(shared_length, tuple(occurrence(index, index + 1, index + 1) for index in range(8))),
        block(
            shared_length + 1,
            tuple(occurrence(index, index + 1, index + 2) for index in range(0, 8, 2)),
        ),
        block(
            shared_length + 1,
            tuple(occurrence(index, index + 1, index + 2) for index in range(1, 8, 2)),
        ),
    )
    assert result.intervals == {index: [(index + 1, index + 2)] for index in range(8)}
    assert len({id(tail) for tail in compared_tails}) == 3


def test_disjoint_continuation_stops_before_later_memberships() -> None:
    class UnvisitedCover(list[tuple[int, int]]):
        def __iter__(self) -> Iterator[tuple[int, int]]:
            pytest.fail("a disjoint continuation should stop scanning memberships")

    later = UnvisitedCover([(0, 2)])
    members = range(1000)
    covers: dict[int, list[tuple[int, int]]] = dict.fromkeys(members, later)
    covers[0] = [(0, 0)]
    covers[1] = [(1, 0)]
    budget = composition_duplication._DuplicateBudget(output=0, work=5000)

    assert not composition_duplication._continues_block(members, covers, (), budget=budget)
    assert budget.work == 4996


@pytest.mark.parametrize(
    ("second_occurrence", "block_copies", "continues", "remaining_work"),
    [(1, 2, True, 0), (0, 2, False, 0), (1, 3, False, 4)],
)
def test_overlapping_continuation_requires_every_distinct_copy(
    second_occurrence: int, block_copies: int, continues: bool, remaining_work: int
) -> None:
    blocks = [
        composition_duplication.Block(
            10,
            tuple(composition_duplication.Occurrence(file, 1, 2) for file in range(block_copies)),
        )
    ]
    covers = {0: [(0, 0), (1, 0)], 1: [(2, 0), (0, second_occurrence)]}
    budget = composition_duplication._DuplicateBudget(output=0, work=10)

    assert (
        composition_duplication._continues_block([0, 1], covers, blocks, budget=budget) is continues
    )
    assert budget.work == remaining_work


def test_continuation_skips_blocks_with_other_copy_counts_before_scanning() -> None:
    blocks = [
        composition_duplication.Block(
            10, tuple(composition_duplication.Occurrence(file, 1, 2) for file in range(copies))
        )
        for copies in (3, 2)
    ]
    covers = {0: [(0, 0), (1, 0)], 1: [(0, 1), (1, 1)]}
    # Membership scan costs 2 * (1 + 2); only the two-copy block may charge its 4-unit check.
    budget = composition_duplication._DuplicateBudget(output=0, work=10)

    assert composition_duplication._continues_block([0, 1], covers, blocks, budget=budget)
    assert budget.work == 0


def test_staircase_subgroups_do_not_use_python_recursion() -> None:
    import subprocess
    import sys

    child = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from array import array
from slopscope.composition_duplication import Segment, find_duplicates
files = [[Segment(array('i', [1] * size + [size + 2]), array('i', [1] * (size + 1)))]
         for size in range(1, 121)]
sys.setrecursionlimit(80)
result = find_duplicates(files, min_tokens=1)
assert [(b.tokens, len(b.occurrences)) for b in result.blocks] == [
    (size, 121 - size) for size in range(1, 120)]
assert result.intervals == {index: [(1, 1)] for index in range(120)}
""",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert child.returncode == 0, child.stderr


@pytest.mark.parametrize("prefix", ["repeated", "staircase"])
@pytest.mark.parametrize("limit", ["MAX_DUPLICATE_OUTPUT_ITEMS", "MAX_DUPLICATE_WORK"])
def test_duplicate_expansion_has_a_whole_analysis_budget(
    monkeypatch: pytest.MonkeyPatch, limit: str, prefix: str
) -> None:
    from array import array

    files = [
        [
            composition_duplication.Segment(
                array(
                    "i", ([1] * size if prefix == "repeated" else list(range(size))) + [size + 100]
                ),
                array("i", range(1, size + 2)),
            )
        ]
        for size in range(1, 41)
    ]
    expected = composition_duplication.find_duplicates(files, min_tokens=1)
    monkeypatch.setattr(composition_duplication, limit, 100 if prefix == "repeated" else 5000)
    with pytest.raises(composition_duplication.BudgetExceeded, match="duplicate"):
        composition_duplication.find_duplicates(files, min_tokens=1)
    monkeypatch.setattr(composition_duplication, limit, 10_000_000)
    assert composition_duplication.find_duplicates(files, min_tokens=1) == expected


def test_anchor_hashing_is_charged_before_copying(monkeypatch: pytest.MonkeyPatch) -> None:
    from array import array

    segment = composition_duplication.Segment(array("i", range(100)), array("i", range(100)))
    hashed_words = 0

    def counted_hash(value: bytes) -> int:
        nonlocal hashed_words
        hashed_words += len(value) // segment.ids.itemsize
        return hash(value)

    monkeypatch.setattr(composition_duplication, "hash", counted_hash, raising=False)
    monkeypatch.setattr(composition_duplication, "MAX_DUPLICATE_WORK", 100)
    with pytest.raises(composition_duplication.BudgetExceeded, match="duplicate work"):
        composition_duplication.find_duplicates([[segment]], min_tokens=50)
    assert hashed_words == 100
    monkeypatch.setattr(composition_duplication, "MAX_DUPLICATE_WORK", 51 * 50)
    assert composition_duplication.find_duplicates([[segment]], min_tokens=50).blocks == ()


def test_dense_duplicate_windows_reuse_exact_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    from array import array
    from typing import cast

    width = 1024
    equal_copies = 64
    window_copies = 0

    class MeasuredTokens:
        def __init__(self, last: int) -> None:
            self.ids: array[int] = array("i", [*range(width - 1), last])
            self.typecode = self.ids.typecode

        def __len__(self) -> int:
            return len(self.ids)

        def __getitem__(self, index: slice) -> array[int]:
            nonlocal window_copies
            window_copies += 1
            return self.ids[index]

    files = [
        [
            composition_duplication.Segment(
                cast("array[int]", MeasuredTokens(last)), array("i", [1]) * width
            )
        ]
        for last in [width] * equal_copies + [width + 1] * 2 + [width + 2]
    ]

    result = composition_duplication.find_duplicates(files, min_tokens=width)
    occurrence = composition_duplication.Occurrence
    block = composition_duplication.Block
    assert result.blocks == (
        block(width, tuple(occurrence(index, 1, 1) for index in range(equal_copies))),
        block(width, (occurrence(equal_copies, 1, 1), occurrence(equal_copies + 1, 1, 1))),
    )
    # One extra copy for the first key in each populated bucket.
    assert window_copies == len(files) + 2

    with monkeypatch.context() as patch:
        patch.setattr(composition_duplication, "hash", lambda _: 0, raising=False)
        assert composition_duplication.find_duplicates(files, min_tokens=width) == result

    with monkeypatch.context() as patch:
        patch.setattr(composition_duplication, "MAX_DUPLICATE_WORK", 70 * width)
        assert composition_duplication.find_duplicates(files, min_tokens=width) == result

    monkeypatch.setattr(composition_duplication, "_MAX_CACHED_WINDOW_BYTES", 0)
    assert composition_duplication.find_duplicates(files, min_tokens=width) == result
