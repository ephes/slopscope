"""Token-based duplicate code detection for the composition report.

Each file becomes one or more *segments*: runs of code tokens with comments, layout tokens, and
docstrings removed. Docstrings end a segment, so no match spans one. Every token that starts a
physical line is an *anchor*. The ``min_tokens`` tokens from each anchor form a window; windows
are grouped by hash and then verified by exact comparison (a cached byte key for dense buckets,
token by token otherwise). A verified group with at least two windows is a duplicate; windows
that overlap an earlier window of the same group in the same segment are dropped. Groups are
extended to the right while every occurrence still agrees, copies that keep agreeing after others
stop are extended as their own non-overlapping subgroup, and groups that only continue an already
extended block are skipped. Each block is reported with all of its occurrences and no pairwise
scores.
"""

from __future__ import annotations

import tokenize
from array import array
from collections.abc import Sequence
from dataclasses import dataclass, field

DEFAULT_MIN_TOKENS = 50
DUPLICATION_VERSION = 1
MAX_DUPLICATE_OUTPUT_ITEMS = 1_000_000
MAX_DUPLICATE_WORK = 100_000_000
_MAX_CACHED_WINDOW_BYTES = 8 * 1024 * 1024

_SKIPPED_TOKEN_TYPES = frozenset(
    {
        tokenize.COMMENT,
        tokenize.NL,
        tokenize.NEWLINE,
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.ENCODING,
        tokenize.ENDMARKER,
    }
)


@dataclass(frozen=True)
class Segment:
    """Interned token ids, start lines, and ascending line-anchor positions for one run."""

    ids: array[int]
    lines: array[int]
    anchors: array[int] = field(default_factory=lambda: array("i"), repr=False, compare=False)

    def __post_init__(self) -> None:
        # Direct callers supplying just ids and lines also index anchors at construction.
        if self.anchors:
            return
        previous_line = None
        for position, row in enumerate(self.lines):
            if row != previous_line:
                self.anchors.append(position)
                previous_line = row


@dataclass(frozen=True)
class Occurrence:
    """Where one copy of a duplicated block sits."""

    file: int
    start_line: int
    end_line: int


@dataclass(frozen=True)
class Block:
    """A duplicated token sequence and every place it occurs."""

    tokens: int
    occurrences: tuple[Occurrence, ...]


@dataclass(frozen=True)
class DuplicationResult:
    """Duplicated line intervals per file index and the duplicated blocks."""

    intervals: dict[int, list[tuple[int, int]]]
    blocks: tuple[Block, ...]


class BudgetExceeded(RuntimeError):
    """A whole-composition resource allowance was exhausted."""


@dataclass
class TokenBudget:
    """Cumulative code tokens and potential duplicate anchors retained by one report."""

    tokens: int
    anchors: int

    def reserve(self, tokens: int, anchors: int) -> None:
        if tokens > self.tokens:
            raise BudgetExceeded("token limit exceeded")
        if anchors > self.anchors:
            raise BudgetExceeded("anchor limit exceeded")
        self.tokens -= tokens
        self.anchors -= anchors


@dataclass
class _DuplicateBudget:
    """Charge expanded metadata and traversal across every group in one analysis."""

    output: int
    work: int

    def reserve(self, *, output: int = 0, work: int = 0) -> None:
        if output > self.output:
            raise BudgetExceeded("duplicate output limit exceeded")
        if work > self.work:
            raise BudgetExceeded("duplicate work limit exceeded")
        self.output -= output
        self.work -= work


def token_segments(
    tokens: Sequence[tokenize.TokenInfo],
    line_categories: Sequence[str],
    interner: dict[str, int],
    *,
    budget: TokenBudget | None = None,
) -> tuple[Segment, ...]:
    """Split a file's tokens into code segments, interning token strings."""

    if budget is not None:
        # Preflight the complete file before changing the shared interner or retaining arrays.
        count = anchors = 0
        previous_line = None
        for token in tokens:
            if token.type in _SKIPPED_TOKEN_TYPES:
                continue
            row = token.start[0]
            if row <= len(line_categories) and line_categories[row - 1] == "docstring":
                previous_line = None
                continue
            count += 1
            if row != previous_line:
                anchors += 1
            previous_line = row
        budget.reserve(count, anchors)

    segments: list[Segment] = []
    ids: array[int] = array("i")
    lines: array[int] = array("i")
    positions: array[int] = array("i")
    previous_line = None
    for token in tokens:
        if token.type in _SKIPPED_TOKEN_TYPES:
            continue
        row = token.start[0]
        if row <= len(line_categories) and line_categories[row - 1] == "docstring":
            if ids:
                segments.append(Segment(ids=ids, lines=lines, anchors=positions))
                ids, lines, positions = array("i"), array("i"), array("i")
                previous_line = None
            continue
        token_id = interner.get(token.string)
        if token_id is None:
            token_id = len(interner)
            interner[token.string] = token_id
        if row != previous_line:
            positions.append(len(ids))
            previous_line = row
        ids.append(token_id)
        lines.append(row)
    if ids:
        segments.append(Segment(ids=ids, lines=lines, anchors=positions))
    return tuple(segments)


def find_duplicates(
    files: Sequence[Sequence[Segment]],
    *,
    min_tokens: int = DEFAULT_MIN_TOKENS,
) -> DuplicationResult:
    """Find duplicates within and across files using a positive integer window size."""

    if not isinstance(min_tokens, int) or isinstance(min_tokens, bool) or min_tokens < 1:
        raise ValueError("min_tokens must be a positive integer")

    budget = _DuplicateBudget(MAX_DUPLICATE_OUTPUT_ITEMS, MAX_DUPLICATE_WORK)
    segments: list[tuple[int, Segment]] = [
        (file_index, segment)
        for file_index, file_segments in enumerate(files)
        for segment in file_segments
    ]

    anchor_segment, anchor_position, groups = _verified_groups(segments, min_tokens, budget)

    intervals: dict[int, list[tuple[int, int]]] = {}
    # Anchor -> every (block index, occurrence index) whose copy contains the anchor's window.
    covered_by: dict[int, list[tuple[int, int]]] = {}
    blocks: list[Block] = []
    for group in groups:
        budget.reserve(work=len(group))
        members = _without_overlaps(group, anchor_segment, anchor_position, min_tokens)
        if len(members) < 2 or _continues_block(members, covered_by, blocks, budget=budget):
            continue

        # The first extended block always spans every member window, so its copies supply the
        # line coverage of the verified group.
        for block_members, length in _extend_blocks(
            members, min_tokens, anchor_segment, anchor_position, segments, budget=budget
        ):
            block_index = len(blocks)
            occurrences: list[Occurrence] = []
            for occurrence_index, anchor in enumerate(block_members):
                budget.reserve(output=1)  # The interval, in addition to the reserved occurrence.
                file_index, segment = segments[anchor_segment[anchor]]
                position = anchor_position[anchor]
                end = position + length
                start_line, end_line = segment.lines[position], segment.lines[end - 1]
                occurrences.append(Occurrence(file_index, start_line, end_line))
                intervals.setdefault(file_index, []).append((start_line, end_line))
                # Record later anchors of this segment whose windows lie inside this copy.
                next_anchor = anchor + 1
                while (
                    next_anchor < len(anchor_position)
                    and anchor_segment[next_anchor] == anchor_segment[anchor]
                    and anchor_position[next_anchor] + min_tokens <= end
                ):
                    budget.reserve(output=1, work=1)
                    covered_by.setdefault(next_anchor, []).append((block_index, occurrence_index))
                    next_anchor += 1
            blocks.append(Block(tokens=length, occurrences=tuple(occurrences)))

    return DuplicationResult(
        intervals={file_index: _merge(spans) for file_index, spans in intervals.items()},
        blocks=tuple(blocks),
    )


def _verified_groups(
    segments: Sequence[tuple[int, Segment]], min_tokens: int, budget: _DuplicateBudget
) -> tuple[array[int], array[int], list[list[int]]]:
    """Index the windows at line anchors and group them by exact token sequence."""

    # Anchors: (segment index, token position) for every line start with a full window.
    anchor_segment: array[int] = array("i")
    anchor_position: array[int] = array("i")
    first_by_hash: dict[int, int] = {}
    buckets: dict[int, list[int]] = {}
    exact_keys: dict[int, tuple[str, bytes]] = {}
    cache_bytes_left = _MAX_CACHED_WINDOW_BYTES

    def window(anchor: int) -> array[int]:
        position = anchor_position[anchor]
        return segments[anchor_segment[anchor]][1].ids[position : position + min_tokens]

    for segment_index, (_file_index, segment) in enumerate(segments):
        ids = segment.ids
        last_start = len(ids) - min_tokens
        for position in segment.anchors:
            if position > last_start:
                break
            # Admit the window copy, byte conversion, hash, and one exact-key check together.
            budget.reserve(work=min_tokens)
            anchor = len(anchor_position)
            anchor_segment.append(segment_index)
            anchor_position.append(position)
            exact = ids[position : position + min_tokens].tobytes()
            key = hash(exact)
            first = first_by_hash.setdefault(key, anchor)
            if first == anchor:
                continue
            bucket = buckets.setdefault(key, [first])
            bucket.append(anchor)
            if len(bucket) == 2 and len(exact) <= cache_bytes_left:
                first_ids = segments[anchor_segment[first]][1].ids
                if first_ids.typecode == ids.typecode:
                    budget.reserve(work=min_tokens)
                    exact_keys[key] = (ids.typecode, window(first).tobytes())
                    cache_bytes_left -= len(exact)
            cached = exact_keys.get(key)
            if cached is not None and cached != (ids.typecode, exact):
                # Defer mixed representations and hash collisions to token-by-token verification.
                cache_bytes_left += len(cached[1])
                del exact_keys[key]

    # Buckets and their verified groups retain ascending anchor order: segment, then position.
    groups: list[list[int]] = []
    for key, bucket in buckets.items():
        if key in exact_keys:
            groups.append(bucket)
            continue
        verified: list[tuple[array[int], list[int]]] = []
        for anchor in bucket:
            budget.reserve(work=min_tokens)
            tokens = window(anchor)
            for reference, members in verified:
                budget.reserve(work=min_tokens)
                if reference == tokens:
                    members.append(anchor)
                    break
            else:
                verified.append((tokens, [anchor]))
        groups.extend(members for _reference, members in verified if len(members) > 1)
    groups.sort(key=lambda members: members[0])
    return anchor_segment, anchor_position, groups


def _without_overlaps(
    group: Sequence[int],
    anchor_segment: array[int],
    anchor_position: array[int],
    min_tokens: int,
) -> list[int]:
    """Drop overlaps in a group ordered by segment and position."""

    kept: list[int] = []
    previous_segment = -1
    previous_end = 0
    for anchor in group:
        segment = anchor_segment[anchor]
        position = anchor_position[anchor]
        if segment == previous_segment and position < previous_end:
            continue
        previous_segment = segment
        previous_end = position + min_tokens
        kept.append(anchor)
    return kept


def _continues_block(
    members: Sequence[int],
    covered_by: dict[int, list[tuple[int, int]]],
    blocks: Sequence[Block],
    *,
    budget: _DuplicateBudget,
) -> bool:
    """Return whether one found block has every member inside a different one of its copies."""

    shared_blocks: set[int] | None = None
    coverage_work = 0
    for anchor in members:
        budget.reserve(work=1)
        cover = covered_by.get(anchor, ())
        budget.reserve(work=len(cover))
        coverage_work += len(cover)
        if shared_blocks is None:
            shared_blocks = {block for block, _occurrence in cover}
        else:
            shared_blocks = {block for block, _occurrence in cover if block in shared_blocks}
        if not shared_blocks:
            return False

    for block in shared_blocks or ():
        if len(blocks[block].occurrences) != len(members):
            continue
        budget.reserve(work=coverage_work)
        occurrences = {
            occurrence
            for anchor in members
            for covered, occurrence in covered_by[anchor]
            if covered == block
        }
        if len(occurrences) == len(members):
            return True
    return False


def _extend_blocks(
    members: Sequence[int],
    length: int,
    anchor_segment: array[int],
    anchor_position: array[int],
    segments: Sequence[tuple[int, Segment]],
    *,
    subgroup: bool = False,
    budget: _DuplicateBudget | None = None,
) -> list[tuple[Sequence[int], int]]:
    """Extend a verified group while every copy agrees, then keep extending subgroups.

    When copies stop agreeing, the copies that still share their next token form subgroups, so
    two copies that share more than a third one are also reported as their own, longer block.
    Members and their subgroups stay ordered by segment and position, so only adjacent
    copies in the same segment can limit extension.
    """

    if budget is None:
        budget = _DuplicateBudget(MAX_DUPLICATE_OUTPUT_ITEMS, MAX_DUPLICATE_WORK)
    blocks: list[tuple[Sequence[int], int]] = []
    pending = [(members, length, subgroup)]
    while pending:
        members, length, subgroup = pending.pop()
        budget.reserve(work=len(members))
        start_length = length
        starts = [
            (
                segments[anchor_segment[anchor]][1].ids,
                anchor_position[anchor],
                anchor_segment[anchor],
            )
            for anchor in members
        ]
        reference_ids, reference_position, previous_segment = starts[0]
        limit = len(reference_ids) - reference_position
        previous_position = reference_position
        other_starts = starts[1:]
        for ids, position, segment in other_starts:
            limit = min(limit, len(ids) - position)
            if segment == previous_segment:
                limit = min(limit, position - previous_position)
            previous_segment = segment
            previous_position = position
        while length < limit:
            budget.reserve(work=len(starts))
            token = reference_ids[reference_position + length]
            if any(ids[position + length] != token for ids, position, _segment in other_starts):
                break
            length += 1

        # A subgroup is only its own block when it is longer than the block it split from.
        if not subgroup or length > start_length:
            budget.reserve(output=1 + len(members))  # Block and occurrence memberships.
            blocks.append((members, length))
        next_tokens: dict[int, list[int]] = {}
        for anchor, (ids, position, _segment) in zip(members, starts, strict=True):
            if position + length < len(ids):
                next_tokens.setdefault(ids[position + length], []).append(anchor)
        # Reverse insertion order so the stack preserves the recursive depth-first order.
        for agreeing in reversed(next_tokens.values()):
            if len(agreeing) < 2:
                continue
            if length == limit:
                # A shared next token can still leave adjacent copies too close to extend.
                budget.reserve(work=len(agreeing))
                agreeing = _without_overlaps(agreeing, anchor_segment, anchor_position, length + 1)
            if 2 <= len(agreeing) < len(members):
                budget.reserve(work=len(agreeing))
                pending.append((agreeing, length, True))
    return blocks


def _merge(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Merge overlapping or touching line intervals."""

    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged
