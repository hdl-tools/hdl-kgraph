"""``hdl-kgraph.toml`` configuration (M2).

The config file lives at the build root (or any parent — :func:`find_config`
walks up git-style, like the database). Precedence is CLI > config > defaults
for scalars; repeatable inputs (defines, incdirs, filelists, excludes) are
additive, with CLI entries appended last so they win define-name conflicts.
Filelist-provided ``+define+``/``+incdir+`` rank below both — they are build
inputs, not user overrides.

Schema::

    [build]
    sources   = ["rtl/**/*.sv"]      # source globs (default: whole root)
    filelists = ["sim/tb.f"]
    defines   = ["SYNTHESIS", "WIDTH=8"]
    incdirs   = ["include"]
    top       = ["soc_top"]          # carried for later milestones
    exclude   = ["vendor/*"]
    max_file_size_kb = 1024

    [vhdl.libraries]                 # VHDL library name -> source directory
    work = "src/vhdl"                # (M3; CLI --lib NAME=PATH wins per name)

    [cdc]                            # nets tied like SDC set_case_analysis (#237)
    static = ["u_dft/scan_mode_o"]   # get_nets patterns: a/b/leaf (or a.b.leaf),
                                     # globs; an ambiguous bare name only on a top
    same_clock = [["clk_i", "u_pll/core_clk"]]  # clock nets of one domain (#248):
                                     # groups of the same patterns
    async_groups = "synchronized"    # SDC clock groups / clock-to-clock false
                                     # paths suppress synchronized crossings
                                     # only; "all" suppresses every one (#276)
    reset_reads = "cdc"              # a net read only as a process's async
                                     # reset: "cdc" lists it in CDC and RDC,
                                     # "rdc" in the RDC view only (#820)
    quasi_static = ["u_cfg/mode_q"]  # registers stable while another clock reads
                                     # them: not tied; their own unsynchronized
                                     # crossings are listed apart (#827)
    clock_cells = [{ cell = "ICG_*", clock_in = "CK", clock_out = "Q" }]
                                     # bodiless library cells that pass a
                                     # clock from one pin to another (#819)

    [rdc]
    implies = [["rst_a_n", "rst_b_n"]]  # asserting the first reset always
                                     # asserts the second (#823): a data path
                                     # from a flop under it to one under the
                                     # second is no reset-domain crossing

    [[lint.waivers]]                 # acknowledge a known lint finding
    check  = "unread-signal"         # required; exact check name
    name   = "soc_top.dbg_*"         # glob on the finding name
    module = "fifo_*"                # glob on the owning module/entity
    file   = "rtl/vendor/*.sv"       # glob on the root-relative path
    line   = 42                      # exact line
    reason = "vendor IP"             # required; the reviewable justification

Relative paths resolve against the config file's own directory, so a config
at the repo root keeps working from any subdirectory. Waiver ``file``
patterns are the exception: like ``exclude``, they match the database's
root-relative POSIX paths as-is.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib  # type: ignore[no-redef]

from hdl_kgraph.names import vhdl_name

CONFIG_FILENAME = "hdl-kgraph.toml"

_BUILD_KEYS = frozenset(
    {
        "sources",
        "filelists",
        "defines",
        "incdirs",
        "auto_incdirs",
        "top",
        "exclude",
        "max_file_size_kb",
        "enrich",
    }
)

_LINT_KEYS = frozenset({"waivers"})

_CDC_KEYS = frozenset(
    {"static", "same_clock", "async_groups", "reset_reads", "quasi_static", "clock_cells"}
)
_CLOCK_CELL_KEYS = ("cell", "clock_in", "clock_out")

_RDC_KEYS = frozenset({"implies"})

_SDC_KEYS = frozenset({"hierarchy_separator"})
#: Default ``[sdc] hierarchy_separator`` (#373).
DEFAULT_HIERARCHY_SEPARATOR = "/"

#: ``[cdc] async_groups`` values (#276). ``"synchronized"`` (the default): an
#: SDC domain-level declaration (``set_clock_groups``, a clock-to-clock
#: ``set_false_path``) suppresses only the crossings it covers that have a
#: recognized synchronizer; an unsynchronized one stays listed, flagged
#: ``declared_async``. ``"all"``: it suppresses every one (before #276).
ASYNC_GROUPS_MODES = ("synchronized", "all")
DEFAULT_ASYNC_GROUPS = "synchronized"

#: ``[cdc] reset_reads`` values (#820): where a net read only as a process's
#: asynchronous reset test is reported. ``"cdc"`` (the default): as a CDC
#: crossing too, as before. ``"rdc"``: in the reset-domain crossing view only.
RESET_READS_MODES = ("cdc", "rdc")
DEFAULT_RESET_READS = "cdc"

_WAIVER_KEYS = frozenset({"check", "name", "module", "file", "line", "reason"})


class ConfigError(Exception):
    """Raised for an unreadable or malformed config file."""


@dataclass(frozen=True)
class LintWaiver:
    """One ``[[lint.waivers]]`` entry: criteria AND together against a finding.

    ``check`` is an exact check name; ``name``/``module``/``file`` are glob
    patterns (at least one is required — disabling a whole check is what
    ``lint --check`` is for). ``reason`` is the reviewable justification.
    An index in ``name`` or ``module`` (``u1[0]``) is no character class (#527).
    """

    check: str
    reason: str
    name: str | None = None
    module: str | None = None
    file: str | None = None
    line: int | None = None


def parse_define(text: str) -> tuple[str, str | None]:
    """Split a ``NAME`` or ``NAME=VALUE`` define string (CLI, TOML, ``+define+``)."""
    name, sep, value = text.partition("=")
    return name, value if sep else None


@dataclass
class BuildConfig:
    """Parsed ``hdl-kgraph.toml`` contents (defaults when no file exists)."""

    path: Path | None = None  # the config file itself, None for pure defaults
    sources: list[str] = field(default_factory=list)  # globs, config-dir relative
    filelists: list[Path] = field(default_factory=list)
    defines: dict[str, str | None] = field(default_factory=dict)
    incdirs: list[Path] = field(default_factory=list)
    # Search every discovered source directory for `` `include``s (default on);
    # disable to require explicit incdirs only.
    auto_incdirs: bool = True
    top: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    max_file_size_kb: int | None = None
    enrich: bool = False  # opt-in M7 native-frontend elaboration
    vhdl_libraries: dict[str, Path] = field(default_factory=dict)
    lint_waivers: list[LintWaiver] = field(default_factory=list)
    # ``[cdc] static``: nets tied as if by SDC ``set_case_analysis`` (#237).
    cdc_static: list[str] = field(default_factory=list)
    # ``[cdc] same_clock``: groups of clock nets that are one domain (#248).
    cdc_same_clock: list[list[str]] = field(default_factory=list)
    # ``[cdc] async_groups``: what SDC clock groups suppress (#276).
    cdc_async_groups: str = DEFAULT_ASYNC_GROUPS
    # ``[cdc] reset_reads``: where a reset-only read is reported (#820).
    cdc_reset_reads: str = DEFAULT_RESET_READS
    # ``[sdc] hierarchy_separator``: default SDC hierarchy separator (#373).
    sdc_hierarchy_separator: str = DEFAULT_HIERARCHY_SEPARATOR
    warnings: list[str] = field(default_factory=list)
    # ``[cdc] quasi_static``: registers stable while another clock reads them (#827).
    cdc_quasi_static: list[str] = field(default_factory=list)
    # ``[cdc] clock_cells``: library cells that pass a clock, as
    # ``(cell, clock_in, clock_out)`` (#819).
    cdc_clock_cells: list[tuple[str, str, str]] = field(default_factory=list)
    # ``[rdc] implies``: ``(x, y)`` reset pairs, asserting x asserts y (#823).
    rdc_implies: list[tuple[str, str]] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> BuildConfig:
        """Parse *path*; raises :class:`ConfigError` on TOML or type errors."""
        try:
            with path.open("rb") as f:
                data = tomllib.load(f)
        except OSError as exc:
            raise ConfigError(f"cannot read {path}: {exc}") from exc
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"invalid TOML in {path}: {exc}") from exc

        config = cls(path=path.resolve())
        base = config.path.parent if config.path is not None else Path.cwd()
        build = data.pop("build", {})
        if not isinstance(build, dict):
            raise ConfigError(f"{path}: [build] must be a table")
        for key in sorted(set(build) - _BUILD_KEYS):
            config.warnings.append(f"unknown key [build].{key} ignored")

        config.sources = _str_list(path, build, "sources")
        config.filelists = [base / p for p in _str_list(path, build, "filelists")]
        config.incdirs = [base / p for p in _str_list(path, build, "incdirs")]
        config.top = _str_list(path, build, "top")
        config.exclude = _str_list(path, build, "exclude")
        config.defines = dict(parse_define(d) for d in _str_list(path, build, "defines"))
        size = build.get("max_file_size_kb")
        if size is not None and not isinstance(size, int):
            raise ConfigError(f"{path}: [build].max_file_size_kb must be an integer")
        config.max_file_size_kb = size
        enrich = build.get("enrich", False)
        if not isinstance(enrich, bool):
            raise ConfigError(f"{path}: [build].enrich must be a boolean")
        config.enrich = enrich
        auto_incdirs = build.get("auto_incdirs", True)
        if not isinstance(auto_incdirs, bool):
            raise ConfigError(f"{path}: [build].auto_incdirs must be a boolean")
        config.auto_incdirs = auto_incdirs

        vhdl = data.pop("vhdl", {})
        libraries = vhdl.get("libraries", {}) if isinstance(vhdl, dict) else {}
        if not isinstance(libraries, dict) or not all(
            isinstance(v, str) for v in libraries.values()
        ):
            raise ConfigError(f"{path}: [vhdl.libraries] must map library names to paths")
        config.vhdl_libraries = {name: base / p for name, p in libraries.items()}

        lint_table = data.pop("lint", {})
        if not isinstance(lint_table, dict):
            raise ConfigError(f"{path}: [lint] must be a table")
        for key in sorted(set(lint_table) - _LINT_KEYS):
            config.warnings.append(f"unknown key [lint].{key} ignored")
        config.lint_waivers = _parse_waivers(path, lint_table, config.warnings)

        cdc = data.pop("cdc", {})
        if not isinstance(cdc, dict):
            raise ConfigError(f"{path}: [cdc] must be a table")
        for key in sorted(set(cdc) - _CDC_KEYS):
            config.warnings.append(f"unknown key [cdc].{key} ignored")
        config.cdc_static = _str_list(path, cdc, "static", "cdc")
        config.cdc_quasi_static = _str_list(path, cdc, "quasi_static", "cdc")
        config.cdc_clock_cells = _clock_cells(path, cdc, config.warnings)
        config.cdc_same_clock = _str_groups(path, cdc, "same_clock", "cdc")
        async_groups = cdc.get("async_groups", DEFAULT_ASYNC_GROUPS)
        if async_groups not in ASYNC_GROUPS_MODES:
            raise ConfigError(
                f"{path}: [cdc].async_groups must be one of "
                + ", ".join(f'"{m}"' for m in ASYNC_GROUPS_MODES)
            )
        config.cdc_async_groups = str(async_groups)
        reset_reads = cdc.get("reset_reads", DEFAULT_RESET_READS)
        if reset_reads not in RESET_READS_MODES:
            raise ConfigError(
                f"{path}: [cdc].reset_reads must be one of "
                + ", ".join(f'"{m}"' for m in RESET_READS_MODES)
            )
        config.cdc_reset_reads = str(reset_reads)

        rdc_table = data.pop("rdc", {})
        if not isinstance(rdc_table, dict):
            raise ConfigError(f"{path}: [rdc] must be a table")
        for key in sorted(set(rdc_table) - _RDC_KEYS):
            config.warnings.append(f"unknown key [rdc].{key} ignored")
        config.rdc_implies = _implies(path, rdc_table)

        sdc = data.pop("sdc", {})
        if not isinstance(sdc, dict):
            raise ConfigError(f"{path}: [sdc] must be a table")
        for key in sorted(set(sdc) - _SDC_KEYS):
            config.warnings.append(f"unknown key [sdc].{key} ignored")
        sep = sdc.get("hierarchy_separator", DEFAULT_HIERARCHY_SEPARATOR)
        if not isinstance(sep, str) or len(sep) != 1 or sep.isspace():
            raise ConfigError(
                f"{path}: [sdc].hierarchy_separator must be a single non-whitespace character"
            )
        config.sdc_hierarchy_separator = sep

        for section in sorted(data):
            config.warnings.append(f"unknown section [{section}] ignored")
        return config


def _str_list(path: Path, table: dict[str, object], key: str, section: str = "build") -> list[str]:
    value = table.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{path}: [{section}].{key} must be a list of strings")
    return value


def _clock_cells(
    path: Path, table: dict[str, object], warnings: list[str]
) -> list[tuple[str, str, str]]:
    """``[cdc] clock_cells`` (#819): tables of ``cell``, ``clock_in`` and
    ``clock_out``, each a non-empty string."""
    value = table.get("clock_cells", [])
    if not isinstance(value, list):
        raise ConfigError(f"{path}: [cdc].clock_cells must be a list of tables")
    cells: list[tuple[str, str, str]] = []
    for i, entry in enumerate(value, 1):
        if not isinstance(entry, dict):
            raise ConfigError(f"{path}: [cdc].clock_cells entry {i} must be a table")
        for key in sorted(set(entry) - set(_CLOCK_CELL_KEYS)):
            warnings.append(f"unknown key {key!r} in [cdc].clock_cells entry {i} ignored")
        fields = [entry.get(key) for key in _CLOCK_CELL_KEYS]
        for key, item in zip(_CLOCK_CELL_KEYS, fields, strict=True):
            if not isinstance(item, str) or not item.strip():
                raise ConfigError(
                    f"{path}: [cdc].clock_cells entry {i}: {key!r} (a non-empty string) is required"
                )
        cell, clock_in, clock_out = (str(item).strip() for item in fields)
        cells.append((cell, clock_in, clock_out))
    return cells


def _implies(path: Path, table: dict[str, object]) -> list[tuple[str, str]]:
    """``[rdc] implies`` (#823): pairs of non-empty net patterns."""
    value = table.get("implies", [])
    if not isinstance(value, list) or not all(
        isinstance(pair, list)
        and len(pair) == 2
        and all(isinstance(item, str) and item.strip() for item in pair)
        for pair in value
    ):
        raise ConfigError(
            f"{path}: [rdc].implies must be a list of [reset, implied reset] pairs "
            "of non-empty strings"
        )
    return [(str(x).strip(), str(y).strip()) for x, y in value]


def _str_groups(path: Path, table: dict[str, object], key: str, section: str) -> list[list[str]]:
    value = table.get(key, [])
    if not isinstance(value, list) or not all(
        isinstance(group, list) and group and all(isinstance(item, str) for item in group)
        for group in value
    ):
        raise ConfigError(f"{path}: [{section}].{key} must be a list of non-empty lists of strings")
    return value


def _parse_waivers(
    path: Path, lint_table: dict[str, object], warnings: list[str]
) -> list[LintWaiver]:
    raw = lint_table.get("waivers", [])
    if not isinstance(raw, list):
        raise ConfigError(f"{path}: [lint].waivers must be an array of tables")
    return [_parse_waiver(path, entry, i, warnings) for i, entry in enumerate(raw)]


def _parse_waiver(path: Path, entry: object, index: int, warnings: list[str]) -> LintWaiver:
    where = f"{path}: [[lint.waivers]] entry {index + 1}"
    if not isinstance(entry, dict):
        raise ConfigError(f"{where} must be a table")
    for key in sorted(set(entry) - _WAIVER_KEYS):
        warnings.append(f"unknown key {key!r} in [[lint.waivers]] entry {index + 1} ignored")
    check = entry.get("check")
    if not isinstance(check, str) or not check:
        raise ConfigError(f"{where}: 'check' (a check name) is required")
    reason = entry.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise ConfigError(f"{where}: 'reason' (a non-empty string) is required")
    patterns: dict[str, str | None] = {}
    for key in ("name", "module", "file"):
        value = entry.get(key)
        if value is not None and not isinstance(value, str):
            raise ConfigError(f"{where}: '{key}' must be a string")
        patterns[key] = value
    line = entry.get("line")
    if line is not None and (isinstance(line, bool) or not isinstance(line, int)):
        raise ConfigError(f"{where}: 'line' must be an integer")
    if all(value is None for value in patterns.values()):
        raise ConfigError(
            f"{where}: needs at least one of 'name', 'module', or 'file' "
            "(to disable a whole check, run lint with --check instead)"
        )
    return LintWaiver(check=check, reason=reason, line=line, **patterns)


def load_waivers(path: Path, warnings: list[str] | None = None) -> list[LintWaiver]:
    """Parse only the ``[[lint.waivers]]`` entries of a TOML file (``--waiver-file``)."""
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc
    lint_table = data.get("lint", {})
    if not isinstance(lint_table, dict):
        raise ConfigError(f"{path}: [lint] must be a table")
    return _parse_waivers(path, lint_table, [] if warnings is None else warnings)


def find_config(start: Path) -> Path | None:
    """Locate the nearest ``hdl-kgraph.toml`` from *start* upward (git-style)."""
    start = start.resolve()
    for directory in [start if start.is_dir() else start.parent, *start.parents]:
        candidate = directory / CONFIG_FILENAME
        if candidate.is_file():
            return candidate
    return None


@dataclass
class BuildOptions:
    """Merged build inputs (CLI > config > defaults) handed to the pipeline."""

    filelists: list[Path] = field(default_factory=list)
    defines: dict[str, str | None] = field(default_factory=dict)
    incdirs: list[Path] = field(default_factory=list)
    auto_incdirs: bool = True  # search discovered source dirs for `` `include``s
    sources: list[str] = field(default_factory=list)
    exclude: tuple[str, ...] = ()
    max_file_size_kb: int | None = None
    top: list[str] = field(default_factory=list)
    vhdl_libraries: dict[str, Path] = field(default_factory=dict)
    # ``[cdc] static`` (#237): nets the CDC/RDC views tie like SDC
    # ``set_case_analysis``. Stored in the ``cdc_static`` meta key; a change
    # re-runs ``update``'s summaries like an SDC edit (not ``options_hash``).
    static: list[str] = field(default_factory=list)
    # ``[cdc] same_clock`` (#248): groups of clock nets the CDC/RDC views
    # treat as one domain, canonical (``clocks.same_clock_groups``). Stored
    # in the ``cdc_same_clock`` meta key; a change re-runs ``update``'s
    # summaries like ``static`` (not ``options_hash``).
    same_clock: list[list[str]] = field(default_factory=list)
    # ``[cdc] async_groups`` (#276): what SDC clock groups and clock-to-clock
    # false paths suppress. Stored in the ``cdc_async_groups`` meta key; a
    # change re-runs ``update``'s summaries like ``static``.
    async_groups: str = DEFAULT_ASYNC_GROUPS
    # ``[cdc] reset_reads`` (#820): where a net read only as a process's
    # asynchronous reset is reported. Stored in the ``cdc_reset_reads`` meta
    # key; a change re-runs ``update``'s summaries like ``async_groups``.
    reset_reads: str = DEFAULT_RESET_READS
    # ``[sdc] hierarchy_separator`` (#373): default hierarchy separator for
    # SDC object paths when the file does not set one via ``set_hierarchy_separator``.
    hierarchy_separator: str = DEFAULT_HIERARCHY_SEPARATOR
    warnings: list[str] = field(default_factory=list)
    # ``[cdc] quasi_static`` (#827): registers whose unsynchronized crossings are
    # listed apart, not counted. Stored in the ``cdc_quasi_static`` meta key; a
    # change re-runs ``update``'s summaries like ``static``.
    quasi_static: list[str] = field(default_factory=list)
    # ``[cdc] clock_cells`` (#819): bodiless cells that pass a clock from one
    # pin to another. Stored in the ``cdc_clock_cells`` meta key; a change
    # re-runs ``update``'s summaries like ``static``.
    clock_cells: list[tuple[str, str, str]] = field(default_factory=list)
    # ``[rdc] implies`` (#823): ``(x, y)`` reset pairs, asserting x asserts y.
    # Stored in the ``rdc_implies`` meta key; a change re-runs ``update``'s
    # summaries like ``static``.
    implies: list[tuple[str, str]] = field(default_factory=list)
    jobs: int | None = None  # pass-1 parse workers; None = auto, 1 = serial
    # Let filelists reference sources/+incdir+ dirs outside the build root,
    # relaxing the #68 containment (opt-in; default keeps tokens root-confined).
    allow_outside_root: bool = False
    enrich: bool = False  # run M7 native-frontend elaboration (opt-in)
    # Restrict enrichment to these backend names; empty = all installed.
    enrich_backends: list[str] = field(default_factory=list)
    # Memory-bounded incremental re-link (#119): re-resolve the dirty closure
    # straight from SQLite instead of loading the whole prior graph. Default
    # since v1.13.0; ``update --no-bounded-link`` falls back to the in-memory
    # path. The byte-identical fuzz suite covers both.
    bounded_link: bool = True


def parse_lib(text: str) -> tuple[str, Path]:
    """Split a ``NAME=PATH`` VHDL library mapping (the ``--lib`` flag).

    A basic library name is case-insensitive in VHDL and normalized to
    lowercase; an extended one (``\\Lib\\``) is kept as written.
    """
    name, sep, value = text.partition("=")
    if not sep or not name or not value:
        raise ConfigError(f"--lib expects NAME=PATH, got {text!r}")
    return vhdl_name(name), Path(value).resolve()


def resolve_build_options(
    config: BuildConfig,
    *,
    cli_filelists: Sequence[Path] = (),
    cli_defines: Sequence[str] = (),
    cli_incdirs: Sequence[Path] = (),
    cli_exclude: Sequence[str] = (),
    cli_max_file_size_kb: int | None = None,
    cli_libs: Sequence[str] = (),
    cli_no_auto_incdir: bool = False,
) -> BuildOptions:
    """Merge config-file values with CLI flags (CLI appended last, so it wins)."""
    from hdl_kgraph.graph.clocks import same_clock_groups  # networkx: only when building

    defines = dict(config.defines)
    defines.update(parse_define(d) for d in cli_defines)
    vhdl_libraries = {vhdl_name(name): path for name, path in config.vhdl_libraries.items()}
    vhdl_libraries.update(parse_lib(lib) for lib in cli_libs)
    return BuildOptions(
        filelists=[*config.filelists, *cli_filelists],
        defines=defines,
        incdirs=[*config.incdirs, *cli_incdirs],
        auto_incdirs=config.auto_incdirs and not cli_no_auto_incdir,
        sources=list(config.sources),
        exclude=(*config.exclude, *cli_exclude),
        max_file_size_kb=(
            cli_max_file_size_kb if cli_max_file_size_kb is not None else config.max_file_size_kb
        ),
        top=list(config.top),
        vhdl_libraries=vhdl_libraries,
        static=list(config.cdc_static),
        same_clock=same_clock_groups(config.cdc_same_clock),
        async_groups=config.cdc_async_groups,
        reset_reads=config.cdc_reset_reads,
        hierarchy_separator=config.sdc_hierarchy_separator,
        warnings=list(config.warnings),
        enrich=config.enrich,
        quasi_static=list(config.cdc_quasi_static),
        clock_cells=list(config.cdc_clock_cells),
        implies=list(config.rdc_implies),
    )
