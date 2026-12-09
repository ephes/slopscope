"""Configuration loading and validation for slopscope."""

from __future__ import annotations

import os
import stat
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from slopscope import classify

ALL_PROJECTS = "all"

MAX_CONFIG_BYTES = 1024 * 1024


class ConfigError(Exception):
    """User-facing configuration error."""


@dataclass(frozen=True)
class ProjectConfig:
    """A named project configured under ``tool.slopscope.projects``."""

    name: str
    path: Path
    optional: bool = False


@dataclass(frozen=True)
class ProfileConfig:
    """A named profile configured under ``tool.slopscope.profiles``."""

    name: str
    include_languages: tuple[str, ...] = ()
    exclude_languages: tuple[str, ...] = ()
    include_globs: tuple[str, ...] = ()
    physical_lines: bool = False
    group_by: str | None = None
    top: int | None = None


@dataclass(frozen=True)
class CompositionConfig:
    """Validated ``[tool.slopscope.composition]`` settings; ``None`` means built-in default."""

    limit: int | None = None
    min_duplicate_tokens: int | None = None
    max_source_bytes: int | None = None
    max_total_source_bytes: int | None = None
    max_total_tokens: int | None = None
    max_total_anchors: int | None = None
    qt_modules: tuple[str, ...] = ()
    logging_patterns: tuple[str, ...] = ()
    compat_markers: tuple[str, ...] | None = None
    churn_branch: str | None = None
    churn_months: int | None = None
    max_source_tokens: int | None = None


@dataclass(frozen=True)
class SizeLimitsConfig:
    """Validated ``[tool.slopscope.size_limits]`` settings; ``None`` means built-in default."""

    max_function_lines: int | None = None
    max_class_lines: int | None = None
    max_test_file_code_lines: int | None = None
    allowlist: str | None = None


@dataclass(frozen=True)
class SlopscopeConfig:
    """Validated ``[tool.slopscope]`` configuration."""

    exclude_languages: tuple[str, ...] = ()
    include_languages: tuple[str, ...] = ()
    exclude_dirs: tuple[str, ...] = ()
    include_globs: tuple[str, ...] = ()
    source_dirs: tuple[str, ...] = classify.DEFAULT_SOURCE_DIRS
    test_dirs: tuple[str, ...] = classify.DEFAULT_TEST_DIRS
    areas: tuple[str, ...] = classify.DEFAULT_NAMED_AREAS
    nested_bucket_dirs: tuple[str, ...] = classify.DEFAULT_NESTED_BUCKET_DIRS
    projects: tuple[ProjectConfig, ...] = ()
    profiles: tuple[ProfileConfig, ...] = ()
    composition: CompositionConfig = CompositionConfig()
    size_limits: SizeLimitsConfig = SizeLimitsConfig()


_STRING_LIST_FIELDS = {
    "exclude_languages",
    "include_languages",
    "exclude_dirs",
    "include_globs",
    "source_dirs",
    "test_dirs",
    "areas",
    "nested_bucket_dirs",
}
_TOP_LEVEL_FIELDS = _STRING_LIST_FIELDS | {"projects", "profiles", "composition", "size_limits"}
_SIZE_LIMITS_FIELDS = {
    "max_function_lines",
    "max_class_lines",
    "max_test_file_code_lines",
    "allowlist",
}
_COMPOSITION_FIELDS = {
    "limit",
    "max_source_bytes",
    "max_total_source_bytes",
    "max_source_tokens",
    "max_total_tokens",
    "max_total_anchors",
    "min_duplicate_tokens",
    "qt_modules",
    "logging_patterns",
    "compat_markers",
    "churn_branch",
    "churn_months",
}
_PROFILE_FIELDS = {
    "name",
    "include_languages",
    "exclude_languages",
    "include_globs",
    "physical_lines",
    "group_by",
    "top",
}


def find_default_config_path(repository_path: Path | str) -> Path | None:
    """Return the default ``pyproject.toml`` path when it exists."""

    candidate = Path(repository_path) / "pyproject.toml"
    # Any existing entry is loaded, so a special file is refused rather than skipped.
    if candidate.exists():
        return candidate
    return None


def load_config(path: Path | str | None) -> SlopscopeConfig:
    """Load configuration from a pyproject path, or return defaults for ``None``."""

    if path is None:
        return SlopscopeConfig()
    return load_config_from_pyproject(Path(path))


def load_config_from_pyproject(path: Path | str) -> SlopscopeConfig:
    """Load and validate ``[tool.slopscope]`` from a pyproject-style TOML file."""

    config_path = Path(path)
    try:
        # Refuse special files by path metadata before opening: opening a device can have
        # side effects even with O_NONBLOCK. Concurrent replacement of the path between
        # stat and open is out of scope (no portable atomic check exists); the descriptor
        # check below only ensures that what is read is a regular file.
        if not stat.S_ISREG(os.stat(config_path).st_mode):
            raise ConfigError(f"configuration file {config_path} must be a regular file")
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        descriptor = os.open(config_path, flags)
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                raise ConfigError(f"configuration file {config_path} must be a regular file")
            if info.st_size > MAX_CONFIG_BYTES:
                raise ConfigError(
                    f"configuration file {config_path} exceeds {MAX_CONFIG_BYTES} bytes"
                )
            # The descriptor is closed only in the finally block below.
            with os.fdopen(descriptor, "rb", closefd=False) as handle:
                # The file may grow after fstat; bound the actual read as well.
                content = handle.read(MAX_CONFIG_BYTES + 1)
            if len(content) > MAX_CONFIG_BYTES:
                raise ConfigError(
                    f"configuration file {config_path} exceeds {MAX_CONFIG_BYTES} bytes"
                )
        finally:
            os.close(descriptor)
        data = tomllib.loads(content.decode("utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"configuration file not found: {config_path}") from exc
    except OSError as exc:
        raise ConfigError(f"could not read configuration file {config_path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"configuration file {config_path} must be UTF-8") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {config_path}: {exc}") from exc
    except RecursionError as exc:
        raise ConfigError(f"configuration file {config_path}: TOML nesting is too deep") from exc

    tool = data.get("tool", {})
    if not isinstance(tool, dict):
        raise ConfigError("[tool] must be a table")

    slopscope_data = tool.get("slopscope")
    if slopscope_data is None:
        return SlopscopeConfig()
    if not isinstance(slopscope_data, dict):
        raise ConfigError("[tool.slopscope] must be a table")

    return parse_config_mapping(slopscope_data, config_path=config_path)


def parse_config_mapping(
    data: Mapping[str, object],
    *,
    config_path: Path | None = None,
) -> SlopscopeConfig:
    """Validate a ``[tool.slopscope]`` mapping."""

    unknown = sorted(set(data) - _TOP_LEVEL_FIELDS)
    if unknown:
        raise ConfigError(f"unknown [tool.slopscope] field: {unknown[0]}")

    include_languages = _string_tuple(data, "include_languages", default=())
    exclude_languages = _string_tuple(data, "exclude_languages", default=())
    _validate_language_filters(include_languages, exclude_languages, context="[tool.slopscope]")

    return SlopscopeConfig(
        exclude_languages=exclude_languages,
        include_languages=include_languages,
        exclude_dirs=_string_tuple(data, "exclude_dirs", default=()),
        include_globs=_string_tuple(data, "include_globs", default=()),
        source_dirs=_string_tuple(
            data,
            "source_dirs",
            default=classify.DEFAULT_SOURCE_DIRS,
        ),
        test_dirs=_string_tuple(data, "test_dirs", default=classify.DEFAULT_TEST_DIRS),
        areas=_string_tuple(data, "areas", default=classify.DEFAULT_NAMED_AREAS),
        nested_bucket_dirs=_string_tuple(
            data,
            "nested_bucket_dirs",
            default=classify.DEFAULT_NESTED_BUCKET_DIRS,
        ),
        projects=_projects_tuple(data, config_path=config_path),
        profiles=_profiles_tuple(data),
        composition=_composition_config(data),
        size_limits=_size_limits_config(data),
    )


def _size_limits_config(data: Mapping[str, object]) -> SizeLimitsConfig:
    value = data.get("size_limits")
    if value is None:
        return SizeLimitsConfig()
    if not isinstance(value, dict):
        raise ConfigError("size_limits must be a table")
    unknown = sorted(set(value) - _SIZE_LIMITS_FIELDS)
    if unknown:
        raise ConfigError(f"unknown [tool.slopscope.size_limits] field: {unknown[0]}")
    context = "size_limits"
    return SizeLimitsConfig(
        max_function_lines=_optional_positive_int(value, "max_function_lines", context=context),
        max_class_lines=_optional_positive_int(value, "max_class_lines", context=context),
        max_test_file_code_lines=_optional_positive_int(
            value, "max_test_file_code_lines", context=context
        ),
        allowlist=_optional_string(value, "allowlist", context=context),
    )


def _composition_config(data: Mapping[str, object]) -> CompositionConfig:
    value = data.get("composition")
    if value is None:
        return CompositionConfig()
    if not isinstance(value, dict):
        raise ConfigError("composition must be a table")
    unknown = sorted(set(value) - _COMPOSITION_FIELDS)
    if unknown:
        raise ConfigError(f"unknown [tool.slopscope.composition] field: {unknown[0]}")

    context = "composition"
    compat_markers = (
        _string_tuple(value, "compat_markers", default=()) if "compat_markers" in value else None
    )
    return CompositionConfig(
        limit=_optional_positive_int(value, "limit", context=context),
        max_source_bytes=_optional_positive_int(value, "max_source_bytes", context=context),
        max_total_source_bytes=_optional_positive_int(
            value, "max_total_source_bytes", context=context
        ),
        max_source_tokens=_optional_positive_int(value, "max_source_tokens", context=context),
        max_total_tokens=_optional_positive_int(value, "max_total_tokens", context=context),
        max_total_anchors=_optional_positive_int(value, "max_total_anchors", context=context),
        min_duplicate_tokens=_optional_positive_int(value, "min_duplicate_tokens", context=context),
        qt_modules=_string_tuple(value, "qt_modules", default=()),
        logging_patterns=_string_tuple(value, "logging_patterns", default=()),
        compat_markers=compat_markers,
        churn_branch=_optional_string(value, "churn_branch", context=context),
        churn_months=_churn_months(value),
    )


_MAX_CHURN_MONTHS = 1200


def _churn_months(data: Mapping[str, object]) -> int | None:
    months = _optional_positive_int(data, "churn_months", context="composition")
    if months is not None and months > _MAX_CHURN_MONTHS:
        raise ConfigError(f"composition.churn_months must be at most {_MAX_CHURN_MONTHS}")
    return months


def _string_tuple(
    data: Mapping[str, object],
    field: str,
    *,
    default: tuple[str, ...],
) -> tuple[str, ...]:
    if field not in data:
        return default

    value = data[field]
    if not isinstance(value, list):
        raise ConfigError(f"{field} must be an array of strings")

    values: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item:
            raise ConfigError(f"{field}[{index}] must be a non-empty string")
        values.append(item)
    return tuple(values)


def _projects_tuple(
    data: Mapping[str, object],
    *,
    config_path: Path | None,
) -> tuple[ProjectConfig, ...]:
    value = data.get("projects", [])
    if not isinstance(value, list):
        raise ConfigError("projects must be an array of tables")

    projects: list[ProjectConfig] = []
    names: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise ConfigError(f"projects[{index}] must be a table")
        project = _parse_project(item, index=index, config_path=config_path)
        if project.name in names:
            raise ConfigError(f"duplicate project name: {project.name}")
        names.add(project.name)
        projects.append(project)
    return tuple(projects)


def _parse_project(
    data: Mapping[str, object],
    *,
    index: int,
    config_path: Path | None,
) -> ProjectConfig:
    unknown = sorted(set(data) - {"name", "path", "optional"})
    if unknown:
        raise ConfigError(f"unknown projects[{index}] field: {unknown[0]}")

    name = _required_string(data, "name", context=f"projects[{index}]")
    if name == ALL_PROJECTS:
        raise ConfigError(
            f"projects[{index}]: project name {name!r} is reserved for --project all; "
            "rename this project and update any commands that select it"
        )
    path_value = _required_string(data, "path", context=f"projects[{index}]")
    optional = _bool_value(data, "optional", default=False, context=f"projects[{index}]")
    return ProjectConfig(
        name=name,
        path=_configured_project_path(path_value, config_path=config_path),
        optional=optional,
    )


def _profiles_tuple(data: Mapping[str, object]) -> tuple[ProfileConfig, ...]:
    value = data.get("profiles", [])
    if not isinstance(value, list):
        raise ConfigError("profiles must be an array of tables")

    profiles: list[ProfileConfig] = []
    names: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise ConfigError(f"profiles[{index}] must be a table")
        profile = _parse_profile(item, index=index)
        if profile.name in names:
            raise ConfigError(f"duplicate profile name: {profile.name}")
        names.add(profile.name)
        profiles.append(profile)
    return tuple(profiles)


def _parse_profile(data: Mapping[str, object], *, index: int) -> ProfileConfig:
    unknown = sorted(set(data) - _PROFILE_FIELDS)
    if unknown:
        raise ConfigError(f"unknown profiles[{index}] field: {unknown[0]}")

    context = f"profiles[{index}]"
    include_languages = _string_tuple(data, "include_languages", default=())
    exclude_languages = _string_tuple(data, "exclude_languages", default=())
    _validate_language_filters(include_languages, exclude_languages, context=context)

    return ProfileConfig(
        name=_required_string(data, "name", context=context),
        include_languages=include_languages,
        exclude_languages=exclude_languages,
        include_globs=_string_tuple(data, "include_globs", default=()),
        physical_lines=_bool_value(data, "physical_lines", default=False, context=context),
        group_by=_optional_string(data, "group_by", context=context),
        top=_optional_positive_int(data, "top", context=context),
    )


def _required_string(data: Mapping[str, object], field: str, *, context: str) -> str:
    value = data.get(field)
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{context}.{field} must be a non-empty string")
    return value


def _optional_string(data: Mapping[str, object], field: str, *, context: str) -> str | None:
    value = data.get(field)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{context}.{field} must be a non-empty string")
    return value


def _bool_value(
    data: Mapping[str, object],
    field: str,
    *,
    default: bool,
    context: str,
) -> bool:
    value = data.get(field, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{context}.{field} must be a boolean")
    return value


def _optional_positive_int(
    data: Mapping[str, object],
    field: str,
    *,
    context: str,
) -> int | None:
    value = data.get(field)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ConfigError(f"{context}.{field} must be a positive integer")
    return value


def _validate_language_filters(
    include_languages: tuple[str, ...],
    exclude_languages: tuple[str, ...],
    *,
    context: str,
) -> None:
    conflicts = sorted(set(include_languages) & set(exclude_languages))
    if conflicts:
        raise ConfigError(f"{context} cannot include and exclude the same language: {conflicts[0]}")


def _configured_project_path(value: str, *, config_path: Path | None) -> Path:
    path = Path(value)
    if path.is_absolute() or config_path is None:
        return path
    return config_path.parent.absolute() / path
