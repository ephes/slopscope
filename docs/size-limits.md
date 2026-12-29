# Size Limits

`slopscope --size-limits` holds oversized Python units at their current size. Functions, methods, and classes over a
limit must be recorded in an allowlist, where they may shrink but not grow; everything else must stay within its limit.
The check reuses the [composition report](composition.md) analyzer, so it needs no setup beyond a local checkout.
It also uses `[tool.slopscope.composition].max_source_bytes` (16 MiB by default). Source reads
validate discovery identities and refuse links below the root or nonregular replacements before
reading, using descriptor-relative no-follow and nonblocking OS APIs. After the read, the named
root, directories, and file must still match their admitted identities. If those APIs are unavailable
(for example on Windows, where size-limits is therefore unsupported), source analysis fails explicitly. An unreadable, changed, or oversized source prevents allowlist
seed/update publication; report mode lists failures and exits nonzero.

Git file discovery has a 30-second execution timeout plus bounded cleanup (up to 6 extra seconds on POSIX,
11 on Windows). A discovery timeout returns exit code 2 with the root path and no report, snapshot, or allowlist
write; partial output is discarded without filesystem fallback. Missing/nonzero Git retains filesystem fallback.
A successful nonempty Git listing without a final NUL also fails with exit code 2 and preserves outputs.
The separate limit of 100,000 distinct tracked paths applies before filtering and has the same failure behavior.
Windows process-tree termination is best-effort and untested. Filesystem traversal errors also return exit code 2 with a bounded path diagnostic,
preserving snapshots and allowlists. Deliberately excluded directories stay pruned.
See [README](../README.md) for discovery details.

Size measurement shares the composition whole-project source-byte budget: 128 MiB of raw
source bytes by default, configured as a positive `max_total_source_bytes` under
`[tool.slopscope.composition]`; it resets per project. Source bytes from failed files still
count, and since every retained function, class and test file takes source bytes, the units a
report keeps are bounded too. Size-limits builds no duplicate-detection token segments, so the
composition `max_total_tokens` and `max_total_anchors` budgets do not apply to it. Exact-limit
inputs keep the same spans and test-file code counts. Exhaustion stops with exit code 2, no
partial report, and no allowlist publication.
Missing tracked sources remain skipped, but permission or I/O failures during discovery stat
make analysis incomplete and preserve allowlists. Nonregular paths remain skipped.

```bash
slopscope --size-limits                    # report, exit 0
slopscope --size-limits --strict           # exit 1 when a unit is new over its limit or grew
slopscope --size-limits --seed-allowlist   # write the first allowlist from all current offenders
slopscope --size-limits --update-allowlist # lower recorded sizes, drop entries that are gone or fit
slopscope --size-limits --format json
slopscope --size-limits --project all
```

## Units And Limits

| Unit | Measured as | Default limit |
|---|---|---|
| Function or method | Span: physical lines from the first decorator to the end of the body | 150 |
| Class | Span, as above | 1500 |
| Test file | Code lines: physical lines that are not blank, comment, or docstring lines | 3000 |

Spans and code lines use the composition report's definitions, so the largest allowlist entries match its Largest
Functions and Largest Classes tables. Nested definitions count toward the units that enclose them and are also
checked on their own: a method's lines count toward its class, and a helper function inside a method is a unit too.
Size-limits uses structural classification and overload resolution and skips composition's semantic detectors.

Every discovered Python file is checked, including functions and classes in test files and tooling scripts. Discovery,
excludes, and include globs are the same as for the composition report.

A test file is any file that the composition report classifies as tests: a file below a configured `test_dirs` entry
(default `tests`), or a file named `test_*`, `*_test.py`, `*.test.*`, or `*.spec.*`. Support modules and `conftest.py`
inside a test directory are therefore test files too and get the test-file limit, while a helper module outside the
test directories is not a test file unless its name matches one of those patterns.

## Unit Keys

Allowlist keys identify units by path, relative to the analyzed project root:

- Functions and classes: `path::Qualified.name`, for example `src/pkg/views.py::Panel.refresh`. Nested functions and
  classes are dotted (`Outer.method.helper`). A definition inside an `if`, `try`, `with`, or loop block keeps the
  enclosing prefix, as if the block were not there.
- Functions whose decorator resolves through imports to `typing.overload` or `typing_extensions.overload`
  are skipped, so the implementation keeps its plain name. Qualified imports and aliases are supported.
  Comprehension iteration targets stay in their child scope and do not shadow a surrounding
  overload import; real surrounding assignments or deletions, including assignment expressions
  inside comprehensions, still invalidate it.
  Unrelated decorators named `overload`, decorator calls, and shadowed or ambiguous bindings count normally.
  Resolution is conservative within each scope: any assignment, deletion, parameter, or other rebinding of the
  imported name invalidates its exemption throughout that scope, regardless of statement order.
  Side effects from calls and rebinding from other scopes (including `global`/`nonlocal` assignments) are
  not propagated into the affected scope. Dynamic rebinding cannot be resolved statically.
- A name that repeats in the same file, such as a property getter and setter or two conditional definitions, gets
  `#2`, `#3`, and so on in source order: `Box.size`, `Box.size#2`. Size measurement uses the analyzer's
  source-ordered definition records directly and numbers repeats after excluding overload stubs.
- Test files: the path alone, for example `tests/test_views.py`.

For functions and classes, the final `::` separates the path from the qualified name, allowing
earlier occurrences of `::` in the path. Test-file keys are read as full paths.

Keys change when a unit is renamed or moved. When both paths are in scope, an oversized unit
can show up as new over its limit plus a stale entry for its old key. Moving the entry to the new
key in the allowlist, with its recorded size, resolves both.

## Allowlist

The allowlist is a JSON file with one object per kind, mapping keys to recorded sizes. slopscope writes it with
sorted keys and a trailing newline, so diffs stay small:

```json
{
  "classes": {
    "src/pkg/views.py::Panel": 1830
  },
  "functions": {
    "src/pkg/views.py::Panel.refresh": 212
  },
  "test_files": {
    "tests/test_views.py": 3410
  }
}
```

The default path is `size-limits.json` in the analyzed project root. Configure another path in
`[tool.slopscope.size_limits]` (relative to the project root, or absolute), or pass `--allowlist PATH` for one run.
Without an allowlist file, nothing is allowlisted. An invalid file (not JSON, unknown sections, sizes that are not
positive integers, duplicate object keys at any nesting level, decoder recursion exhaustion from deeply nested JSON, or integer-decoder resource limits) fails with a concise `slopscope:`
error and exit code 2 before any allowlist write. Duplicate keys are refused even when their values
agree, with a bounded key diagnostic and object member index. Existing allowlist bytes are preserved.
Allowlist inputs must be regular files (symlinks to regular files are supported), at most 16 MiB
(16,777,216 bytes). The reader checks the descriptor's type before creating a stream and closes
it on every exit. Special files such as named pipes are refused without waiting for a writer.
The read must return exactly the opened size, and the size, mtime, and ctime must remain unchanged
across the read. A length mismatch or a concurrent in-place edit stops loading, update planning,
and backup creation before any destination is replaced.
Seed/update output uses the same 16 MiB ceiling, measured on the complete serialized UTF-8
bytes including formatting and the final newline. Publication also has one 128 MiB
(134,217,728 bytes) staging budget across the mutation, counting both serialized outputs
and the exact previous bytes needed for recovery. Serialization checks both budgets before
appending each JSON fragment. Admission also checks the previous bytes needed for recovery
before staging. Exact-limit payloads and batches are accepted. Exceeding either ceiling
returns exit code 2 and preserves all prior allowlists (or their absence).
Stable lock files may remain as usual.

## Report

The report compares every measured unit with its limit and the allowlist, and lists these groups:

- **New over limit:** units over their limit that the allowlist does not contain.
- **Grown past allowlist:** allowlisted units now larger than their recorded size, with the delta.
- **Shrunk below allowlist:** allowlisted units now smaller than their recorded size but still over the limit.
  `--update-allowlist` records the smaller size.
- **Stale** lists allowlist entries in the selected paths whose unit is missing (gone, renamed, or moved)
  or now within its limit.
- **Out of scope** lists allowlist entries left unmeasured by path filters, the current test-file
  classification, or discovery skipping a linked, uninspectable, or nonregular source path or
  one that is not checked out.
  These entries have no current size and do not affect `--strict`.

The report exits 0. With `--strict` it exits 1 when the first or second group is not empty. Files that cannot be read
or parsed are listed as failures, their allowlist entries are neither checked nor reported as stale, and the command
exits 1.

## Updating And Seeding

- `--seed-allowlist` writes a new allowlist with every unit that is currently over its limit, at its current size. It
  refuses to overwrite an existing file. Seed from a full checkout: files outside a sparse checkout are not measured.
- `--update-allowlist` lowers recorded sizes to current sizes for units that shrank, and drops entries that are
  missing within the selected paths or now within the limit. Entries whose paths are excluded by
  `exclude_dirs`, the built-in exclusions, or `include_globs` keep their recorded sizes. Test-file
  entries also keep their sizes when the current configuration classifies their paths outside tests.
  For permanent reclassification, remove the old key from `test_files` manually. Function and class
  measurements continue under the same paths. Discovery skips source symlinks, linked ancestors,
  and paths occupied by nonregular files such as directories. The update keeps ceilings when discovery
  skips these paths and applies them again once the regular sources return. The same holds for
  tracked files that Git leaves out of a sparse checkout. Deleted in-scope files
  and removed definitions in successfully measured files still become stale. The update never adds
  an entry and never raises a recorded size, so growth and new offenders still show up
  afterwards. It needs an existing allowlist.
- Both refuse to run while files fail to parse, because unmeasured units would look missing.
- With `--project`, every selected project is measured and validated before any allowlist is written, so a refusal
  in one project leaves all of them unchanged. Seeding or updating is refused when two projects resolve to the same
  allowlist file.

Seed and update hold an OS lock from the allowlist read through planning and atomic publication.
Concurrent updates re-read the latest baseline before measuring, so a later update cannot restore a
larger size; concurrent seeds admit only the first publisher. Multi-project mutations acquire all
locks in sorted resolved-target order before planning any project. Writers share one 10-second
monotonic deadline across all lock acquisitions; each lock is still tried once after the
deadline passes. If a contended lock is not acquired in time, the command releases any locks
already acquired and returns exit code 2 before planning or staging. Writers do not queue
behind a long-running holder: because the holder keeps its locks through measurement, a
concurrent seed/update fails instead of waiting when that measurement takes longer than
10 seconds (for example on large repositories); rerun it after the other writer finishes.
Report mode remains read-only.
Locks use persistent sibling files named `.<allowlist-name>.lock`, created with mode 0600; do not
delete these files while mutations may be running. Mutations can create these files and their parent
directories even if planning later refuses the operation (for example, updating a missing allowlist).
Add `.size-limits.json.lock` to your project's `.gitignore` when using the default allowlist path. The OS releases a lock when its process exits,
including interruption. Lock acquisition failures return exit code 2. These advisory locks
coordinate slopscope mutations on filesystems supporting OS locks; manual writers must coordinate
separately.

Mutations bind the requested path to its resolved target and parent directory while acquiring
locks. Reads check the opened file descriptor against that admitted file. Publication rechecks
both the requested path's resolution and the target/parent identities immediately before each
replacement; a symlink retarget, ancestor replacement, or target replacement detected there is
refused with exit code 2. This is best-effort detection: the rename itself is path-based, so a
concurrent swap in the short window between the final check and the rename is not prevented.
Existing symlinks are supported and remain symlinks.

Multi-project seed/update prepares and fsyncs every output and recovery backup before replacing
any allowlist, then syncs each parent directory so recovery names are durable. Before staging any
output or backup, the command rechecks all scanned project directories under the allowlist locks.
If any configured path no longer selects its admitted directory, the whole batch exits with code 2
and leaves the allowlists unchanged. New parent directory names are synced too.
A short write aborts staging before the affected file is synced
and preserves all existing allowlists. Every replacement and restoration is directory-synced before
retiring recovery evidence; backup retirement is also synced before success. Directory-sync
support is required for successful mutation. A handled staging or replacement error returns exit code 2 with no report and
restores earlier replacements to their exact prior bytes and permissions (or removes newly
seeded files), while all locks remain held. If compensation fails, the diagnostic names each
failed restoration and its retained sibling `.<allowlist-name>.*.backup` file, or the newly
seeded file to remove. Preserve that backup and restore it manually after resolving the error
and coordinating with other writers. This is a handled-error guarantee, not a transaction
across process death or power loss; an uncatchable interruption may leave a partially published set.

Staged outputs and backups are tracked by the device and inode of their open file descriptors.
Publication, restoration, and cleanup compare the current staging entry directly, without following
symlinks. A missing or substituted stage refuses installation or restoration. Cleanup leaves
substituted names in place. If a substituted backup is needed for recovery, the command writes
the original bytes to a fresh sibling backup for manual restoration. These path-based checks are
best effort and leave a race window between verification and the filesystem operation.

If directory synchronization fails after replacement, the command reports "durability unconfirmed"
(exit code 2), leaves visible publication in place, and retains named old-byte backups (or identifies
new seeds to remove). A failed restoration sync retains a backup even if old bytes are visible again.
If backup retirement cannot be settled, recovery evidence is recreated and named in the diagnostic;
its durability may itself be unconfirmed. Coordinate with other writers before manual recovery.

If publication or compensation is interrupted (for example by Ctrl-C), the sibling `.backup` file
of every allowlist that was or may have been replaced and not yet restored is kept for manual recovery.

### Lock authority and interrupted publication

Mutation lock entries must be single-link regular files, opened with `O_NOFOLLOW` and checked
with `lstat` against the opened descriptor after lock acquisition. Symlinks, hardlinks, and
replacement while waiting are refused before analysis/publication. Platforms without
`O_NOFOLLOW` (including Windows) cannot mutate allowlists. Normal sibling locks remain on disk to serialize waiters.

Catchable failures during staged multi-project publication, including `KeyboardInterrupt` and
`SystemExit` immediately after a replacement, trigger reverse compensation, except during
directory-sync uncertainty, which retains publication and recovery evidence as described above. Prior bytes, modes,
or absence are restored under the existing identity checks before the original interruption
propagates. Recovery failures do not replace the primary failure: named backup paths are retained
in the diagnostic or exception notes for manual recovery. Compensation attempts continue for
other projects even if one recovery fails. Process death, power loss, and swaps racing the final
path-based rename remain outside this guarantee.


## Projects

With `--project NAME` or `--project all`, each configured project is checked on its own, against its own allowlist at
the configured path relative to that project's root. `--allowlist` cannot be combined with `--project`. Missing
optional projects are skipped as in the other reports.

## Configuration

```toml
[tool.slopscope.size_limits]
max_function_lines = 150
max_class_lines = 1500
max_test_file_code_lines = 3000
allowlist = "size-limits.json"
```

All fields are optional. Unknown fields and invalid values fail with a `slopscope:` error and exit code 2. `0.2.0a1`
and earlier reject this section as an unknown field; use `0.3.0a1` or later.

## JSON Shape

```json
{
  "report_type": "size_limits",
  "schema_version": 1,
  "path": ".",
  "action": "report",
  "limits": {"functions": 150, "classes": 1500, "test_files": 3000},
  "allowlist": {"path": "size-limits.json", "existed": true,
                "entries": {"functions": 1, "classes": 1, "test_files": 1}},
  "units": {"functions": 420, "classes": 60, "test_files": 25},
  "check_failed": true,
  "over_limit": [{"kind": "functions", "key": "src/pkg/io.py::load", "size": 171, "limit": 150,
                  "recorded": null, "delta": null, "reason": null}],
  "grown": [],
  "shrunk": [],
  "stale": [{"kind": "functions", "key": "src/pkg/old.py::parse", "size": null, "limit": 150,
             "recorded": 190, "delta": null, "reason": "missing"}],
  "out_of_scope": [],
  "seeded": [],
  "lowered": [],
  "dropped": [],
  "failures": []
}
```

- `action` is `report`, `seed`, or `update`. `seeded`, `lowered`, and `dropped` list what the action changed.
- `units` counts every measured unit, not only offenders. `allowlist.entries` counts entries after the action.
- `reason` is `missing` or `within limit` for stale and dropped entries.
- `out_of_scope` entries have `null` for `size` and `delta`. The `reason` is `null` for path-filter
  exclusions. Otherwise it is `source path is linked or uninspectable`,
  `source path is not a regular file`, `source path is not checked out` (sparse checkout), or
  `not classified as tests`.
- With `--project`, the top level has `report_type: "size_limits_projects"`, `schema_version`, a `projects` array
  whose items contain `name`, `path`, and a full `report` object, and `skipped_projects`.

Allowlist writes use a flushed and fsynced sibling temporary file before atomic replacement.
Handled write failures preserve the previous baseline or report retained recovery evidence
as described above, and remove disposable temporary files. Existing file
permissions are preserved, and symlinks continue to point at the updated target. New allowlists use
mode 0600 to keep temporary and final contents private by default; use chmod if other local users
need access. Cleanup is best effort if the filesystem also refuses temporary-file deletion.

## Rendering checks

Plain and Rich reports preserve printable unit paths and diagnostics, including bracketed filenames.
Nonprinting characters are shown as visible escapes (`\n`, `\r`, `\t`, `\xHH`, `\uHHHH`,
`\UHHHHHHHH`) so labels cannot execute terminal controls or insert report rows. JSON, stored
allowlist keys, and filesystem identities keep the original characters.
Rich uses explicit table styles rather than interpreting labels as markup. Without Rich, output
falls back to plain text.

`tests/test_size_limits_render.py` checks all seven entry groups in JSON and the report/seed/update
human tables, with distinct recorded/current sizes, signed deltas, missing sizes and reasons, and
failure-only reports. Run it with `uv run --extra rich pytest tests/test_size_limits_render.py`
to exercise actual Rich rendering as well as plain text and JSON.
