# Composition Report

The default report answers "how many lines". The composition report answers "lines of what": it puts every physical
line of every discovered Python file into exactly one structural category, reports statement counts that do not depend
on formatting, adds overlapping semantic tags, places test-file lines, finds duplicated code, lists the largest modules,
classes, and functions, compares with earlier snapshots, and can add monthly churn from Git history.

```bash
slopscope --composition
slopscope --composition path/to/repository
slopscope --composition --format plain
slopscope --composition --format json > composition.json
slopscope --composition --limit 25
slopscope --composition --project all
slopscope --composition --config path/to/pyproject.toml
slopscope --composition --snapshot composition.json
slopscope --composition --baseline composition.json
slopscope --composition --churn
```

The mode is opt-in, Python-only, and uses only the standard library `ast` and `tokenize` modules. It does not change
the default report, profiles, or any existing JSON shape. `count-lines-of-code --composition` behaves the same.

## Options

- `--composition` selects the composition report.
- `--limit N` sets the number of rows in the largest modules, classes, functions, and duplicate block lists. The
  default is 10.
- `--snapshot PATH` also writes the JSON report to `PATH`, whatever `--format` is.
- `--baseline PATH` compares the report with an earlier snapshot. See [Snapshots And Baselines](#snapshots-and-baselines).
- `--churn` adds monthly churn from Git history. See [Monthly Churn](#monthly-churn).
- `--record-history DIR` saves a compact measurement for a single repository.
- `--history DIR` reads saved measurements. In this mode `--limit N` selects the most recent N captures.
- `[tool.slopscope.composition]` sets defaults. See [Configuration](#configuration).
- `PATH`, `--config PATH`, `--project NAME` (repeatable, or `all`), `--format rich|plain|json`, and `--no-color` work
  as they do for the default report.
- `--engine`, `--profile`, `--total-only`, and `--top` cannot be combined with `--composition`; the command fails with
  a usage error and exit code 2 instead of silently ignoring them.

## Configuration

The report works without configuration. `[tool.slopscope.composition]` in `pyproject.toml` (or the `--config` file)
adjusts it:

```toml
[tool.slopscope.composition]
limit = 20
min_duplicate_tokens = 80
max_source_bytes = 16777216
max_source_tokens = 250000
max_total_source_bytes = 134217728
max_total_tokens = 8000000
max_total_anchors = 2000000
qt_modules = ["app.ui.qt"]
logging_patterns = ["audit_log"]
compat_markers = ["legacy", "fallback", "compat", "deprecated"]
churn_branch = "main"
churn_months = 24
```

| Field | Effect | Default |
|---|---|---|
| `limit` | Rows in the largest-item and duplicate lists. `--limit` overrides it. | 10 |
| `min_duplicate_tokens` | Minimum tokens in a duplicated block. | 50 |
| `max_source_bytes` | Positive per-source byte ceiling, also used by size-limits, checked before decoding or parsing. | 16777216 (16 MiB) |
| `max_source_tokens` | Positive per-source ceiling on all results yielded by Python's tokenizer in composition mode. | 250000 |
| `max_total_source_bytes` | Positive cumulative raw-byte ceiling for all sources read in one composition or size-limits report, charged before decoding (including failed files). | 134217728 (128 MiB) |
| `max_total_tokens` | Positive cumulative retained code-token ceiling; also bounds the number of shared interned strings. | 8000000 |
| `max_total_anchors` | Positive cumulative potential duplicate-anchor ceiling: code line starts in token segments, including short segments without a full duplicate window. | 2000000 |
| `qt_modules` | Extra modules treated as Qt, added to `PySide2`, `PySide6`, `PyQt5`, `PyQt6`, and `qtpy`. Dotted names match the module and everything inside it, so a project's own Qt wrapper package can count. | none |
| `logging_patterns` | Opt-in substrings: a call whose dotted function name contains one of them, such as `audit_log.write()` for `audit_log`, gets the `logging` tag. | none |
| `compat_markers` | Words for the `compat` marker, replacing the defaults. An empty list turns the marker off. | `legacy`, `fallback`, `compat` |
| `churn_branch` | Branch or ref whose first-parent history `--churn` reads. | `HEAD` |
| `churn_months` | Number of months, including the current one, that `--churn` covers, at most 1200. | 12 |

Unknown fields and invalid values fail with a `slopscope:` error and exit code 2. The detector settings and
`min_duplicate_tokens` appear under `settings` in JSON output. `0.1.0a1` does not know this section and rejects it as
an unknown field; use `0.2.0a1` or later.

## Discovered Files

Git file discovery captures at most 16 MiB of combined stdout/stderr in 64 KiB reads and has a
30-second execution timeout plus bounded cleanup (up to 6 extra seconds on POSIX,
11 on Windows). Discovery overflow or timeout returns exit code 2 with the root path and no report, snapshot, or allowlist
write; partial output is discarded without filesystem fallback. Missing/nonzero Git retains filesystem fallback.
A successful nonempty Git listing without a final NUL also fails with exit code 2 and preserves outputs.
The separate limit of 100,000 distinct tracked paths applies before filtering and has the same failure behavior.
Windows process-tree termination is best-effort and untested. Filesystem traversal errors also return exit code 2 with a bounded path diagnostic,
preserving snapshots and allowlists. Deliberately excluded directories stay pruned.
See [README](../README.md) for discovery details.


The composition report uses the same discovery as the Python engine: `git ls-files` inside a Git repository, a
filesystem walk otherwise, the default excludes for caches, virtual environments, dependency and build directories,
plus configured `exclude_dirs` and `include_globs`. Of the discovered files, those that map to `Python` (`.py` and
`.pyi`) are analyzed, each exactly once, in sorted path order.

- Untracked files are not analyzed inside a Git repository, as in the default report.
- Tracked paths that are missing from the working tree, or that are not regular files, are skipped, as in the default
  report. Default Python reports and physical-line profiles additionally fail when an existing regular file cannot
  be read at counting time; composition reports unreadable files through its own parse failures.
- Source symlink files, including links to contained files, and paths through symlink directories below the
  selected root are skipped. Stat errors other than missing files (including a regular file in place of a parent directory)
  and looping symlinks, including permission and I/O
  failures, return an incomplete-analysis diagnostic and exit code 2, preserving snapshots and allowlists.
- `include_languages` and `exclude_languages` do not apply: the report is Python-only by definition.
- Files are classified as `source`, `tests`, or `other` and into areas with the same `source_dirs`, `test_dirs`, and
  `areas` rules as the default report.

Discovery records each selected source's root, parent-directory, and regular-file identities. Reads
require one recorded identity for the root and one for each relative path component before opening
any descriptor. A length mismatch is reported as a source change. Reads then open components
relative to checked directory descriptors without following links below the selected
root (the root itself may be a symlink). Files changed since admission, including regular-file
replacements, are refused. After reading, the same directory walk rechecks the named root,
directories, and leaf, and the opened file's metadata is checked again. A detached source is
reported as an analysis failure. Changes to unrelated directory entries are allowed. Each walk
holds at most two directory descriptors at a time, regardless of path depth, and releases them
before reading or returning the bytes. A descriptor close failure is reported as
a source I/O error when it is the first failure. If admission already failed, its diagnostic is
preserved while cleanup attempts to close the remaining descriptors. Leaf opens are nonblocking and descriptors
must be regular files before any bytes are read, so a substituted FIFO cannot wait for a writer. Platforms without
descriptor-relative opening, `O_NOFOLLOW`, `O_DIRECTORY`, or `O_NONBLOCK` refuse source analysis; Windows lacks them, so composition
analysis is unsupported there.

The opened file must fit `max_source_bytes` (16 MiB by default); the byte read is also bounded to
the ceiling plus one byte to detect growth. These checks precede decoding, parsing, and tokenization.
Encoding detection uses `tokenize.detect_encoding()` to honor PEP 263 declarations and a UTF-8 BOM;
`\r\n` and `\r` line endings are normalized to `\n`.

Whole-report budgets apply per repository/project, across every selected Python source. Reads use
at most 64 KiB chunks and one overflow-probe byte. Each file's code-token and potential-anchor
counts are checked before mutating the shared interner or retaining its token/line arrays; the
actual duplicate index has no more anchors than this admitted upper bound. Composition also applies
`max_source_tokens` separately to each file. Every tokenizer result counts, including comments,
layout, docstrings, and the end marker. The first excess result stops analysis before it is
retained. AST parsing still runs under the source-byte ceilings. Exact ceilings are accepted.
Complete reports retain the same counts and duplicate detection. Of the aggregate budgets, only
`max_total_source_bytes` also applies to size-limits measurement, alongside its per-source
ceiling; size-limits builds no token segments. Exhaustion preserves allowlists and returns exit
code 2 without a partial report.

## Failures

Filesystem discovery-limit or whole-composition budget exhaustion stops immediately with an
incomplete-analysis diagnostic and exit code 2. No partial report or snapshot is published; an
existing snapshot remains unchanged, including a multi-project snapshot if any project fails.
This differs from the per-file failures below.

A file that changed after discovery, exceeds the source byte ceiling, cannot be safely read (I/O error),
decoded (bad bytes or an unknown encoding declaration), tokenized, or parsed (syntax error) is
reported as a failure. Failures:

- are printed to stderr as `slopscope: could not analyze PATH: ERROR`, so stdout stays valid JSON;
- are listed in the report (a `Failures` section in plain and Rich output, `failures` in JSON);
- are excluded from all counts, while every other file is still analyzed;
- make the command exit with code 1 after the report is written.

`ast` accepts only syntax that the running interpreter supports. The report records the Python version it used, so a
file that uses newer syntax than that interpreter fails with a syntax error rather than being dropped.

## Line Categories

Every physical line gets exactly one of these categories, so the categories of a file add up to its physical line
count, and report totals add up to the sum over files.

| Category | Lines |
|---|---|
| `blank` | Whitespace-only lines outside string literals. |
| `comment` | Lines whose only token is a comment. A code line with an inline comment stays code. |
| `docstring` | The first statement of a module, class, or function body when it is a plain string literal, over all of its lines. |
| `import` | `import` and `from ... import` statements. |
| `definition` | `def`, `async def`, and `class` header lines: decorators, multi-line signatures, bases, and type parameters. |
| `assertion` | `assert` statements. |
| `error_handling` | `raise` statements and `except`/`except*` header lines. |
| `literal_data` | Assignment, annotated assignment, augmented assignment, `return`, and expression statements whose value is a dict, list, tuple, set, `str`, or `bytes` literal spanning at least 2 physical lines. |
| `other_code` | Every other line: other statements, compound statement headers, and clause lines. |

`blank`, `comment`, and `docstring` are non-code lines. `code` is the physical line count minus those three.

### Counting Rules

- Blank and comment-only lines are assigned first, including those inside brackets of a multi-line statement.
- Statements are then visited from the outside in and in source order. A line keeps the first category it gets, so a
  line shared by several statements or clauses belongs to the leftmost one: `def f(): return 1` is a `definition`
  line, `import os; x = 1` is an `import` line, and `except ValueError: pass` is an `error_handling` line.
- All lines of a statement belong to it, including closing brackets and backslash continuation lines.
- Lines inside a multi-line string that is not a docstring belong to the statement containing the string, even when
  they are empty or start with `#`.
- A docstring must be a plain string (`bytes` and f-strings are never docstrings). A string statement anywhere else is
  a normal expression statement: `literal_data` when it spans at least 2 lines, `other_code` otherwise.
- A literal's element contents are not inspected: a multi-line list of calls is still `literal_data`. A multi-line call
  that has a literal argument is not.
- Handler bodies keep their own structural category: an `import` inside `except ImportError:` is an `import` line.
- Clause lines take the category of their compound statement, which is `other_code`: `try:`, `else:`, `finally:`,
  `elif ...:`, `case ...:`, and the header of `if`, `for`, `while`, `with`, `match`, including async variants. The
  exception is `except`/`except*` headers, which are `error_handling`.
- An empty file has no lines. A file without a final newline still counts its last line.

## Statements And Continuation Lines

- `statements` is the number of `ast.stmt` nodes. It measures size independently of formatting. Docstrings are
  expression statements and count. `elif` counts as a nested `if` statement because that is how `ast` represents it.
  `except` handlers and `case` clauses are not statements.
- `continuation_lines` counts code lines on which no statement, decorator, or clause (`except`, `else`, `finally`,
  `case`) begins. This measures formatter layout, such as one argument per line, but it also counts the inner lines of
  multi-line literals, multi-line strings that are not docstrings, and closing brackets. Read it as "code lines that
  are not the first line of something", not as pure formatter inflation.
- `code_per_statement` is code lines divided by statements.

## Semantic Tags

Tags are a second, separate dimension. A tag marks code lines (lines that are not blank, comment, or docstring lines)
with what the code is about. Unlike categories, tags overlap: a line can carry several tags or none, tag counts do not
add up to anything, and tags never change a line's category.

Qt/data-shape detector version 3 and logging detector version 4 resolve names through lexically scoped imports.
Parameters, assignment/deletion, conflicting imports, and declared `global`/`nonlocal` names
invalidate a binding throughout that scope, regardless of statement order. Annotation-only
name declarations preserve module/class runtime bindings, including imported names and logger
aliases; in functions they declare locals. Annotations with values are ordinary assignments.
Child imports never leak into a parent or sibling; class-local imports do not bind method bodies.
Binding inventory and expression resolution are separate passes. Each definition header and its
nested default expressions are resolved once in the owning lexical environment, keeping resolver
expression visits linear in nested-default syntax size. Shallow method field collection does not
resolve expressions again; the full method visit owns them.
Function defaults, decorators, and nongeneric class bases use the enclosing scope. Only direct signature parameters bind
function arguments; child signatures in defaults do not shadow the function body.
Writes in definition defaults, decorators, and class bases invalidate enclosing bindings.
Lambda-body assignment expressions shadow throughout the lambda without escaping to its parent;
nested body bindings remain separate. Lambdas and comprehensions keep their own bindings.
Only a comprehension's first iterable uses the enclosing environment: all iteration targets
are lexical locals in every later iterable, filter, and result expression, and never leak out.
Inside a class body, lambda bodies and those later comprehension parts skip the class
namespace, so class-local imports do not bind them.
On Python 3.12+, explicit type parameters shadow imported aliases in function/class bodies,
function annotations, generic class bases/keywords, type-alias values, and parameter bounds
(and defaults on Python 3.13+). Function defaults and all decorators retain the enclosing
bindings. Annotation scopes can use enclosing class imports; method bodies cannot. These rules
follow [Python's annotation scopes](https://docs.python.org/3/reference/executionmodel.html#annotation-scopes)
and are feature-detected to retain Python 3.11 support.
Relative imports never match a third-party or standard library module. Star imports
tag their own line but conservatively invalidate import resolution within their scope.
Conflicting imports include the common Qt-binding fallback (`try: from PySide6.QtWidgets import
QWidget` / `except ImportError: from PyQt5.QtWidgets import QWidget`): only the two import lines
are tagged, while uses such as `class W(QWidget)` or `QWidget()` are no longer counted as Qt
classes. This is a known count drop of version 2.

A logger alias must have one unambiguous assignment from a resolved `logging.getLogger()` call.
Instance logger fields may be shared between direct undecorated methods of the same class using
each method's first positional receiver, including positional-only parameters. Receiver spellings
may differ (`this.log` and `self.log` refer to the same field); other classes do not inherit that
evidence. Rebinding the receiver or conflicting writes to the normalized field invalidate shared
evidence. Writes or deletion at any ancestor attribute also invalidate a nested logger path,
both within a scope and across direct methods. Receiver rebinding includes assignment, deletion,
imports, nested `def`/`class` names, `except ... as` and `match` captures, and declared
`global`/`nonlocal` names; unchanged sibling fields remain eligible.
Arbitrary aliases of the instance are not inferred. This is static analysis: call side
effects, inheritance, decorated methods, and runtime mutation across scopes are not inferred.
Logging version 4 corrects ancestor-path invalidation; baselines with older detector versions are marked non-comparable. The compatibility wording
marker retains its existing rules.

A tag applies to the lines of a *unit*: a simple statement, or the header of a compound statement (decorators and
signature of a `def`, bases of a `class`, the condition of an `if` or `while`, the target and iterable of a `for`, the
items of a `with`, the subject of a `match`, the pattern and guard of a `case`, the type of an `except`). A tag on a
header never spreads to the block below it.

| Tag | Code lines |
|---|---|
| `qt` | Units that use a name bound by an import from `PySide2`, `PySide6`, `PyQt5`, `PyQt6`, `qtpy`, or a configured `qt_modules` entry, including those imports. Without such an import no line is tagged: CamelCase method names, or `.connect()` and `.emit()` calls, are never enough on their own. Calls on objects whose type is only known at runtime, such as `self.setText(...)`, are not tagged. |
| `logging` | Units that import from `logging`, call anything resolved into the `logging` module (such as `logging.info(...)` or `logging.getLogger(...)`), or call a logger method (`debug`, `info`, `warning`, `warn`, `error`, `exception`, `critical`, `fatal`, `log`) on a name or attribute chain unambiguously assigned from `logging.getLogger()` in its lexical scope or its own class. Names such as `logger` or `log_metric` that are not tied to `logging` are never tagged, unless configured `logging_patterns` match them. |
| `data_shape` | Field declarations (annotated and plain assignments directly in the class body) of classes decorated with `dataclasses.dataclass` or an `attr`/`attrs` class decorator, or deriving from `enum.Enum`, `IntEnum`, `StrEnum`, `Flag`, `IntFlag`, `typing` or `typing_extensions` `NamedTuple` or `TypedDict`, or `pydantic.BaseModel`. Only direct bases count; subclasses of a local data-shape class are not detected. |

### Markers

Markers are text-level counts, reported next to tags but kept apart from constructs and categories.

- `compat` counts code lines that contain an identifier with `legacy`, `fallback`, or `compat` in it (case-insensitive,
  so `compatibility` and `use_fallback` match), or with a configured `compat_markers` word instead. Comments, docstrings, and string contents do not count. This is a
  wording heuristic: it finds code that names itself as compatibility code, and also unrelated identifiers that happen
  to use these words.

## Constructs

Per file and aggregated:

- `classes` and `functions`: every `class` and `def`/`async def`, including nested ones and methods.
- `data_shape_classes`: classes that the `data_shape` tag recognizes.
- `qt_classes`: classes with a direct base resolved into a Qt module.
- `tests`: test functions and methods found by test placement, in test files only.

## Test Placement

For files classified as tests, every code line is placed in exactly one bucket, so the buckets add up to the test
files' code lines. Other files are not placed and report zero for every bucket.

Test-placement detector version 4 resolves fixture decorators and imported test bases in their
lexical scope, using the same conservative rebinding rules as semantic tags. Child imports do
not leak, and class-local imports can supply method decorators. Rebinding, deletion, conflicting
imports, and star imports invalidate fixture/base names throughout their scope. Local unittest
inheritance requires a unique class name with no other binding or mutation in module scope;
assignment aliases and decorated local base classes are not inferred. Older placement detector
versions are marked non-comparable when loading a baseline.

| Placement | Code lines |
|---|---|
| `test` | Test functions and test methods (see below), including decorators and nested helpers inside them. |
| `fixture` | Top-level functions, and direct methods of any top-level class, decorated with `pytest.fixture` or `pytest_asyncio.fixture`, called or bare, resolved through imports. A fixture named `test_*` is still a fixture. |
| `setup` | pytest xunit-style `setup_module`, `teardown_module`, `setup_function`, `teardown_function` at module level and `setup_method`, `teardown_method`, `setup_class`, `teardown_class`, `setup`, `teardown` in pytest test classes; unittest `setUp`, `tearDown`, `setUpClass`, `tearDownClass`, `asyncSetUp`, `asyncTearDown` in unittest classes; `setUpModule` and `tearDownModule`. |
| `module_level` | Code outside top-level functions and classes: imports, constants, `pytestmark`, and top-level control flow. |
| `helper_or_unknown` | Everything else: other top-level functions and classes, class headers, class-level attributes, and non-test methods. |

Test functions and methods are recognized conservatively:

- A top-level function is a test when its name is `test` or starts with `test_`. pytest itself also collects names such
  as `testing_helper`; they are placed in `helper_or_unknown` instead.
- A class is a pytest test class when its name starts with `Test`, it defines no `__init__` method, and it has no
  explicit opt-out. The detector recognizes a direct class-body assignment of the literal `False` to `__test__`
  (including an annotated assignment) when there is no other class-scope binding or deletion of that name.
  Conditional assignments, computed values, and inherited opt-outs are outside this static rule. A disabled class's
  fixture methods retain fixture placement, and its other lines are helpers. In an eligible class, methods named
  `test` or `test_*` are tests.
- A class is a unittest test class when a direct base resolves to `unittest.TestCase`,
  `unittest.IsolatedAsyncioTestCase`, or one of Django's test case classes, or is a unittest test class defined earlier
  in the same file. Its methods starting with `test` are tests, as unittest's loader collects them.
- Only top-level classes and their direct methods are placed; nested classes belong to their enclosing bucket.

## Duplication

Duplicate detection works on tokens, so layout, comments, and blank lines do not hide or create duplicates:

1. Each file becomes a stream of code tokens. Comments, newlines, indentation tokens, and docstrings are removed, and
   every docstring ends the stream, so a match never spans a docstring. Tokens are compared exactly: renamed variables
   or changed literals are different code.
2. Token segmentation records the first retained token at each change of start line as an anchor. Duplicate
   search visits these positions and admits only anchors with enough tokens left in their segment for the
   configured window (50 tokens by default). Windows are grouped by hash and verified by exact comparison,
   so a hash collision never reports a false duplicate.
3. A verified group with two or more windows is a duplicated block. Within one file, a window that overlaps an earlier
   window of the same group is dropped, so copies never overlap. The block is extended to the right while every copy
   still agrees, without letting copies in the same file run into each other. Where copies stop agreeing, the copies
   that still share their next token continue as their own, longer block: when two copies share 100 tokens and a
   third shares only the first 50, both the three-copy block and the longer two-copy block are reported. If
   nearby copies limit the extension, the subgroup keeps the earliest compatible copies in scan order for
   the next token, and the shorter block keeps all of its copies. A group that only continues an already extended block, with each member inside a different copy of that block, is not reported
   again.
4. Every copy counts, and no pairwise scores are computed, so a block repeated in many files is one block with many
   copies rather than a quadratic number of pairs.

`duplicated_lines` counts code lines covered by any copy of any duplicated window or block, merging overlapping
intervals so each line counts once. Blank, comment, and docstring lines inside a copy are not counted. The first copy
counts too: when two files share a block, both files report its lines.

After building each file's report rows, the scan keeps its token segments and one byte per
physical line for duplicate counting. The byte records whether the line contributes to
`duplicated_lines`.

Largest duplicate blocks are ranked by the physical lines spanned by their longest copy, then by number of copies and
tokens (all descending), then by the first copy's path and start line (ascending). The report builds location rows only
for blocks selected by `--limit`. Duplicated line counts still include coverage from every detected match.
Human-readable output lists up to five locations per block.

Direct callers of `slopscope.composition_duplication.find_duplicates` can set `min_tokens` as low as 1.
Zero, negative values, booleans, and other non-integer inputs raise `ValueError` before anchor indexing.

### Duplicate expansion limits

In addition to token and anchor admission, each project has fixed duplicate-analysis budgets:
1,000,000 cumulative metadata entries for blocks, occurrence memberships, line intervals, and
anchor coverage memberships, plus 100,000,000 work units. Each token word in an anchor
window is charged before copying, byte conversion, hashing, and comparison with a cached exact key.
Buckets with at least two anchors can retain one exact key each, up to 8 MiB of key bytes across the
analysis. Matching anchors reuse the bytes already produced for hashing. A bucket that has a collision,
uses mixed token representations, or cannot cache a key is verified token by token under the same work
allowance. Subgroup extension and coverage scans also share that allowance.

Continuation checks intersect one anchor's coverage at a time, retaining only common block
IDs and stopping when none remain. A shared block suppresses the continuation only when
the group covers all of that block's distinct copies. Suppressed continuations reuse the
existing block's line coverage. Otherwise the first extended block spans every verified
window of the group, so block copies supply all line intervals.

Each attempt to extend a match by one token charges the full group size. The list of copies
compared against the reference is built once per group. Verified groups and their subgroups
retain scan order, so overlap checks use consecutive copies within each segment.
Entries are charged before retention,
including subgroup results before materializing occurrences.
These limits are not configurable and do not change counts or ordering below the ceiling.
Exhaustion returns exit code 2 with an incomplete-analysis diagnostic, no partial report or
snapshot, and no changes to existing artifacts. Exclude generated/repeated code to reduce work.


## Largest Items

- Largest modules are ranked by code lines.
- Largest classes and functions are ranked by span: physical lines from the first decorator to the last line of the
  body, including blank lines, comments, and docstrings.
- Names are qualified with the file path and enclosing definitions: `src/pkg/module.py:Outer.Inner.method`. Nested
  function names use plain dots, without `<locals>`. The first line of each definition is reported to tell apart
  definitions with the same qualified name, such as a property getter and setter.
- Spans of nested definitions overlap: a method's lines also count toward its class, and an inner class's lines count
  toward its outer class.
- A class's `methods` count only includes `def` and `async def` statements directly in the class body, not ones nested
  inside `if` blocks or inner classes.
- Rankings cover all analyzed files, with the file's source/test kind shown next to each row. Ties sort by path, line,
  and name.

## Output

Plain and Rich output contain these sections:

- Line Categories: every category with total, share of physical lines, and source/tests/other columns.
- Semantic Tags: every tag and marker with lines, share of code lines, and source/tests/other columns.
- Statements: files, physical, code, statements, code per statement, and continuation lines for source, tests, other,
  and total.
- Constructs: construct counts for source, tests, other, and total.
- Test Placement: every placement with lines and share of test-file code lines, and the number of tests with test-file
  code lines per test.
- Areas: the same columns as Statements, per repository area.
- Largest Modules, Largest Classes, and Largest Functions.
- Duplication: code lines, duplicated lines, and share for source, tests, other, and total, followed by the largest
  duplicate blocks.
- Changes Since Baseline, first, when `--baseline` is used.
- Failures, when any file failed.

Rich is optional. Without Rich, or with `--no-color`, the plain renderer is used.

## JSON Shape

`--format json` writes a distinct top-level shape, separate from the repository and profile JSON. Redirect it to a
file to keep a snapshot.

```json
{
  "report_type": "composition",
  "schema_version": 4,
  "analyzer": {"name": "slopscope.composition", "version": 4, "python_version": "3.13.1"},
  "detectors": [
    {"name": "qt", "kind": "tag", "version": 3},
    {"name": "logging", "kind": "tag", "version": 4},
    {"name": "data_shape", "kind": "tag", "version": 3},
    {"name": "compat", "kind": "marker", "version": 1},
    {"name": "test_placement", "kind": "placement", "version": 4},
    {"name": "duplication", "kind": "duplication", "version": 1}
  ],
  "path": ".",
  "settings": {
    "language": "Python",
    "limit": 10,
    "max_source_bytes": 16777216,
    "max_source_tokens": 250000,
    "max_total_source_bytes": 134217728,
    "max_total_tokens": 8000000,
    "max_total_anchors": 2000000,
    "min_duplicate_tokens": 50,
    "qt_modules": ["PyQt5", "PyQt6", "PySide2", "PySide6", "qtpy"],
    "logging_patterns": [],
    "compat_markers": ["legacy", "fallback", "compat"],
    "excluded_paths": [".git", ".venv", "build", "dist"],
    "include_globs": [],
    "source_dirs": ["src"],
    "test_dirs": ["tests"],
    "areas": ["scripts", "examples", "specs"]
  },
  "categories": ["blank", "comment", "docstring", "import", "definition", "assertion", "error_handling",
                 "literal_data", "other_code"],
  "tags": ["qt", "logging", "data_shape"],
  "markers": ["compat"],
  "test_placements": ["test", "fixture", "setup", "module_level", "helper_or_unknown"],
  "constructs": ["classes", "functions", "data_shape_classes", "qt_classes", "tests"],
  "total": {
    "name": "total",
    "files": 2,
    "physical": 40,
    "code": 31,
    "statements": 17,
    "continuation_lines": 12,
    "duplicated_lines": 6,
    "code_per_statement": 1.82,
    "categories": {"blank": 6, "comment": 1, "docstring": 2, "import": 3, "definition": 5, "assertion": 0,
                   "error_handling": 1, "literal_data": 4, "other_code": 18},
    "tags": {"qt": 0, "logging": 2, "data_shape": 3},
    "markers": {"compat": 0},
    "test_placement": {"test": 4, "fixture": 1, "setup": 0, "module_level": 2, "helper_or_unknown": 0},
    "constructs": {"classes": 2, "functions": 5, "data_shape_classes": 1, "qt_classes": 0, "tests": 2}
  },
  "kinds": [{"name": "source", "files": 1, "...": "same fields as total"}],
  "areas": [{"name": "src", "files": 1, "...": "same fields as total"}],
  "largest_modules": [{"path": "src/pkg/app.py", "kind": "source", "code": 25, "physical": 32, "statements": 14}],
  "largest_classes": [{"path": "src/pkg/app.py", "name": "App", "qualified_name": "src/pkg/app.py:App", "line": 8,
                       "lines": 20, "methods": 3, "kind": "source"}],
  "largest_functions": [{"path": "src/pkg/app.py", "name": "App.run", "qualified_name": "src/pkg/app.py:App.run",
                         "line": 12, "lines": 9, "kind": "source"}],
  "duplicates": [{"lines": 6, "tokens": 57, "occurrences": [
    {"path": "src/pkg/app.py", "start_line": 20, "end_line": 25, "kind": "source"},
    {"path": "tests/test_app.py", "start_line": 4, "end_line": 9, "kind": "tests"}]}],
  "baseline": null,
  "churn": null,
  "files": [{"path": "src/pkg/app.py", "kind": "source", "area": "src", "...": "same count fields as total"}],
  "failures": [{"path": "src/pkg/broken.py", "error": "syntax error: invalid syntax (line 3)"}]
}
```

- Every category, tag, marker, placement, and construct is present in every count object, even when its count is
  zero. The top-level `categories`, `tags`, `markers`, `test_placements`, and `constructs` lists give their order.
- `detectors` lists every semantic detector with its version. A detector's version changes when its rules change, so
  its counts should only be compared between reports with the same detector version.
- `kinds` always contains `source`, `tests`, and `other`, in that order. `areas` contains the areas that have files,
  sorted by code lines, files, then name.
- `code_per_statement` is rounded to two decimals and is `null` without statements.
- `schema_version` changes when the JSON shape changes. `analyzer.version` changes when the counting rules change, so
  numbers from different analyzer versions should not be compared directly.
  Analyzer version 4 corrects signature/header, generic-parameter, and annotation-only binding
  boundaries for overloads. Semantic/placement detector version 3 introduced the corrected lexical rules.
  Test-placement detector version 4 recognizes explicit pytest class opt-outs.
  Version 3 keeps comprehension iteration targets out of surrounding overload bindings.
  Version 2 resolves size-limit overload exemptions through scoped typing imports (including aliases)
  instead of decorator spelling. Composition line counts and JSON schema version 4 are unchanged; size-limit
  function counts and keys may change for custom or shadowed decorators.

With `--project`, the top level has `report_type: "composition_projects"`, `schema_version`, `analyzer`, `detectors`, a
`projects`
array whose items contain `name`, `path`, and a full `report` object as above, and `skipped_projects` for missing
optional projects.

## Local Composition History

From the repository root, run the first command whenever you want to keep a measurement,
for example before and after a refactor. Use the same history directory on each run.

```bash
slopscope --composition --record-history ../metrics-history
slopscope --history ../metrics-history
slopscope --history ../metrics-history --limit 5 --format json
```

Capture creates the directory on first use and adds one small JSON file per complete run.
An incomplete scan leaves earlier captures intact and adds no point. For a workspace with
several projects, pass one repository path per capture and give each its own history directory.
Keep the directory private if repository paths or settings are sensitive. The filesystem must
support hard links. To prune old runs, remove their record files.

Inspection reads the saved records and shows the latest 20 by UTC capture time, oldest first.
Each row shows file, physical line, code line, statement, continuation line, and duplicated
line counts. A signed number in parentheses is the change since the previous displayed row.
The first row shows totals only. A comparison gap identifies a change in repository path,
composition schema, analyzer, detectors, or counting settings. That row starts a new comparison
with its own totals. In JSON, `delta` is null on the first row and at a gap, `changed_context`
names the differences, and `kinds` contains the breakdown by file kind.

Inspection scans the entire directory even with a small display limit. An invalid
`slopscope-*.json` record stops the read with a diagnostic. Use a dedicated directory.
When combining capture with `--snapshot`, save the full snapshot outside that directory
or choose a filename that does not match the record pattern.
For per-file detail or comparison against a specific reference run, use a snapshot.

## Snapshots And Baselines

`--snapshot PATH` writes the same JSON that `--format json` prints, so a snapshot can be kept in CI artifacts or next to
a release. slopscope adds no timestamp or commit to it, so name the file accordingly.
Snapshots are published only when analysis completes without failures. A read, decode, tokenization, or parse
failure, including traversal recursion or memory exhaustion after parsing or during duplicate analysis,
leaves an existing snapshot byte-identical and does not create a new snapshot. With multiple projects,
a failure in any selected project prevents publication of the whole snapshot; optional missing projects remain
skippable. The partial report and diagnostics still appear through the selected output format and stderr, with
exit code 1. A subsequent complete run can replace the snapshot normally.
Before analysis, snapshot destinations that alias selected Python files, the loaded configuration, or the baseline
are rejected with exit code 2 and no report or writes. Resolved symlink paths and hardlinks are checked too, across
all selected projects. Preflight captures the destination identity once and compares it with the same
source admissions used by the analysis. A source changed between discovery and opening fails analysis.
A distinct snapshot inside the repository is allowed.
Preflight also records the destination file generation: device, inode, size, and modification and
change times (or that the file is absent). Publication compares it before staging and again
immediately before replacement, together with the parent-directory identity. A destination edited
in place, replaced, or newly created during analysis or staging is refused with exit code 2 and
"snapshot target changed after preflight"; the concurrent bytes are kept. On filesystems with coarse
timestamps, a same-size rewrite within one timestamp tick of the previous write is not detectable.
Writers serialize publication through a persistent sibling `.NAME.lock` kernel lock. A writer waits
at most 10 seconds for it. If another writer still holds the lock, the command exits 2 with
"snapshot lock busy", leaves the snapshot unchanged, and can be retried once that writer finishes.
The JSON is serialized first and written to a sibling temporary file. A short write is refused before
flushing or updating permissions. A complete stage is flushed and atomically replaces the destination.
Precommit write or replacement errors exit with code 2, preserve the previous snapshot, and remove the temporary file.
The snapshot file is fsynced before replacement, and its parent directory is fsynced afterward.
A directory-fsync failure exits 2 without a terminal report and explicitly says "published; durability unconfirmed":
the new snapshot is already visible and is not rolled back.
Once both synchronization steps succeed, the CLI renders, writes, and flushes its display output.
If any of those steps fails, stderr reports the published snapshot path and the display error,
and the command exits 2. After a stream error such as a closed pipe, the unsent report is discarded
so interpreter shutdown neither retries it nor changes the exit status.
The snapshot remains available for comparison.
Existing mode bits are retained; new snapshots use mode 0600 (use `chmod` to share them).
Snapshot output has the same 16 MiB (16,777,216 bytes) ceiling as the baseline reader,
including the entire multi-project envelope. The complete serialized UTF-8 bytes (formatting
and final newline included) are checked before creating a temporary file. Exact-limit output
is accepted; overflow returns exit code 2 without a report or publication, retaining every
previous snapshot byte. Terminal-only JSON output is not subject to this artifact ceiling.
A symlinked snapshot updates the resolved target approved during preflight. Publication rechecks
that resolution and the destination and parent-directory identities before writing and again before
replacement. A changed target, including a symlink retarget during analysis or writing, returns exit
code 2 without a report and preserves existing outputs; temporary files are removed.
Verification and replacement run under a persistent sibling `.NAME.lock` kernel lock, so a second writer
with a superseded preflight generation is refused after waiting. Lock entries must be single-link regular
files, opened with `O_NOFOLLOW` and checked against their descriptor after acquiring POSIX `flock`.
Do not remove these lock files while writers may be active. Platforms without these APIs refuse publication.
Destinations must be regular files or absent; devices, FIFOs,
and directories are rejected. Atomic replacement requires a writable parent directory and a replaceable
destination (single-file bind mounts are unsuitable). Ownership, ACLs, extended attributes, and hard-link
identity are not preserved. A read-only file can be replaced when its parent directory is writable.

`--baseline PATH` loads an earlier snapshot and adds a comparison. Inputs must be regular files of at most
16 MiB (16,777,216 bytes), including multi-project snapshots. The reader requests at most the size of the opened
file plus one byte to detect growth. Special files such as FIFOs are refused without waiting for a writer.
Symlinks to regular files remain supported. After the read and before decoding, the reader verifies descriptor
identity, size, and timestamps and checks that the number of bytes read matches the descriptor's size.
In-place changes and incomplete reads return exit code 2 and preserve the prior snapshot. If the pathname is
atomically replaced, the reader continues using the opened inode and allows unlink-only ctime changes.
Type, size, or read failures also return exit code 2 without changing baseline or snapshot bytes.
The reader closes the descriptor even if buffered stream setup fails.

Comparison rules:

- A baseline must match the report's `report_type` and provide the current `schema_version` as a JSON integer.
  In a multi-project baseline, each nested project report must have `report_type: "composition"`
  and the same integer schema version as the enclosing snapshot.
  Incompatible baselines (for example a multi-project snapshot for a single-path report), non-integer schema
  markers, and missing or invalid files return a `slopscope:` error and exit code 2.
  Duplicate JSON object keys at any nesting level (even with identical values) and excessively nested
  JSON also fail with a concise filename diagnostic and exit code 2, without a report or
  snapshot write; existing baseline and snapshot files remain unchanged.
  Integer-decoder resource failures (including huge integers in unused extension fields) are
  normalized to a bounded numeric-decoding diagnostic and exit code 2 without snapshot publication.
  `NaN`, `Infinity`, `-Infinity`, and floating-point literals that overflow also return exit code 2
  before comparison, including in unused extension fields. Unknown fields with valid JSON are accepted.

- When present, `analyzer.name` and `analyzer.python_version` must be strings and `analyzer.version`
  must be an integer. This applies to both snapshot loading and direct comparisons. Older snapshots
  may omit these fields. A missing name does not affect comparability. Missing versions retain the
  comparison warnings and appear as `null` in the result.
- A different analyzer name or version, detector inventory or version, or counting setting (every `settings` entry except
  `language`, `limit`, `max_source_bytes`, `max_source_tokens`, `max_total_source_bytes`,
  `max_total_tokens`, and `max_total_anchors`, which only control presentation or admission) prints a
  `slopscope: warning:` line on stderr and marks the comparison as not comparable, because the numbers may differ from
  changed rules or settings alone. A detector present on only one side also prints a warning and marks the
  comparison as not comparable; deltas are still reported. A different Python version is
  reported as a warning but stays comparable.
- Missing headline counts in the baseline total mark the comparison as incomparable and name each
  missing field in a warning. The corresponding deltas remain unknown. Missing detail metrics
  and per-kind counts remain readable as unknown deltas.
- A nonempty `failures` list in the baseline or any failed source in the current scan marks
  the comparison as incomparable. Warnings identify the incomplete scan and its failure count.
  Available deltas are retained as provisional evidence. Older baselines may omit `failures`;
  a present `failures` value that is not a list is rejected as an invalid baseline.
- Deltas are computed for `total`, `source`, `tests`, and `other`, for files, physical, code, statements, continuation
  lines, duplicated lines, and every category, tag, marker, construct, and test placement.
- Plain and Rich output show unknown deltas as `-`, known zero as `+0`, and signed changes,
  preserving comparison warnings in both formats.
- Plain and Rich output show a Changes Since Baseline table first. It always lists the headline metrics and lists
  every other metric that changed in any scope.
- In JSON, `baseline` is `null` without `--baseline`. Otherwise it holds `path`, `analyzer_version`,
  `python_version`, `comparable`, `warnings`, and `deltas`: for each scope, every metric as
  `{"baseline": 10, "current": 12, "delta": 2}`, with dotted names such as `categories.import` or `tags.logging`. A
  metric that the baseline lacks has `null` as baseline and delta. Present comparison counts must be
  nonnegative integers (booleans, null, strings, and containers are rejected), and present metric groups
  must be objects. Detector entries require string `name` and `kind` fields and a nonnegative integer
  `version`. Kind and project entries require string names. Detector, kind, and project names must be
  unique within their lists; malformed identities and metrics fail with exit code 2 and a field path.
  For files, physical lines, and code lines, the sum of present kind counts must be at most
  the corresponding total when it is present. Older kind names remain accepted and contribute
  to the sum. Missing kind counts leave the subtotal as a lower bound.
  Calling `slopscope.composition_baseline.compare()` with a mapping applies the same count and
  metric-group checks to the total and kind scopes, raising `BaselineError` with the offending
  field path. Missing counts remain unknown.
- With `--project`, the baseline must be a multi-project snapshot. Projects are matched by name; a project that the
  baseline lacks gets a warning and a comparison without baseline values.
  Validation reuses the same metric paths for every project's total and kind counts and formats field paths only
  when a metric or group is invalid.
- `--baseline` and `--snapshot` must name distinct files, including through symlink or hardlink aliases.
  To refresh a baseline, write a separate snapshot and explicitly replace the baseline after reviewing it.

## Monthly Churn

`--churn` adds Python lines added and removed per month from Git history. It is opt-in, because it runs `git log` in the
analyzed path.

- The requested ref is resolved once to a commit SHA. Git must return a single full SHA-1 or SHA-256
  object ID. Malformed ref output skips churn before reading history. Every log command, including the fallback
  for older Git options, uses that commit even if the ref moves during analysis.
- It reads the first-parent history of `churn_branch` (default `HEAD`), so a merged branch counts once, as the merge's
  diff against the branch it was merged into, in the month of the merge. No branch name such as `main` is assumed.
- Only paths below the analyzed path count, with paths relative to it, so a subdirectory of a repository or a
  configured project reports its own churn.
- Git detects renames across the whole worktree. For a selected subdirectory, a rename into it
  contributes only the changed lines, and a rename out contributes nothing. Churn applies the report's
  filters and classification to the destination path relative to the selected directory.
- The same rules as the report apply: only Python files, the same excludes and include globs, and the same source,
  tests, and other split. Binary changes are ignored.
  Churn splits each exclusion into path segments once per invocation and reuses those segments for all records.
  Single-segment exclusions can match any component, and nested exclusions match contiguous components.
- Months use the committer date in the commit's own time zone. The window covers `churn_months` months including the
  current one, and months without commits are listed with zeros.
- Each churn Git command has a 30-second timeout. On expiry its process group (Windows: process tree) is
  terminated and churn is skipped with a concise notice; report analysis and its exit code are preserved.
  Reader cleanup after termination has a one-second total timeout; if it expires, reading is abandoned
  without closing potentially busy pipes from another thread. Windows process-tree termination is best-effort and has not been tested
  on Windows; a descendant may survive if tree termination fails.
  KeyboardInterrupt and SystemExit during reader cleanup propagate after process termination and reaping.
  A timed-out log is never retried; the fallback for unsupported Git options still applies.
- Each churn Git command retains at most 16 MiB (16,777,216 bytes) of combined stdout and stderr,
  read in 64 KiB chunks. Exceeding the budget terminates the owned process group/tree and skips churn
  without a retry, through the same bounded cleanup as a timeout. Source analysis, snapshot success
  policy, and the report exit code are unchanged.
  The Git log budget covers the whole worktree's diff output, including paths outside a selected subdirectory.
- If `git log` fails after retrying, text and JSON report `git log failed` with the same escaped preview
  of up to 64 bytes of Git stderr. An ellipsis marks truncation.
- Malformed Git history (invalid month markers or counters, missing NUL boundaries, or incomplete
  rename operands) skips the entire churn result with a bounded category/record diagnostic. No partial
  or fabricated zero history is published. Empty history and binary-file exclusions remain supported.
  The collector parses the bounded capture one NUL-delimited field at a time and updates monthly
  totals as records pass the filters. Excluded records are still validated.
- Churn Git commands run with the hardened Git environment described in the README: no implicit bare
  repositories, no fsmonitor, no signature verification programs, and no Git transports. Churn reads cached
  history in partial clones and is skipped with a Git diagnostic if a required object is missing.
- Outside a Git repository, with an unknown ref, without Git, or when Git fails to start, the report
  records why churn was skipped and stderr gets a `slopscope: skipping churn:` notice. The exit code
  stays the same. A missing executable reports `git was not found`. Other launch failures report
  `could not start git` with a short OS error code. If the ref already resolved, the report keeps its commit SHA.

This is churn, not growth: net lines per month mix new code with rewrites, moves between kinds, and deletions.

In JSON, `churn` is `null` without `--churn`. Otherwise it holds `ref` (the requested label), `commit` (the resolved SHA, or null before resolution), `months`, `since` (the first month), `status`
(`ok` or `skipped`), `reason`, and `rows`, one per month, each with `added`, `removed`, and `net` counts for `total`,
`source`, `tests`, and `other`.

## Known Limits

- Tags only see names bound through imports. They cannot follow objects through attributes, parameters, or return
  values, so framework and logging usage through `self` or injected objects is undercounted.
- Framework detection covers Qt only, and the `compat` marker is a wording heuristic.
- Test placement follows default pytest and unittest conventions; custom `python_functions` or `python_classes`
  settings are not read.
- Parsing is limited to the syntax supported by the running interpreter.
- Files are analyzed sequentially. On a repository of about 980 Python files and 536,000 lines, the full report takes
  about 5 seconds, so there is no parallel mode.
- Duplicate detection finds exact token copies that start at a line start in every copy. Copies with renamed names or
  changed literals, and copies that start mid-line in one file, are not found.

## Rendering checks

Plain and Rich reports preserve printable paths and diagnostics, including bracketed filenames.
Nonprinting characters in paths, project labels, unit names, and diagnostics appear as visible
escapes (`\n`, `\r`, `\t`, `\xHH`, `\uHHHH`, `\UHHHHHHHH`), preventing terminal
commands and inserted report rows. JSON and snapshot identities keep the exact original values.
Rich retains explicit table styles; it does not interpret labels as markup. The dependency-free
plain fallback remains available. Human duplicate tables list at most five locations per block,
then state how many more were omitted; JSON retains every occurrence. Monthly churn shows signed
net totals and source/test/other nets, including zero months, or the reason it was skipped.

`tests/test_composition_render.py` checks these boundaries and comparable/incomparable baseline
warnings with synthetic report data. Run `uv run --extra rich pytest tests/test_composition_render.py`
to include actual Rich rendering alongside plain text and structured-data assertions.
