# slopscope

Colorful repository line-count reports by language, source, tests, and directory, with `cloc` support and a
pure-Python fallback.

The latest tagged pre-release is `0.4.0a2`; the newest version on PyPI is `0.3.0a1`, which lacks some of the options
and limits described here. Use a source checkout for the current state.

The repository contains the installable Python package,
`cloc`-backed language summaries and file summaries, internal report data models, a pure-Python fallback for
physical-line reports, default path classification, rendered reports for language, source/test, area, and directory
summaries, `[tool.slopscope]` configuration loading from `pyproject.toml`, configured profile execution for YAML
totals and grouped top-N reports, configured multi-project workspace reports, an opt-in Python composition
report, and a size-limits check.

`slopscope` is intended to replace small, repeated `just loc` and `just yaml-lines` implementations with one
reusable Python CLI that can be added as a development dependency.

## Current Features

- Language summaries using `cloc` when available.
- Pure-Python fallback for environments without `cloc`.
- Plain text output without optional dependencies.
- Optional Rich colored terminal tables with plain text fallback.
- Source-vs-tests summaries for `src/` + `tests/` projects.
- Directory buckets sorted by line count.
- Repository area summaries for source, tests, docs, scripts, examples, specs, and tooling.
- Configuration from `[tool.slopscope]` in `pyproject.toml`, or from `--config PATH`.
- Configured excludes, include globs, language filters, source/test dirs, named areas, and nested buckets
  for the default single-repository report.
- Named profile execution from `[tool.slopscope.profiles]`.
- YAML-only total profiles with `--total-only` integer output.
- Physical-line profile totals for compatibility with `wc -l`-style recipes.
- Grouped top-N profile reports for path patterns such as `roles/*`.
- Multi-project workspace reports from `[tool.slopscope.projects]`.
- Optional project skipping for missing configured projects.
- JSON output for future CI or badge integrations.
- Python composition report (`--composition`): every physical line of every Python file in one structural category
  (blank, comment, docstring, import, definition, assertion, error handling, literal data, other code), statement
  counts, continuation lines, overlapping semantic tags (Qt, logging, data shapes) resolved through imports, a
  compatibility-wording marker, test-file placement (tests, fixtures, setup, module level, helpers), token-based
  duplicate detection, the largest modules, classes, and functions, JSON snapshots with baseline comparison, and
  opt-in monthly churn from Git history. Standard library `ast` and `tokenize` only, configurable through
  `[tool.slopscope.composition]`.
- Local composition trends. Run `slopscope --composition --record-history ../metrics-history`
  from a repository each time you want to keep a measurement. Later, use
  `slopscope --history ../metrics-history` to see totals and changes across runs.
  See [Composition history](docs/composition.md#local-composition-history).
- Size-limits check (`--size-limits`): functions, methods, and classes over a span limit and test files over a
  code-line limit must be recorded in a JSON allowlist, where they may shrink but not grow. Report, strict, seed, and
  update modes, configurable through `[tool.slopscope.size_limits]`.

## Installation

Install the published pre-release as a development dependency. Pre-release resolution must be enabled while the latest
available version is pre-release-only:

```bash
uv add --dev --prerelease allow slopscope
uv run slopscope
```

For pip-based environments:

```bash
python -m pip install --pre slopscope
slopscope --help
```

To use a source checkout:

```bash
git clone https://github.com/ephes/slopscope.git
cd slopscope
uv run slopscope --help
uv run slopscope --engine python .
```

To use the checkout as an editable development dependency in another repository:

```bash
uv add --dev --editable ../slopscope
uv run slopscope
```

`cloc` counts files with identical content only once and skips empty files, so its file totals can be lower than those
of the Python engine.

`cloc` is optional. With `--engine auto`, `slopscope` uses `cloc` when the binary is available on `PATH` and falls
back to the pure-Python engine otherwise. Install `cloc` separately if you want `cloc` code-line semantics.

Each cloc invocation captures at most 16 MiB of combined stdout/stderr in 64 KiB reads and has a
30-second execution timeout, followed by bounded process-tree cleanup
(up to 6 extra seconds on POSIX, 11 on Windows). Windows tree termination is best-effort and untested. Output overflow, a timeout, or executable startup failure
returns exit code 2 with a diagnostic and no report; auto mode does not fall back after such a failure.
This applies to language summaries, file summaries, and cloc-backed profiles, including slow large repositories.
Use `--engine python` for physical-line counts if cloc takes too long.

Cloc stdout (including CSV filenames) must decode strictly using the process locale encoding.
Invalid stdout bytes return exit code 2 with a bounded diagnostic and no report. Stderr diagnostics
use the same encoding with replacement for undecodable bytes and preserve the cloc exit status
when stdout decodes successfully. Use a matching UTF-8 locale for UTF-8 filenames.

Cloc CSV parsing preserves embedded LF, CR, and CRLF sequences, commas, tabs, and boundary whitespace
in quoted filenames. Stderr diagnostics normalize line endings to LF.
slopscope asks cloc for the unit separator (`0x1F`) as delimiter, because cloc does not quote filenames and a
comma in a name would otherwise split the record.
Malformed cloc records, missing or invalid nonnegative counters, and CSV parser failures
return exit code 2 with a bounded row/category diagnostic, without publishing partial totals.
Required CSV headers must be unique (including case/whitespace variants); the language-summary
`files` and `filename` aliases are accepted individually, never together. Extra metadata columns remain supported.
The language-summary parser accepts at most one `SUM` row. Multi-project snapshot rows
sum the individual language counts when the supplied language rows omit `SUM`.
File rows are normalized and admitted before filtering: repeated identities, absolute/relative aliases,
and paths outside the selected root (including `..` components and linked parent directories that
leave it) refuse the whole report, including profiles. Only parent directories are resolved: a file
symlink is counted under its own path, as cloc counts it, even when its target lies outside the root. No conflicting counters are merged or silently omitted.
Within one rooted file report, rows with the same parent path spelling share its resolution.
Before returning rows, the parser resolves each distinct parent path spelling once more, including
parents with a single row. It rejects the report if a destination has changed or a recheck fails.
CSV parsing streams records under a fixed 100,000-data-record ceiling (including `SUM`, excluding
the header), independently of the capture-byte ceiling. The first excess record refuses the whole
report before domain conversion; exact-limit input remains supported. This applies to both parser
entry points, normal reports, and cloc-backed profiles.
Normal cloc reports use one file-summary invocation: language headlines and `SUM`, source/test,
area, and directory counts all project the same validated, filtered file rows. The CSV `SUM` counters
are ignored and recomputed. This is one captured counting generation, not a filesystem snapshot:
cloc may still observe edits during its own traversal. An empty file capture, for example outside a Git
repository or before the first `git add`, returns exit code 1 without a report or profile total;
filtering a nonempty capture down to zero rows still succeeds.
Empty CSV reports and the file report's `SUM` row remain supported by the parser.

Rich is also optional. Human-readable output defaults to `--format rich`, but if Rich is not installed the command
falls back to plain text. Install the `rich` extra (`slopscope[rich]`, available since `0.2.0a1`) for colored
tables; the base install has no runtime dependencies and remains correct for `--format plain` and `--format json`.

## Usage

```bash
uv run slopscope
uv run slopscope path/to/repository
uv run slopscope --engine cloc
uv run slopscope --engine python
uv run slopscope --format plain
uv run slopscope --format json
uv run slopscope --no-color
uv run slopscope --config path/to/pyproject.toml
uv run slopscope --project frontend
uv run slopscope --project frontend --project backend
uv run slopscope --project all
uv run slopscope --profile yaml --total-only
uv run slopscope --profile roles --top 20
uv run slopscope --composition
uv run slopscope --composition --format json > composition.json
uv run slopscope --composition --project all --limit 20
uv run slopscope --composition --snapshot composition.json
uv run slopscope --composition --baseline composition.json
uv run slopscope --composition --churn
uv run slopscope --size-limits
uv run slopscope --size-limits --strict
uv run slopscope --size-limits --seed-allowlist
uv run slopscope --size-limits --update-allowlist
```

For migration compatibility, the package also exposes:

```bash
uv run count-lines-of-code
```

The current implementation supports `--engine auto|cloc|python`. `auto` uses `cloc` when it is available and falls
back to the Python engine when `cloc` is not on `PATH`. `--engine cloc` keeps failing clearly when `cloc` is
unavailable.

Missing repository roots and regular files used as roots fail with exit code 2 before any report or
allowlist write. Existing empty directories are allowed. Missing optional configured projects remain
skippable. Permission and I/O failures and non-directory components in configured project paths fail
with exit code 2. A dangling symlink anywhere along a configured project path also fails with exit code 2,
including for optional projects. A symlink to a directory is accepted and reports display the configured path.
Configured scans use the resolved directory selected during admission and check its identity before and after
analysis. If an alias is retargeted or that directory is replaced, the affected scan returns exit code 2 without
publishing a report, snapshot, or allowlist.

Git file discovery (`git ls-files`) captures at most 16 MiB of combined stdout/stderr in 64 KiB
reads and has a 30-second execution timeout followed by bounded
process-tree cleanup (up to 6 extra seconds on POSIX, 11 on Windows). Windows tree termination is best-effort and
untested. Output overflow or a timeout is a hard analysis error:
the CLI returns exit code 2 with a diagnostic, without a report, snapshot, or allowlist write. Partial Git output
is discarded and no filesystem fallback runs on overflow or timeout. This applies to Python reports, physical-line profiles,
composition, and size-limits. Git startup failures (including a missing executable) and nonzero exits retain the
filesystem fallback. Successful Git output must be empty or end in a NUL delimiter. A missing final NUL returns
exit code 2 without a report, snapshot, allowlist write, or filesystem fallback. NUL delimiters preserve unusual
filenames. As with Python's `subprocess.run`, process creation itself may not be interruptible on every platform.

On POSIX, captured cloc and Git commands retire their owned process group after successful
and nonzero wrapper exits too, including descendants with redirected pipes. Cleanup allows
0.2 seconds after TERM and 0.8 seconds after KILL; unconfirmed cleanup returns a bounded
error instead of accepting the result. Transient permission errors during TERM or absence
probing are retried within the same deadline. Confirmed cleanup preserves the wrapper's return code
and captured output. Descendants that leave the owned group are outside this guarantee;
Windows tree termination remains best-effort.

Git commands that slopscope starts (`git ls-files`, churn's `git rev-parse` and `git log`) and the cloc
process (whose own Git calls inherit the environment) run with command-line scope Git settings appended
through `GIT_CONFIG_COUNT` and `GIT_CONFIG_PARAMETERS` (for Git older than 2.31):
`safe.bareRepository=explicit`, `core.fsmonitor=false`, `log.showSignature=false`, and `core.quotePath=false`.
The last one keeps non-ASCII paths readable for cloc, which skips every path that Git quotes. Git still quotes names
with double quotes, backslashes, or control characters, so the cloc engine leaves those files out.
A cloned repository can track a directory laid out as a bare repository, for example
one named by a configured project, and Git would otherwise read that directory's `config` and run its
fsmonitor command; a directory without such a repository falls back to filesystem discovery as before.
Existing `GIT_CONFIG_COUNT` and `GIT_CONFIG_PARAMETERS` entries are kept and these settings take precedence.
Git older than 2.38 ignores `safe.bareRepository`. Report subprocesses also set `GIT_NO_LAZY_FETCH=1`
and an empty `GIT_ALLOW_PROTOCOL` allowlist. The allowlist blocks all Git transports, including local file
transport, even on clients without support for the lazy-fetch flag or with a protocol enabled in repository
configuration. Complete repositories and cached objects in partial clones can still be read. When churn needs
a missing object, it is skipped with a Git diagnostic.
Analyzing a directory whose own `.git` directory came from an untrusted source (an archive rather than a
clone) is still only as safe as running Git there; other command-running settings in such a `.git/config` are
outside this guarantee.

POSIX capture requires public `waitid`/`WNOWAIT` or macOS `kqueue` process observation
(including older macOS Python without `waitid`). The exited leader stays unreaped
until the last TERM/KILL attempt, reserving its process-group identity. On macOS (libproc)
and Linux (`/proc`), the TERM grace ends as soon as only that exited leader remains, so a
capture without lingering descendants adds no fixed delay; KILL is still sent before reaping.
Membership inspection shares the current cleanup deadline and retains at most 65,536 entries.
The macOS kqueue post-exit leader presence check gets its own short inspection budget, so an
exit observed just before the capture timeout is not misread as reaped elsewhere.
macOS libproc buffers stop growing at that ceiling; Linux streams at most 65,536 `/proc`
directory entries (plus one overflow probe) and reads at most 4 KiB per process stat file
(plus one overflow byte). Deadlines are checked between bounded OS calls; a single OS call
itself cannot be interrupted. Expired, oversized, truncated, failed, or unsupported listings
are unknown evidence, never proof of absence or permission to signal a released identity.
Where membership is unknown, the remaining TERM grace applies; the final safe KILL attempt
still precedes reaping the reserved leader. If the leader was
already reaped elsewhere (for example under an inherited `SIGCHLD` = `SIG_IGN`), its exit
status is lost and the capture fails with a bounded error instead of accepting status 0.
Before failing, a group whose other members are positively listed (macOS libproc, Linux
`/proc`) is retired with the same TERM/KILL sequence, because surviving members keep the group
ID reserved. Each TERM/KILL send then requires a fresh positive listing; an empty or unlistable group only
gets absence probes, and once the reaped leader has been observed, an interrupted or failed
cleanup never signals the released ID. Residual races remain in this reaped-elsewhere case: if
the last member exits between a listing and a signal and the ID is reused at once, that signal
could reach the new group; and if the leader is reaped before its exit is observed (while
output is still being read) and the capture then fails or is interrupted, the failure cleanup
still sends KILL to the group as before. The kqueue fallback detects a reaped
leader through libproc and treats an unconfirmed leader as reaped (fail closed).
Other exit-observation failures are also bounded capture errors. After reaping,
cleanup only checks absence with signal 0 (which sends no signal); it never sends another
terminating signal to a potentially reused identity. macOS may refuse signals to a
zombie-only group: this is accepted only when the subsequent absence check succeeds.
An extant or uninspectable group still refuses the result within the cleanup deadline.

Capture owns the child and its pipes during setup, including output-reader construction
and signal-handler setup. If setup fails or either reader thread fails to start, capture
discards partial output and runs bounded child termination, reader draining, and reaping.
Rollback closes unclaimed pipes. Readers close their own pipes, and a late-starting
reader cannot reuse a reclaimed pipe. The fixed diagnostic for reader construction or
startup failure is `could not start <command> output readers`. Cloc and Git discovery
return exit code 2 without a report, snapshot, or allowlist write. Git discovery stops
before the filesystem fallback.
Interruptions retain their original exit behavior.

During POSIX main-thread capture, supervisor SIGTERM runs the same bounded owned-tree
cleanup and exits with status 143 (`128 + SIGTERM`), without accepting partial output.
Repeated TERM during cleanup does not interrupt draining or reaping. Capture attempts to
restore the previous SIGTERM handler on every outcome. A recorded TERM takes precedence
over restoration failure, and an existing capture error or timeout retains its diagnostic.
If restoration is the only failure, capture discards the result with `could not restore
SIGTERM handler after <command> capture`. After a failed restoration, the capture handler
stays installed and any later SIGTERM exits with status 143. An ignored SIGTERM (`SIG_IGN`) or a handler not
installed from Python is left unchanged. Library captures in worker threads leave the
application's signal handlers unchanged; Windows retains its existing signal policy.

Git-discovered paths are deduplicated by exact spelling in first-seen order: unresolved index
stages still analyze the working-tree bytes once per path. Case and Unicode spellings stay distinct.
Git discovery accepts up to 100,000 distinct tracked paths per listing, before excludes, includes, or
symlink checks. This limit is independent of the 16 MiB subprocess output limit. The first excess
path returns exit code 2 without a report, snapshot, allowlist write, or filesystem fallback.
Filesystem fallback visits at most 200,000 entries (including excluded entries in visited directories),
admits at most 100,000 regular files and 20,000 directories (including the root), and descends at most
128 directory levels below the root. Excluded directories remain pruned; ordinary sorted depth-first
ordering is unchanged. These fixed per-discovery limits are checked before retaining excess entries
or sorting a listing. Overflow returns exit code 2 without a report, snapshot, or allowlist write.
The cloc engine's discovery is unchanged.

The Python engine discovers files with `git ls-files` when possible and otherwise walks the filesystem. It applies
default excludes for common caches, virtual environments, dependency directories, and build output, then counts
physical lines in mapped text-like files using UTF-8 with ignored decode errors. Source symlink files and paths
through symlink directories below the selected root are skipped by both Git and filesystem discovery, including
links to contained files. Composition, size-limits, and physical-line profiles use the same policy, so their totals
exclude these links. The cloc engine's discovery is unchanged. Python fallback reports are marked with
`Engine: python (physical lines)`.

Composition and size-limits bind discovered Python files to their root, directory, and regular-file
identities, then open each component without following links below the selected root. After reading,
they recheck those identities under the selected path before accepting the bytes. Changed or
nonregular sources make analysis incomplete; snapshots and allowlists are preserved. Descriptor
close failures also make analysis incomplete and preserve any earlier source error. Opening is
nonblocking so a substituted FIFO cannot wait for a writer. These modes require descriptor-relative
opening, `O_NOFOLLOW`, `O_DIRECTORY`, and `O_NONBLOCK`; platforms without these APIs refuse source
analysis with a diagnostic. Windows lacks them, so `--composition` and `--size-limits` are unsupported
on Windows and report every source as an incomplete-analysis failure. The selected root itself may be a symlink.

Allowlist reads require a regular file and compare its size, mtime, and ctime before and after the
bounded read. The read must return exactly the size recorded at opening. A length mismatch or
an in-place edit stops reports, update planning, and recovery backup creation with exit code 2
before publication. Existing destinations remain untouched.

Allowlist JSON integer-decoder resource failures, including in unused extension fields, return
exit code 2 with a bounded diagnostic that omits raw values. Report, strict, seed, and update
all preserve the refused allowlist bytes.

Both modes admit at most 16 MiB per Python source by default, checking the opened file's size and
bounding the byte read before PEP 263 decoding, AST parsing, or tokenization. Configure a positive
`max_source_bytes` under `[tool.slopscope.composition]` to change the ceiling. Exact-limit sources
are accepted; oversized or growing sources make analysis incomplete and preserve existing outputs.

Python physical-line reports and physical-line profiles read at most 16 MiB per included source
and 128 MiB of raw source bytes per report, using binary reads of at most 64 KiB. These fixed
limits include invalid UTF-8 bytes; decoding still ignores errors, CR/LF/CRLF count as line endings,
and a final unterminated decoded line counts once. One overflow-probe byte may be read. Oversized
or growing inputs return exit code 2 with an incomplete-analysis error and no report or total.
These limits are not configurable: exclude large generated or data files, or use the cloc engine.

Composition admits up to 250,000 tokenizer results per file before retaining them, including
comments, docstrings, layout, and the end marker. Set a positive `max_source_tokens` under
`[tool.slopscope.composition]` to change the ceiling. This ceiling is independent of the retained
code-token budget.

Composition also bounds the entire analysis per repository/project: 128 MiB of raw source bytes,
8,000,000 retained code tokens, and 2,000,000 potential duplicate anchors (code line starts within
each token segment). These ceilings include all files together; unique interned strings cannot
outnumber admitted code tokens. Raw bytes are charged before decoding, including reads from failed
files. A file's token/anchor batch is admitted before changing the shared interner or retaining its
segments. Configure positive `max_total_source_bytes`, `max_total_tokens`, and `max_total_anchors`
under `[tool.slopscope.composition]`. Overflow stops analysis with exit code 2 and no partial report
or snapshot/allowlist; prior artifacts survive. Size-limits applies only the source-byte ceilings:
it skips composition's semantic detectors and duplicate-detection token segments. It still
classifies lines, measures definition spans, and resolves overload decorators.
These aggregate settings do not apply to cloc. All ceilings accept exact-limit inputs and leave complete-report counting unchanged.

If an included mapped regular file exists but cannot be opened or read at counting time (for example, permission
denied), Python reports and physical-line profiles fail with exit code 2 and an incomplete-analysis diagnostic
naming the file, without a report or total. The check is limited to that case: tracked paths that are missing
from the working tree (working-tree deletions, sparse checkouts, files removed during the run) and paths that are
not regular files (directories, submodule entries, special files) are still skipped without a diagnostic, as are
unknown languages and files excluded by configuration. The cloc engine and composition retain their own file-read error handling.

Composition and size-limits inspect discovered Python paths with explicit stat calls. Missing
tracked files (including paths whose parent directory became a regular file) and looping
symlinks remain skipped; other stat failures (including permission and I/O errors) make
analysis incomplete with exit code 2 and preserve snapshots and allowlists. Nonregular paths
remain skipped, and regular-file/link identity admission stays in the source-opening boundary.

Filesystem traversal errors fail Python reports, profiles, composition, and size-limits with
exit code 2 and a bounded affected-path diagnostic, preserving snapshots and allowlists.
Deliberately excluded directories remain pruned.

Human-readable output defaults to `--format rich`. Rich is optional: when it is not importable, `slopscope` falls
back to the plain renderer. Use `--format plain` for deterministic dependency-free text, `--format json` for
structured output, or `--no-color` to force colorless human-readable output. In a terminal, Rich tables shrink to the
window, down to 80 columns, and wrap long names. In files and pipes they keep a fixed width.

When the reader of standard output closes early, as in `slopscope --format json | head`, the command ends without a
traceback and with exit code 141 (`128 + SIGPIPE`). After a published snapshot it exits 2 with a diagnostic instead.

Ctrl-C ends the command with `slopscope: interrupted` instead of a traceback, followed by any recovery notes. The
process still ends by `SIGINT`.

Human reports and diagnostics display nonprinting characters in repository paths, project/profile
labels, unit names, and errors as visible escapes: `\n`, `\r`, `\t`, `\xHH`, `\uHHHH`, or
`\UHHHHHHHH`. This includes ESC/OSC/CSI controls, C1 controls, Unicode directional controls and
line separators. Printable Unicode and literal brackets remain readable; Rich applies only its
own table styling. The renderer passes through fully printable text and copies printable spans as
a unit around escapes, keeping allocation low for long diagnostics with few controls.
Data cannot insert terminal commands or new report rows. JSON values, allowlist
keys, snapshot identities, and filesystem paths retain their original characters. Use JSON for
exact identities; a human display escape can also occur literally in a filename.

By default, `slopscope` looks for `[tool.slopscope]` in `pyproject.toml` under the inspected path. Missing
configuration keeps the built-in defaults. Use `--config PATH` to load a specific TOML file; missing files, invalid
TOML, invalid UTF-8 encoding, and invalid field types fail with a clear `slopscope:` error and exit code 2.
Loaded configuration must be a regular file of at most 1 MiB, checked with a bounded read before
analysis. Refusals preserve snapshots and allowlists; see [Configuration](docs/configuration.md).
Excessive TOML nesting returns the same configuration error status without a traceback.

Current single-repository configuration supports:

- `exclude_languages` and `include_languages`
- `exclude_dirs`
- `include_globs` for relative-path selection in both engines
- `source_dirs` and `test_dirs`
- `areas`
- `nested_bucket_dirs`

Configured `profiles` can be selected with `--profile NAME`. Configured `projects` can be selected with
`--project NAME`, repeated as needed, or `--project all`.

Project execution supports:

- paths resolved relative to the configuration file
- top-level filters and classification settings applied to each project
- multi-project plain, Rich, and JSON output
- optional missing projects skipped with a concise stderr notice
- required missing projects failing clearly with a non-zero exit

`--project` and `--profile` cannot be combined in the current implementation.

Profile execution supports:

- `include_languages`, `exclude_languages`, and `include_globs`
- `physical_lines = true` for Python fallback physical-line totals, even when `--engine cloc` is selected
- `physical_lines = false` for normal engine semantics: `cloc` code lines when `cloc` is selected or available, and
  Python physical lines when the Python fallback is selected
- `group_by = "roles/*"` style grouped reports, displayed as `roles/<name>`
- `top = N` in config, with `--top N` as a CLI override; without `--profile`, `--top` is a usage error
- `--total-only` for one integer plus a newline; without `--profile`, `--total-only` is a usage error

When a profile sets its own language filters or include globs, those profile values are used for that profile.
Top-level values are used only when the profile field is empty. Top-level `exclude_dirs` always apply.

The public aggregation helpers normalize configured paths once per call, before reading file rows.
Generator policies give the same source/test, area, and directory totals as tuple policies.
Configured rules are matched in their supplied order. The combined file report updates all three
sections in one pass over the file rows and retains only section totals. Individual aggregate helpers
also stream file rows.

Default rendered sections are:

- Language Summary
- Source vs Tests
- Repository Areas
- Directory Buckets

`--composition` switches to the Python composition report. Where the default report answers "how many lines", the
composition report answers "lines of what". It parses each discovered `.py` and `.pyi` file with the standard library
`ast` and `tokenize` modules and reports:

- line categories that add up to the physical line count, split by source, tests, and other files
- statements (`ast.stmt` nodes), code lines per statement, and continuation lines, which are size signals independent
  of formatter layout
- semantic tags that overlap the categories: `qt`, `logging`, and `data_shape`, each resolved through the file's own
  lexically scoped imports, plus a `compat` marker for identifiers that name themselves legacy, fallback, or compat code
- construct counts, and where test-file code lines sit: tests, fixtures, setup, module level, or helpers
- duplicated code lines and the largest duplicate blocks, found on exact token sequences so formatting and comments
  do not matter
- per-area totals
- the largest modules by code lines, and the largest classes and functions by span, with qualified names such as
  `src/pkg/module.py:Outer.method`

Qt/data-shape detector version 3 and logging detector version 4 use conservative lexical binding resolution.
Parameters, assignments, deletions, ambiguous imports, and declared global/nonlocal bindings
invalidate names throughout their scope; nested imports do not leak. Only direct signature
parameters bind arguments. Writes in definition defaults/decorators/bases affect the enclosing
scope; lambda-body writes stay local and shadow throughout that lambda. Comprehensions
resolve only the first iterable outside their complete set of local targets. On Python 3.12+,
explicit type parameters shadow aliases in their annotation and body scopes. Module/class
annotations without values preserve runtime bindings; function annotations still declare locals. Logger instance fields are shared only among direct undecorated methods
of their own class, using each method's first positional receiver (including positional-only
parameters) regardless of its spelling. Assignment, deletion, or augmented assignment to a
logger field's receiver or any ancestor attribute invalidates that nested logger identity,
including shared evidence from another direct method. Rebinding the receiver name by import,
definition, `except`/`match` capture, or `global`/`nonlocal` declaration does too. Unchanged sibling fields remain eligible.
These accuracy changes can increase or reduce counts;
baseline comparison warns about older detector versions. Test-placement detector version 4 applies the same
lexical rules to fixture decorators and test bases. Local unittest inheritance requires an unambiguous,
unmodified class name. A direct, unambiguous class-level `__test__ = False` opts a pytest class out of
test counting while preserving fixture placement.

Semantic resolution inventories lexical bindings separately from visiting expressions. Definition
headers and nested lambda defaults are resolved once in their owning environment, so doubling
nested-default syntax produces linear growth in resolver expression visits.

Duplicate extension compares overlap positions only within each token segment and expands nested
subgroups with an explicit stack. Duplicate-analysis traversal or memory exhaustion marks the report
incomplete and preserves any snapshot. Each project also has fixed whole-analysis ceilings of
1,000,000 cumulative metadata entries (blocks, occurrences, line intervals, and coverage memberships)
and 100,000,000 duplicate work units, including token words copied/hashed for anchor windows
and comparison/traversal work. Admission happens before expansion;
exhaustion exits 2 with an incomplete-analysis diagnostic and no report or snapshot. Exact-limit
analyses retain the same output.

It reuses discovery, excludes, source/test classification, `--config`, `--project`, `--format`, and `--no-color`.
`--limit N` sets the size of the largest-item lists (default 10). `--snapshot PATH` also writes the JSON report to a
file, and `--baseline PATH` compares with an earlier snapshot. The snapshot and each nested project report
must have the expected report type and current integer schema version.
For files, physical lines, and code lines, the sum of available kind counts cannot exceed the
corresponding report total when it is present.
A baseline that names a different analyzer is marked non-comparable, even when the analyzer
versions match. Older baselines may omit the analyzer name.
Snapshot publication uses the resolved destination approved during preflight and rechecks the target
file generation (device, inode, size, modification and change times) and the parent-directory identity
before staging and again before replacement. A changed target is refused, preserving existing
outputs, including when a snapshot symlink is retargeted during analysis or writing, when the file is
edited in place, or when an absent destination is created meanwhile. A same-size in-place rewrite
within one timestamp tick of the previous write is not detectable on filesystems with coarse timestamps.
Writers serialize verification and replacement under a persistent sibling `.NAME.lock` kernel lock.
The lock must be a single-link regular file, opened without following symlinks and rechecked after
waiting; do not remove it while writers may be active. A writer waits at most 10 seconds for the
lock; if another writer still holds it, the command exits 2 with "snapshot lock busy" and the
snapshot is unchanged, so it can simply be retried. A writer whose preflight generation has
already been replaced refuses publication. Snapshot locking requires POSIX `flock` and `O_NOFOLLOW`.
Snapshot bytes (including preserved mode) are fsynced before replacement, then the parent directory
is fsynced before success. A directory-sync failure exits 2 with "published; durability unconfirmed":
the new snapshot is visible and is not rolled back. Precommit failures, including short writes,
preserve the prior snapshot. If display output fails after successful publication, stderr reports the
published snapshot path and the command exits 2, also when stdout is a closed pipe.
Snapshot destinations that alias selected Python files, the loaded config, or the baseline are refused with exit
code 2, including symlink and hardlink aliases. A distinct snapshot inside the repository is allowed.
`--churn` adds Python lines added and removed per month on a configured branch's first-parent history.
The branch is resolved once to a commit SHA; every history command uses that SHA, also recorded
as `churn.commit` in JSON, while `churn.ref` retains the requested display label.
Malformed ref output or history, or more than 16 MiB of combined output from any churn Git command, skips optional
churn with a diagnostic, preserving source analysis and snapshot success policy.
Git launch failures also skip optional churn. The diagnostic distinguishes a missing executable
from other launch failures such as permission errors.
`[tool.slopscope.composition]` configures list sizes, the duplicate threshold, extra Qt modules, opt-in logging
patterns, compatibility marker words, and the churn branch and window. `--engine`, `--profile`, `--total-only`, and
`--top` cannot be combined with `--composition`. Files that cannot be read, decoded, or parsed are reported on stderr
and in the report, and make the command exit with code 1. Snapshots are published only after complete analysis;
a failure in any selected project preserves the previous snapshot (or leaves a new destination absent).
JSON output has its own `report_type: "composition"`
shape. See [Composition Report](docs/composition.md) for the category definitions, counting rules, JSON shape, and
known limits.

`--size-limits` holds oversized units at their current size. Functions and methods may span at most 150 lines,
classes 1,500, and test files may have at most 3,000 code lines, using the composition report's span and code-line
definitions. Units over a limit must be recorded in an allowlist (`size-limits.json` by default) keyed as
`path::Qualified.name`; they may shrink but not grow. The report lists new offenders, grown and shrunk allowlisted
units, stale entries, and entries outside the scan scope because of path filters, test-file classification,
or skipped source paths. It exits 0 by default.
With `--strict`, new or grown offenders cause exit code 1. `--seed-allowlist` writes the
first allowlist, and `--update-allowlist` lowers recorded sizes and drops stale entries in the
selected paths without ever adding or raising one. Entries outside the scan scope keep their recorded
sizes, including when discovery skips a source path because it is a symlink, a nonregular file, or a
tracked file outside a sparse checkout.
When a source fails analysis, its entries are excluded from stale reporting, including when
the filename contains `::`. Allowlist and composition baseline JSON reject duplicate object keys at every
nesting level, including duplicates with identical values. Refused inputs leave existing outputs unchanged.
Baseline reads request the opened file's size plus one byte, compare descriptor metadata before and after the read,
and verify that the byte count matches the descriptor's size. In-place changes and incomplete reads are refused
before comparison.
If the pathname is atomically replaced, the reader uses the file it already opened.
Baseline integer-decoder resource failures, including oversized integers in extension fields,
return exit code 2 with a bounded diagnostic and preserve prior snapshots.
Written allowlists and composition snapshots share their readers' 16 MiB UTF-8 byte ceilings,
including JSON formatting and the final newline. Exact-limit outputs are accepted. Overflow
returns exit code 2 before staging; any oversized allowlist in a multi-project batch preserves
all previous allowlists. Allowlist mutations also share a 128 MiB staging budget for all
serialized outputs and their previous recovery bytes. Exceeding it returns exit code 2
before any staging. Allowlist serialization stops as soon as the next JSON fragment exceeds
the file or remaining staging budget. Multi-project snapshots share one ceiling for the complete envelope.
Seed/update binds reads and writes to the locked allowlist target and refuses target or parent
changes. Lock entries are opened without following symlinks and must be single-link regular files;
identity is rechecked after acquiring the lock. Each mutation has one 10-second deadline to
acquire all locks and returns exit code 2 before planning if it expires, so a concurrent writer
fails instead of waiting when another seed/update holds a lock for longer; rerun it afterwards.
Multi-project publication rechecks every scanned project directory under the allowlist locks before
staging. A changed project directory aborts the entire batch. Publication stages all outputs first
and restores earlier writes on catchable replacement failures, including
`KeyboardInterrupt` and `SystemExit`.
A short write of an output or its recovery backup aborts staging before any target is replaced.
Publication, restoration, and cleanup check the identity of staged entries and leave substituted
entries in place. If a recovery backup was replaced, recovery writes the prior bytes to a fresh name.
The original interruption propagates after recovery; failed restoration retains a named recovery
backup reported in exception notes. Recovery names are directory-synced before replacement; each
replacement and restoration is directory-synced before recovery evidence is retired, and backup
retirement is synced too. Newly created parent names are synced. A post-replacement directory-sync
failure returns exit code 2 with "durability unconfirmed", leaves visible publication in place,
and retains named backups for manual recovery rather than claiming a durable rollback. Filesystems
that cannot sync directories cannot acknowledge mutation success. Process death can still leave a
partially published multi-project set.
See [Size Limits](docs/size-limits.md).

## Development

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy
```

The same commands are available through the `justfile` as `just test`, `just lint`, `just format-check`,
`just typecheck`, and `just check`. Use `just loc` to dogfood the local `slopscope` package with the Python engine
and Rich output from the development environment.

The GitHub Actions workflow (`.github/workflows/ci.yml`) only runs when started manually, so run the checks locally
before pushing. It runs the same four checks against the locked dependencies on Python 3.11 and 3.13. The workflow also builds the wheel and sdist, installs each into a separate environment without Rich, and
runs both published commands from a temporary directory against a synthetic Python fixture. It checks help
and Python-engine JSON counts without importing the checkout. The provenance and JSON checks also
run with Python optimization enabled, and a failed check names the artifact and check or command.
For each artifact, the smoke script allows up to 60 seconds to create the virtual environment,
300 seconds to install the distribution, and 30 seconds for each isolated import, help, or report
invocation. A timeout or nonzero exit identifies the artifact and stage and fails the smoke run.
The workflow has read-only repository permissions and uses no secrets.

Build the local package without publishing:

```bash
uv build
uv run python -m zipfile -l dist/slopscope-*.whl
uv run python -m tarfile -l dist/slopscope-*.tar.gz
uv run python scripts/smoke_distributions.py dist/*.whl dist/*.tar.gz
rm -rf dist
```

Publishing is intentionally not part of the normal development check. Confirm the target registry, credentials, and
final version before running a publish command.

## Project Status

This repository is in pre-release readiness. The completed slices are intentionally narrow: package metadata,
console scripts, `cloc` availability detection, language-summary and file-summary CSV parsing, fallback file
discovery, fallback language mapping, physical-line counting, internal aggregation for source/test, area, and
directory summaries, plain/Rich/JSON rendering for the default single-repository report, configuration loading for
that report, named profile execution for YAML totals and grouped top-N reports, configured multi-project workspace
reports, synthetic migration fixture coverage, release workflow documentation, and the first, structural slice of the
Python composition report. See:

- [Product Requirements](docs/product-requirements.md)
- [Documentation Index](docs/README.md)
- [Roadmap](docs/roadmap.md)
- [Tasks](docs/tasks.md)
- [Configuration](docs/configuration.md)
- [Composition Report](docs/composition.md)
- [Size Limits](docs/size-limits.md)
- [Migration Guide](docs/migration.md)
- [Release Workflow](docs/release.md)
- [Changelog](CHANGELOG.md)
