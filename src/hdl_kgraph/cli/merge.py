"""hdl-kgraph CLI: the ``merge`` command (IP-block assembly)."""

from __future__ import annotations

from pathlib import Path

import click

from hdl_kgraph.cli._common import CliError, _ProgressRenderer
from hdl_kgraph.cli._options import _db_option
from hdl_kgraph.config import BuildConfig, ConfigError
from hdl_kgraph.merge import CdcSettings, MergeError, MergeReport, OnConflict, run_merge
from hdl_kgraph.storage.sqlite_store import SchemaVersionError


def _echo_merge_report(report: MergeReport) -> None:
    for warning in report.warnings:
        click.echo(f"warning: {warning}", err=True)
    click.echo(f"merged {report.db_path}")
    click.echo(f"  sources:        {len(report.sources)}")
    click.echo(f"  units merged:   {report.units_merged}")
    for note in report.conflicts_resolved:
        click.echo(f"  conflict:       {note}")
    click.echo(f"  nodes:          {report.node_count}")
    click.echo(f"  edges:          {report.edge_count}")
    if report.unresolved_count:
        click.echo(f"  unresolved:     {report.unresolved_count}")
    click.echo(f"  linked in {report.link_s:.2f}s ({report.elapsed_s:.2f}s total)")


@click.command()
@click.argument(
    "sources",
    nargs=-1,
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@_db_option
@click.option(
    "--on-conflict",
    type=click.Choice([p.value for p in OnConflict]),
    default=OnConflict.ERROR.value,
    help="When two sources hold the same path with different content: error "
    "(default), keep first, or keep last.",
)
@click.option(
    "--config",
    "config_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Take [build] top, [cdc] static, same_clock, async_groups, reset_reads, "
    "quasi_static and clock_cells, and [rdc] implies, from this "
    "hdl-kgraph.toml instead of combining the ones the sources were built with "
    "(a key the file omits is empty, or its default). Other keys are ignored.",
)
def merge(
    sources: tuple[Path, ...], db_path: Path | None, on_conflict: str, config_path: Path | None
) -> None:
    """Merge per-block graph databases into one SoC-level graph.

    \b
    Each SOURCE is a database built independently (often by a different team or
    machine) under the *same* build root. The per-file IRs are unioned and
    re-linked once, producing a graph byte-identical to a monolithic build of
    the same files. Enriched source databases are refused — enrich the merged
    design as a whole-design step instead.

        hdl-kgraph merge blockA.db blockB.db --db soc.db

    The [build] top, [cdc] static, same_clock and async_groups settings of the
    sources are combined (the union of each; async_groups when they agree)
    unless --config gives them.
    """
    if db_path is None:
        raise CliError("merge requires an output database: --db OUT")
    cdc: CdcSettings | None = None
    if config_path is not None:
        from hdl_kgraph.graph.clocks import same_clock_groups

        try:
            config = BuildConfig.load(config_path)
        except ConfigError as exc:
            raise CliError(str(exc)) from exc
        for warning in config.warnings:
            click.echo(f"warning: {warning}", err=True)
        cdc = CdcSettings(
            top=list(config.top),
            static=list(config.cdc_static),
            same_clock=same_clock_groups(config.cdc_same_clock),
            async_groups=config.cdc_async_groups,
            reset_reads=config.cdc_reset_reads,
            quasi_static=list(config.cdc_quasi_static),
            clock_cells=list(config.cdc_clock_cells),
            implies=list(config.rdc_implies),
        )
    renderer = _ProgressRenderer()
    try:
        report = run_merge(
            list(sources), db_path, OnConflict(on_conflict), progress=renderer.stage, cdc=cdc
        )
    except (MergeError, SchemaVersionError) as exc:
        raise CliError(str(exc)) from exc
    except click.ClickException:
        raise
    except Exception as exc:  # noqa: BLE001 — last line of defense for the CLI
        raise CliError(f"merge failed: {type(exc).__name__}: {exc}") from exc
    renderer.finish()
    _echo_merge_report(report)
