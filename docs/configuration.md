# Configuration

`slopscope` works without configuration for standard Python repositories. Repositories with generated artifacts,
non-standard source or test layouts, multiple projects, or special line-count profiles can configure behavior in
`pyproject.toml`.

The current implementation loads `[tool.slopscope]` for the default single-repository report, executes configured
named profiles, and executes configured projects for multi-project workspace reports.

## No Configuration

Standard Python repositories should not need a `[tool.slopscope]` block. The default behavior should:

- ignore common generated paths such as `.git`, `.venv`, `node_modules`, `build`, and `dist`
- treat `src/` as source
- treat `tests/` and common test filename patterns as tests
- classify docs, examples, specs, scripts, and root tooling into useful default areas

If the inspected path has no `pyproject.toml`, or if `pyproject.toml` has no `[tool.slopscope]` table, these defaults
are used without an error.

## Loading Configuration

By default, `slopscope` looks for `pyproject.toml` in the inspected path:

```bash
slopscope path/to/repository
```

Use `--config PATH` to load a specific TOML file:

```bash
slopscope --config path/to/pyproject.toml path/to/repository
```

Configuration files must be UTF-8, including automatically discovered `pyproject.toml` files.
Invalid encoding fails with a filename diagnostic and exit code 2, without a report or file contents.

Loaded configuration must be a regular file of at most 1 MiB (1,048,576 bytes), including unrelated
`pyproject.toml` sections. Special files such as named pipes and devices are refused from path
metadata before they are opened, and the opened descriptor must also be a regular file before the
bounded read. Replacing the path while slopscope runs is out of scope: such a replacement is opened
(without waiting for a writer where nonblocking opens are supported), and only reading from a
special file is prevented. Symlinks to
regular files remain supported. Oversized and special-file inputs fail with exit code 2 before
analysis, without a report, snapshot, or allowlist write. This includes a discovered `pyproject.toml`
that exists but is not a regular file: it is refused, not skipped as missing.
TOML nesting that exhausts the decoder's recursion depth is also invalid configuration: it returns
a concise filename diagnostic and exit code 2 before analysis or output writes, without a traceback
or changing the process recursion limit. Shallow arrays and inline tables remain supported.

When `--config` is supplied, the file must exist and must contain valid TOML. Invalid TOML, unknown fields, invalid
field types, duplicate project or profile names, and conflicting language filters fail with a `slopscope:` error on
stderr and exit code 2.

## Basic Configuration

```toml
[tool.slopscope]
exclude_languages = ["JSON", "Markdown"]
exclude_dirs = [".git", ".venv", "node_modules", "build", "dist"]
source_dirs = ["src"]
test_dirs = ["tests"]
areas = ["src", "tests", "docs", "examples", "specs", "scripts", "tooling"]
nested_bucket_dirs = ["packages"]
```

Supported top-level fields in this phase:

- `include_languages`: array of language names to keep
- `exclude_languages`: array of language names to remove
- `exclude_dirs`: array of directory names or relative path prefixes to exclude
- `include_globs`: array of relative path globs for file selection in both engines. A `**` segment spans zero or
  more directories, so `src/**/*.py` selects `src/app.py` as well as `src/pkg/app.py`. A
  relative pattern can match below any directory: this one also selects `examples/src/app.py`
- `source_dirs`: array of source directory paths
- `test_dirs`: array of test directory paths matched against parent directory components. Test filename patterns
  such as `test_*.py` still apply independently.
- `areas`: array of named area directory paths
- `nested_bucket_dirs`: array of directory paths whose next child should become a bucket

If both `include_languages` and `exclude_languages` are configured, a language may not appear in both lists.
`include_languages` limits rows first, then `exclude_languages` removes rows from the remaining set.

Directory reports keep the repository-relative prefix of each matched test directory and include its next
subdirectory when present. For example, `packages/app/tests/unit` and `packages/lib/tests/unit` have separate totals.

## Multi-Project Workspace

```toml
[tool.slopscope]
exclude_languages = ["JSON", "Markdown"]

[[tool.slopscope.projects]]
name = "frontend"
path = "."

[[tool.slopscope.projects]]
name = "backend"
path = "../backend"
optional = true
```

Available commands:

```bash
slopscope --project all
slopscope --project frontend
slopscope --project backend
slopscope --project frontend --project backend
```

Relative project paths are interpreted from the configuration file’s directory. Reports and diagnostics
retain the configured path, including symlink aliases. `--project all` runs configured projects in config
order. Repeated `--project NAME` selections also render in config order, and duplicate explicit selections are a
usage error. `--project all` cannot be mixed with named project selections. The name `all` is reserved.
Rename any project called `all` and update commands that select it.

Top-level filters and classification fields apply to every selected project. Project-specific overrides are not
implemented yet.

Required project paths must exist. Missing required projects fail with a `slopscope:` error and a non-zero exit.
Missing optional projects are skipped with a concise stderr notice and appear in JSON output under
`skipped_projects`. If all selected projects are optional and missing, `slopscope` still renders a successful
multi-project report with no project rows and the skipped project list.
Permission and I/O failures, non-directory components, and dangling project symlinks exit with code 2,
including for optional projects. A symlink to an existing directory is accepted.

`--project` cannot be combined with `--profile` in the current implementation.

## YAML Total Profile

```toml
[[tool.slopscope.profiles]]
name = "yaml"
include_languages = ["YAML"]
include_globs = ["*.yml", "*.yaml"]
physical_lines = true
```

Expected command:

```bash
slopscope --profile yaml --total-only
```

This command prints one integer plus a newline, with no headings or engine metadata. Use `physical_lines = true` when
compatibility with `wc -l`-style YAML recipes matters. Physical-line profiles use Python fallback discovery and
physical-line counting even if `--engine cloc` is selected.

With `physical_lines = false`, profiles use normal engine semantics: `--engine cloc` and available `--engine auto`
use `cloc` code counts from file-level rows, while `--engine python` or unavailable `cloc` in `auto` mode use Python
physical-line rows.

Cloc receives the selected root as one absolute argv operand, so names beginning with `--`,
spaces, and newlines stay paths. Grouping uses root-relative file identities for `.` and nested
relative roots as well as absolute roots; a child sharing the root basename is retained.

Supported profile fields are `name`, `include_languages`, `exclude_languages`, `include_globs`, `physical_lines`,
`group_by`, and `top`.

## Grouped Report Profile

```toml
[[tool.slopscope.profiles]]
name = "roles"
include_languages = ["YAML"]
group_by = "roles/*"
top = 20
```

Expected command:

```bash
slopscope --profile roles
slopscope --profile roles --top 10
```

The selected profile's effective include/exclude language filters must not overlap after inheritance.
Policy is checked before engine selection, Git/cloc execution, or file counting, even in an empty
repository. Errors name the selected profile. Each non-empty profile filter replaces only its
matching top-level filter; empty fields inherit as before.

`group_by` must be a relative slash-separated path with exactly one `*` segment and literal
surrounding segments. Empty, `.` or `..` segments, absolute paths, and other glob syntax (`?`,
`[]`, or partial/repeated wildcards) are refused before counting. Literal suffixes such as
`roles/*/tasks` are supported. A grouped report prepares its match pattern once before counting
and reuses it for every file.

Grouped reports support plain, Rich, and JSON output. Rich remains optional and falls back to plain output when Rich
is unavailable or disabled. A pattern such as `roles/*` groups matching files by `roles/<name>`. Files that do not
match the group pattern are ignored for grouped rows and grouped totals. Rows are sorted by code descending, files
descending, then name.

The configured `top` value limits rendered rows. `--top N` overrides the configured value. `--total-only` with a
grouped profile prints the total across all matched grouped rows, not only the visible top-N rows.

Example JSON output:

```json
{
  "engine": "python",
  "path": ".",
  "profile": "roles",
  "group_by": "roles/*",
  "top": 20,
  "total": 123,
  "physical_lines": false,
  "rows": [{"name": "roles/web", "files": 2, "code": 80}]
}
```

## Generated Artifact Excludes

Desktop, frontend, or documentation-heavy repositories often need path-specific excludes:

```toml
[tool.slopscope]
exclude_dirs = [
  ".git",
  ".venv",
  "node_modules",
  "build",
  "dist",
  "docs/_build",
  "htmlcov",
  "shells/electron/dist",
  "shells/electron/node_modules",
  "shells/tauri/src-tauri/target",
]
```

## Composition Report

`slopscope --composition` uses the same top-level configuration: `exclude_dirs` and `include_globs` shape discovery;
`source_dirs`, `test_dirs`, and `areas` shape the source/test and area breakdowns; `projects` work with `--project`.
`include_languages`, `exclude_languages`, and `profiles` do not apply, because the report is Python-only and cannot be
combined with `--profile`.

The composition report also has its own optional section:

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

See [Composition Report](composition.md#configuration) for what each field does. `0.1.0a1` rejects this section as an
unknown field. `0.3.0a1` and earlier reject the `max_source_bytes`, `max_total_source_bytes`,
`max_total_tokens`, and `max_total_anchors` keys; use `0.4.0a1` or later when setting them.
`max_source_tokens` (default 250000, composition only) is new after `0.4.0a2`; earlier releases reject it as an
unknown key.

## Size Limits

`slopscope --size-limits` reads its limits and allowlist path from an optional section:

```toml
[tool.slopscope.size_limits]
max_function_lines = 150
max_class_lines = 1500
max_test_file_code_lines = 3000
allowlist = "size-limits.json"
```

The allowlist path is relative to the analyzed project root, or to each configured project's root with `--project`.
Size-limits also uses `max_source_bytes` and `max_total_source_bytes` from
`[tool.slopscope.composition]`. Cumulative budgets reset per project;
exhaustion returns exit code 2 without a partial report or allowlist write.
See [Size Limits](size-limits.md). `0.2.0a1` and earlier reject this section as an unknown field;
use `0.3.0a1` or later.

## Notes

- Relative project paths are interpreted from the configuration file’s directory. Reports and diagnostics
retain the configured path, including symlink aliases.
- The positional path remains the repository inspected by the default single-repository report and the location used
  for default config discovery when `--config` is not supplied. Configured projects are selected only when
  `--project` is supplied.
- Language filtering is applied to parsed `cloc` rows and to fallback file mappings. For profiles, non-empty profile
  language filters replace top-level language filters. If a profile leaves a language filter empty, the matching
  top-level filter is used.
- `exclude_dirs` augments fallback default excludes. For `cloc`, configured `exclude_dirs` are applied to parsed
  file rows and language totals are recomputed from the filtered file rows. Top-level `exclude_dirs` always apply to
  profiles.
  The filesystem fallback prepares the exclusion patterns once per walk. It prunes directories by matching
  contiguous relative path components and skips files whose names exactly match an exclusion entry.
- For the default report, `include_globs` selects relative paths in both engines. Cloc paths are normalized
  relative to the repository root before matching; language totals are rebuilt from selected file rows.
  Cloc keeps code-line counts while Python keeps physical-line counts. For profiles, non-empty profile
  `include_globs` replace top-level include globs, and profile include globs also filter parsed `cloc` file rows
  by relative path.
