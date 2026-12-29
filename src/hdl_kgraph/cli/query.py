"""hdl-kgraph CLI: The `query` subcommand group."""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path
from typing import Any

import click

from hdl_kgraph.cli._common import (
    CliError,
    _resolve_db,
)
from hdl_kgraph.cli._options import (
    _db_option,
    _json_option,
)
from hdl_kgraph.cli.render import emit_json as _emit_json
from hdl_kgraph.graph import uvm
from hdl_kgraph.graph.clocks import (
    FED_INOUT,
    FED_RESET,
    GENERATED_REASONS,
    UNDECIDED_REASONS,
    block_hint,
    clock_group_miss,
    clock_object_hint,
    listed_nets,
    low_object_hint,
    noted_pins,
    other_object_hint,
    other_top_hint,
    other_top_owner,
    register_object_hint,
)
from hdl_kgraph.graph.pin_flops import pin_hint
from hdl_kgraph.graph.synchronizers import is_unsynchronized
from hdl_kgraph.parser import clock_macros
from hdl_kgraph.schema import NodeKind
from hdl_kgraph.storage.query import GraphQuery
from hdl_kgraph.storage.sqlite_store import SchemaVersionError


def _query(db_path: Path | None) -> GraphQuery:
    """A bounded reader over the resolved database (whole-design reports read it
    instead of full-loading the graph). Schema mismatch → a clean CLI error."""
    return GraphQuery(_resolve_db(db_path))


@click.group()
def query() -> None:
    """Query the knowledge graph."""


@query.command("instances-of")
@click.argument("name")
@_db_option
@_json_option
def instances_of(name: str, db_path: Path | None, as_json: bool) -> None:
    """List all instantiation sites of design units named NAME.

    Exits 1 if NAME matches nothing (a negative result, not an error).

    Answered from the bounded path (only NAME's nodes + incoming INSTANTIATES),
    never a full graph load.
    """
    try:
        records = _query(db_path).instances_of(name)
    except SchemaVersionError as exc:
        raise CliError(str(exc)) from exc
    if as_json:
        _emit_json(records)
        if not records:
            sys.exit(1)
        return
    if not records:
        click.echo(f"no instances of {name!r} found", err=True)
        sys.exit(1)
    for rec in records:
        marker = " [?]" if rec["target_unresolved"] else ""
        click.echo(
            f"{rec['qualified_name']}  {rec['file']}:{rec['line']}"
            f"  confidence={rec['confidence']:.1f}{marker}"
        )


@query.command("modules")
@_db_option
@_json_option
def modules(db_path: Path | None, as_json: bool) -> None:
    """List all modules and entities with their instantiation counts.

    Answered from the bounded path (units + their incoming INSTANTIATES counts),
    never a full graph load.
    """
    try:
        rows = _query(db_path).modules()
    except SchemaVersionError as exc:
        raise CliError(str(exc)) from exc
    if as_json:
        _emit_json(rows)
        return
    for row in rows:
        marker = " [vhdl]" if row["kind"] is NodeKind.ENTITY else ""
        click.echo(
            f"{row['name'] + marker:30} {row['file']}:{row['line']}  instances={row['instances']}"
        )


def _cdc_degraded_warning(payload: dict) -> str:
    """The banner for a clock report the aliasing collapsed, else ``""`` (#176).

    A missing ``cdc_analysis`` means a summary persisted before the field
    existed; say so rather than defaulting to "complete", which would be the
    very false reassurance this warning exists to prevent.
    """
    analysis = payload.get("cdc_analysis")
    if analysis is None:
        return (
            "warning: this database predates the clock-collapse check; "
            "run `hdl-kgraph build` to refresh it before trusting the CDC result."
        )
    if analysis == "partial":
        skipped = payload.get("ambiguous_process_count", 0)
        listed = payload.get("ambiguous_processes", [])
        names = [f"{row['process']} ({' & '.join(row['clocks'])})" for row in listed]
        if skipped > len(listed):
            names.append(f"+{skipped - len(listed)} more")
        return (
            f"warning: {skipped} process(es) clocked by more than one domain were SKIPPED "
            f"({', '.join(names)}). Crossings into or out of them are not reported: the "
            "suspect count below is a lower bound."
        )
    if analysis != "degraded":
        return ""
    collapsed = sum(1 for d in payload.get("domains", []) if d.get("collapsed"))
    return (
        f"warning: {collapsed or 'some'} clock domain(s) COLLAPSED — a module instantiated on more "
        "than one clock shares a single node per formal port, and the per-instance "
        "analysis could not separate these nets (e.g. a recursive instantiation). "
        "Crossings through those domains are invisible: the suspect count below is a lower "
        "bound, NOT a clean bill of health. See `query clock-domains`."
    )


def _cdc_capped_note(payload: dict) -> str:
    """The note for crossings the clock-network cap cut, else ``""`` (#227)."""
    capped = payload.get("clock_capped_count", 0)
    if not capped:
        return ""
    return (
        f"note: {capped} crossing(s) NOT listed: launched more than one combinational "
        "process before a net that carries a clock to a clock pin (a gated clock, a clock "
        "mux, a PLL pass-through), where a launch is not followed. Clock-gate enables and "
        "AND-OR clock-mux selects are followed at any depth."
    )


def _cdc_unread_note(payload: dict) -> str:
    """The warnings for nets that a syntax error keeps out of the graph, else ``""``
    (#774)."""
    listed = payload.get("unread_statements", [])
    more = payload.get("unread_statement_count", 0) - len(listed)
    lines = [f"warning: {text}" for text in listed]
    if more > 0:
        lines.append(f"warning: and in {more} more file(s) (`hdl-kgraph status --errors`)")
    return "\n".join(lines)


def _cdc_macro_note(payload: dict) -> str:
    """The warning for clocks that a macro picks otherwise in another build, else ``""``."""
    text = clock_macros.describe(
        payload.get("macro_clocks", []), payload.get("macro_clock_count", 0)
    )
    return f"warning: {text}" if text else ""


def _cdc_static_note(payload: dict) -> str:
    """The note for nets SDC ``set_case_analysis`` (#222) or the ``[cdc]
    static`` config list (#237) ties, else ``""``."""
    nets = payload.get("static_nets", [])
    if not nets:
        return ""
    more = payload.get("static_net_count", len(nets)) - len(nets)
    named = ", ".join(nets) + (f", +{more} more" if more > 0 else "")
    if carried := payload.get("static_derived", []):  # #428
        more = payload["static_derived_count"] - len(carried)
        named += "; and, by plain copies and inversions of them, " + ", ".join(carried)
        named += f", +{more} more" if more > 0 else ""
    hidden = payload.get("static_suppressed_count", 0)
    if not hidden:
        return (
            f"note: tied by set_case_analysis or [cdc] static: {named}; "
            "no crossing through them was hidden."
        )
    listed = payload.get("static_suppressed", [])
    return (
        f"note: {hidden} crossing(s) NOT listed: launched through a net tied by "
        f"set_case_analysis or [cdc] static ({named}), which hands no domain on through logic; "
        f"on {', '.join(listed)}"
        + ("" if hidden <= len(listed) else ", ...")
        + ". A clocked read of a tied net itself is still listed."
    )


def _cdc_same_clock_note(payload: dict) -> str:
    """The note for crossings ``[cdc] same_clock`` hides (#248), or an SDC
    generated clock that is its source's own clock (#250), else ``""``."""
    hidden = payload.get("same_clock_suppressed_count", 0)
    if not hidden:
        return ""
    rows = payload.get("same_clock", [])
    groups = [
        " = ".join(g["clocks"]) + (" (SDC)" if g.get("source") == "sdc" else "") for g in rows
    ]
    more = payload.get("same_clock_group_count", len(groups)) - len(groups)
    named = "; ".join(groups) + (f"; +{more} more" if more > 0 else "")
    who = (
        "[cdc] same_clock or an SDC generated clock declares"
        if any(g.get("source") == "sdc" for g in rows)
        else "[cdc] same_clock declares"
    )
    return f"note: {hidden} crossing(s) NOT listed: between clocks {who} one domain ({named})."


#: The ``unmatched_names`` sources with a note line of their own, left out
#: of the generic "matches no net" one (#330).
_OWN_NOTE_SOURCES = (
    "sdc_port",
    "sdc_guard",
    "sdc_port_waiver",
    "sdc_half_false_path",
    "sdc_undecided_false_path",
    "sdc_partial_false_path",
    "sdc_pin_feed_through",
    "sdc_generated_clock",
    "sdc_port_direction",
    "sdc_pin_direction",
    "set_clock_groups",
    "sdc_clock_copies",
    "sdc_other_top",
)


def _clock_hint(row: dict) -> str:
    """Why the object of an SDC clock defines it on no net (#532), ``""``
    without."""
    why = clock_object_hint(row) if row["source"] == "sdc_clock" else ""
    return f"; {why}" if why else ""


def _flat_hint(row: dict) -> str:
    """The readings of an ambiguous flattened object (#372), ``""`` without."""
    flat = list(row.get("flattened") or [])
    if not flat:
        return ""
    count = int(row.get("flattened_count", len(flat)))
    extra = count - len(flat)
    listed = ", ".join(flat) + (f", +{extra} more" if extra > 0 else "")
    # A net, pin or register object's readings are not instance paths,
    # as the build warning says (#396).
    what = "instance paths" if row.get("flattened_instance", True) else "paths"
    return f"; reads as {count} flattened {what}: {listed}"


def _indexed_hint(row: dict) -> str:
    """The indexed form of an object naming an instance array or generate
    loop with no index, which names no element (#427), ``""`` without."""
    if not row.get("indexed"):
        return ""
    return f"; an instance array or generate loop needs an index: {row['indexed']}"


def _low_hint(row: dict) -> str:
    """Where the instances are whose name an object without a path has (#521),
    ``""`` for any other row."""
    hint = low_object_hint(row)
    return f"; {hint}" if hint else ""


def _name_hint(row: dict) -> str:
    """What to write in place of the object of *row*, as the build warning says it:
    for a clock (#532), a name without a path (#521), a register's cell or a pin that
    is not read (#403, #411), a loop without an index (#427) and a net in a generate
    block (#476). ``""`` with nothing to say."""
    if hint := _clock_hint(row) or _low_hint(row):
        return hint + block_hint(row)
    if row["source"] in ("sdc_clock", "sdc_clock_source") and row.get("query"):
        return other_object_hint(row)
    generated = row["source"] == "sdc_generated_clock"  # its name is the clock's
    name = row.get("object") if generated else row["name"]
    # A name declared elsewhere (#269) is right: its scope is not.
    pin = register_object_hint(row["source"], name) if name and not row.get("declared_in") else ""
    return (pin or _indexed_hint(row)) + block_hint(row)


def _cdc_unmatched_note(payload: dict) -> str:
    """One line naming the ``[cdc] static`` / ``same_clock`` names and SDC
    case-analysis / generated-clock (#254), clock (#264) and false-path
    (#281) objects that match no net, else ``""``; a second one naming the
    SDC clocks', false paths' and case analyses' ``get_ports`` objects that
    match only sub-module ports (#271, #281); a third one naming the false
    paths' ``get_ports`` objects that also match a top-level port but waive
    crossings only through sub-module ports (#294); a fourth one naming the
    half false paths no other completes (#307); one naming the false paths
    the graph cannot match to a crossing (#314, #327); one naming the SDC
    guard objects that fail, so the commands under them are not read
    (#283, #295); and one naming the generated clocks whose master is not
    known (#311), each with the build warning's reason (#330); and one
    naming the false paths' ``get_ports`` objects of the wrong direction
    (#342, #348); and one naming the false paths' ``-from`` / ``-to``
    objects that match a pin of a hierarchical instance, with the flop
    behind it (#391); and one naming those pins that a listed crossing only
    passes (#518), or whose path past them they do not cover (#522); and one naming
    the paths that another top-level unit has only further down (#647)."""
    every = payload.get("unmatched_names", [])
    guards = [r for r in every if r["source"] == "sdc_guard" and not r.get("negate")]
    guard_note = (
        "note: SDC guard object does not exist, so the commands under it are not read: "
        + ", ".join(
            f"{r['name']} (get_{r.get('query')}, {r.get('file')}:{r.get('line')}{block_hint(r)})"
            for r in guards
        )
        + "."
        if guards
        else ""
    )
    # An absence test or ``else`` branch whose object exists (#295).
    present = [r for r in every if r["source"] == "sdc_guard" and r.get("negate")]
    present_note = (
        "note: SDC guard object exists, so the commands that need it absent are not read: "
        + ", ".join(
            f"{r['name']} (get_{r.get('query')}, {r.get('file')}:{r.get('line')})" for r in present
        )
        + "."
        if present
        else ""
    )
    generated = [r for r in every if r["source"] == "sdc_generated_clock"]
    generated_note = (
        "note: generated clock's master is not known, so -include_generated_clocks does "
        "not add it: "
        + ", ".join(
            f"{r['name']} ({r.get('file')}:{r.get('line')}; "
            + GENERATED_REASONS.get(str(r.get("reason")), "its master is not known")
            # The -source object, when a hint says how to name it (#413).
            + (f": {r['object']}" if r.get("object") else "")
            + _flat_hint(r)
            + _name_hint(r)
            + ")"
            for r in generated
        )
        + "."
        if generated
        else ""
    )
    # A -from or -through output port, or a -to input port (#342, #348), and a
    # lone -to input port of a configured top that is also a sub-module (#365).
    directions = [r for r in every if r["source"] == "sdc_port_direction" and not r.get("applied")]
    direction_note = (
        "note: set_false_path get_ports object of the wrong direction (a -from or "
        "-through output port or a -to input port), so that match waives nothing: "
        + ", ".join(
            f"{r['name']} (-{r.get('role')}, {r.get('file')}:{r.get('line')})" for r in directions
        )
        + "."
        if directions
        else ""
    )
    applied_directions = [
        r for r in every if r["source"] == "sdc_port_direction" and r.get("applied")
    ]
    applied_direction_note = (
        "note: set_false_path -to get_ports object matches an input port of a configured top "
        "that is also a sub-module, so it is read as its net: "
        + ", ".join(
            f"{r['name']} ({r.get('file')}:{r.get('line')}; "
            + ", ".join(r.get("declared_in", []))
            + ")"
            for r in applied_directions
        )
        + "."
        if applied_directions
        else ""
    )
    # A -from / -to pin of a hierarchical instance (#391).
    pins = [r for r in every if r["source"] == "sdc_pin_direction"]
    pin_note = (
        "note: set_false_path object matches a pin of a hierarchical instance, which is no "
        "path startpoint or endpoint, so it is read as a point on the path, not as the flop behind "
        "it: "
        + ", ".join(
            f"{r['name']} (-{r.get('role')} {r.get('direction')} pin{noted_pins(r)}, "
            f"{r.get('file')}:{r.get('line')}"
            + (f"; name {hint}" if (hint := pin_hint(r)) else "")
            + ")"
            for r in pins
        )
        + "."
        if pins
        else ""
    )
    halves = [r for r in every if r["source"] == "sdc_half_false_path"]
    half_note = (
        "note: set_false_path with only one check, transition or edge, not completed "
        "by another, so it waives no crossing: "
        + ", ".join(f"{r['name'] or '-'} ({r.get('file')}:{r.get('line')})" for r in halves)
        + "."
        if halves
        else ""
    )
    unsettled = [r for r in every if r["source"] == "sdc_undecided_false_path"]
    undecided = [r for r in unsettled if r.get("reason") not in UNDECIDED_REASONS]
    reason_notes = [  # #590
        f"note: set_false_path the graph cannot match to a crossing ({why}), so the "
        "crossings it may waive stay listed: "
        + ", ".join(f"{r['name']} ({r.get('file')}:{r.get('line')})" for r in rows)
        + "."
        for reason, why in UNDECIDED_REASONS.items()
        if (rows := [r for r in unsettled if r.get("reason") == reason])
    ]
    undecided_note = (
        "note: set_false_path the graph cannot match to a crossing (several -from/-through/-to "
        "options, a -through net on only some of its paths, or an instance object), so the "
        "crossings it may waive stay listed: "
        + ", ".join(f"{r['name']} ({r.get('file')}:{r.get('line')})" for r in undecided)
        + "."
        if undecided
        else ""
    )
    partial = [r for r in every if r["source"] == "sdc_partial_false_path"]  # #692
    partial_note = (
        "note: set_false_path that names only some of the bits a crossing may take, so the "
        "crossing stays listed: "
        + ", ".join(f"{r['name']} ({r.get('file')}:{r.get('line')})" for r in partial)
        + "."
        if partial
        else ""
    )
    # A -to / -from pin that the listed crossings only pass (#518).
    fed = [r for r in every if r["source"] == "sdc_pin_feed_through" and not r.get("reason")]
    past = [r for r in every if r["source"] == "sdc_pin_feed_through" and r.get("reason")]
    # ... or that do not cover the path past them (#522).
    past_words = {FED_RESET: "path into a reset", FED_INOUT: "-from an inout pin"}
    past_note = (
        "note: set_false_path -to or -from a pin of a hierarchical instance that does not cover "
        "a path past it, so it stays listed (use -through): "
        + ", ".join(
            f"{r['name']} (-{r.get('role')}, {r.get('file')}:{r.get('line')}; "
            f"{past_words[r['reason']]}; listed: {listed_nets(r)})"
            for r in past
        )
        + "."
        if past
        else ""
    )
    fed_note = (
        "note: set_false_path -to or -from a pin of a hierarchical instance that the path only "
        "passes, so it stays listed (use -through): "
        + ", ".join(
            f"{r['name']} (-{r.get('role')}, {r.get('file')}:{r.get('line')}; "
            f"listed: {listed_nets(r)})"
            for r in fed
        )
        + "."
        if fed
        else ""
    )
    waivers = [r for r in every if r["source"] == "sdc_port_waiver"]
    waiver_note = (
        "note: waived only through a sub-module port, not the top-level port "
        "get_ports also matches: "
        + ", ".join(
            f"{r['name']} ({r.get('command')}, {r.get('file')}:{r.get('line')}; "
            + ", ".join(r.get("declared_in", []))
            + f": {r.get('waived_count')} crossing(s), "
            + ", ".join(r.get("waived", []))
            + ")"
            for r in waivers
        )
        + "."
        if waivers
        else ""
    )
    ports = [r for r in every if r["source"] == "sdc_port"]
    port_note = (
        "note: get_ports matches no top-level port: "
        + ", ".join(
            f"{r['name']} ("
            + (r["command"] if r.get("command") else f"SDC clock {r.get('clock')}")
            + f", {r.get('file')}:{r.get('line')}; "
            + (
                "names no net"
                if r.get("ambiguous")
                else "applied to " + ", ".join(r.get("declared_in", []))
            )
            + ")"
            for r in ports
        )
        + "."
        if ports
        else ""
    )
    grouped = [r for r in every if r["source"] == "set_clock_groups"]
    group_note = (
        "note: set_clock_groups declares nothing for: "
        + ", ".join(
            f"{r['name']} ({r.get('file')}:{r.get('line')}; {clock_group_miss(r)})" for r in grouped
        )
        + "."
        if grouped
        else ""
    )
    shared = [r for r in every if r["source"] == "sdc_clock_copies"]
    shared_note = (
        "note: SDC clock object fits several copies: "
        + ", ".join(
            f"{r['name']} (SDC clock {r.get('clock')}, {r.get('file')}:{r.get('line')}; "
            f"{clock_object_hint(r)})"
            for r in shared
        )
        + "."
        if shared
        else ""
    )
    others = [r for r in every if r["source"] == "sdc_other_top"]
    other_note = (
        "note: SDC path names something at the top level of one unit and fits only further down "
        "in another: "
        + ", ".join(
            f"{r['name']} ({other_top_owner(r)}, {r.get('file')}:{r.get('line')}; "
            f"{other_top_hint(r)})"
            for r in others
        )
        + "."
        if others
        else ""
    )
    port_note = "\n".join(
        n
        for n in (
            port_note,
            guard_note,
            present_note,
            waiver_note,
            half_note,
            undecided_note,
            *reason_notes,
            partial_note,
            fed_note,
            past_note,
            generated_note,
            direction_note,
            applied_direction_note,
            pin_note,
            group_note,
            shared_note,
            other_note,
        )
        if n
    )
    rows = [r for r in every if r["source"] not in _OWN_NOTE_SOURCES]
    if not rows:
        return port_note
    label = {
        "static": "[cdc] static",
        "quasi_static": "[cdc] quasi_static",
        "clock_cells": "[cdc] clock_cells",
        "rdc_implies": "[rdc] implies",
        "same_clock": "[cdc] same_clock",
        "set_case_analysis": "set_case_analysis",
        "sdc_same_clock": "SDC generated clock",
        "set_false_path": "set_false_path",
    }
    named = ", ".join(
        f"{r['name']} ("
        + (
            f"SDC clock {r.get('clock')}"
            if r["source"] == "sdc_clock"
            else f"-source of SDC generated clock {r.get('clock')}"
            if r["source"] == "sdc_clock_source"
            else label.get(r["source"], r["source"])
        )
        + (f", {r['file']}:{r['line']}" if r.get("file") else "")
        # A false path's get_clocks object names no clock, not a net (#298).
        + (
            ", get_clocks names no clock"
            if r["source"] == "set_false_path" and r.get("query") == "clocks"
            else ""
        )
        # One naming an instance holds no flop (#329), or no crossing passes
        # through it, for a -through one (#340).
        + (
            (
                ", an instance no crossing passes through"
                if r.get("role") == "through"
                else ", an instance with no flop"
            )
            if r["source"] == "set_false_path" and r.get("query") == "cells"
            else ""
        )
        + (", declared only outside the top-level units" if r.get("declared_in") else "")
        + _flat_hint(r)
        + _name_hint(r)
        + ")"
        for r in rows
    )
    more = payload.get("unmatched_name_count", len(every)) - len(every)
    named += f", +{more} more" if more > 0 else ""
    has_fp = any(r["source"] == "set_false_path" for r in rows)
    has_other = any(r["source"] != "set_false_path" for r in rows)
    if has_fp and not has_other:
        effect = "waives nothing"
    elif has_fp and has_other:
        effect = "ties, merges or waives nothing"
    else:
        effect = "ties or merges nothing"
    note = f"note: matches no net, so it {effect}: {named}."
    return f"{note}\n{port_note}" if port_note else note


@query.command("clock-domains")
@_db_option
@_json_option
def clock_domains_cmd(db_path: Path | None, as_json: bool) -> None:
    """Report clock domains: clock nets, their processes and signals.

    Domains come from CLOCKED_BY edges (sensitivity-list evidence = 1.0,
    name heuristics = 0.4) with clock nets alias-merged across the
    hierarchy through single-identifier port connections and through
    whole-net continuous assigns on clock paths (``assign clk_o = clk_i;``,
    not inside an if/case generate branch).

    Answered from the bounded out-of-core summary (never a full graph load), so
    each domain reports its clock net name, aliases, and process/signal counts.
    """
    try:
        payload = _query(db_path).clock_domains()
    except SchemaVersionError as exc:
        raise CliError(str(exc)) from exc
    if as_json:
        _emit_json(payload)
        return
    domains = payload["domains"]
    if not domains:
        click.echo("no clocked processes found")
        return
    notes = (_cdc_unread_note(payload), _cdc_macro_note(payload), _cdc_degraded_warning(payload))
    for warning in filter(None, notes):
        click.echo(warning)
    for domain in domains:
        label = domain["clock"]
        # Absent `aliases` means the net goes by its clock name only (#207).
        aliases = [n for n in domain.get("aliases", ()) if n != domain["clock"]]
        if aliases:
            label += " (= " + ", ".join(aliases) + ")"
        confidence = domain["min_confidence"]
        marker = "" if confidence >= 0.8 else f"  [~{confidence:.1f}]"
        if domain.get("collapsed"):
            marker += "  [collapsed]"
        click.echo(f"{label}{marker}")
        if "declarations" in domain:
            # One clock declared under several tops, folded (#210): every
            # declaration, with the instance paths of a per-instance copy.
            click.echo(f"    declared under several tops ({len(domain['declarations'])}):")
            for decl in domain["declarations"]:
                where = (
                    f"  in: {_instance_list(decl['instances'], decl['instance_count'])}"
                    if decl.get("instances")
                    else ""
                )
                click.echo(f"      {decl['qualified_name']}{where}")
        elif domain.get("instances"):
            # One entry per declaration (#193): the copies of a net inside a
            # module analysed per instance are listed by instance path.
            click.echo(f"    declared: {domain['qualified_name']}")
            click.echo(
                f"    in: {_instance_list(domain['instances'], domain.get('instance_count', 0))}"
            )
        click.echo(f"    processes: {domain['process_count']}")
        click.echo(f"    signals driven: {domain['signal_count']}")
        # Clocks gated from this one (#216): members of this domain, not aliases.
        for gate in domain.get("gated", ()):
            times = f" x{gate['count']}" if gate.get("count", 1) > 1 else ""
            click.echo(f"    gated: {gate['clock']} from {gate['from']} via {gate['via']}{times}")
    # The evidence goes in one trailing block, not under each domain: several
    # unrelated domains routinely share a representative name (`clk`), so a
    # per-domain lookup keyed on that name would attach the same ports to all
    # of them. These are the sites to review in the RTL.
    collapses = payload.get("alias_collapses", [])
    if collapses:
        click.echo("\ncollapsed aliasing — each port below merged distinct nets:")
        for collapse in collapses:
            # Qualified names: a collapsed domain's aliases are the *callee's*
            # formal port names, which match none of the design's own nets.
            click.echo(f"    {collapse['port']}  binds  " + ", ".join(collapse["nets"]))
    contexts = payload.get("instance_contexts", [])
    if contexts:
        # Resolved, not degraded (#180): these modules are instantiated on more
        # than one clock and were analysed once per instance path.
        click.echo("\nanalysed per instance (instantiated on more than one clock):")
        for ctx in contexts:
            more = ctx.get("instance_count", len(ctx["instances"])) - len(ctx["instances"])
            tail = f"  (+{more} more)" if more > 0 else ""
            click.echo(f"    {ctx['module']}  in  " + ", ".join(ctx["instances"]) + tail)


@query.command("reset-tree")
@_db_option
@_json_option
def reset_tree_cmd(db_path: Path | None, as_json: bool) -> None:
    """Report reset nets and the processes they reset.

    Answered from the bounded out-of-core scan (RESETS edges + net aliases), never
    a full graph load; each net is labelled by name (the reset processes' qualified
    names are resolved with a bounded lookup). Reset nets alias like clock nets:
    through single-identifier port connections, whole-net continuous assigns on
    reset paths (``assign rst_o = rst_i;``, not inside an if/case generate
    branch), and per instance for a module instantiated on several resets.
    """
    q = _query(db_path)
    try:
        groups = q.reset_tree()
    except SchemaVersionError as exc:
        raise CliError(str(exc)) from exc
    if as_json:
        _emit_json(groups)
        return
    if not groups:
        click.echo("no resets found")
        return
    proc_names = q.qualified_names(
        [proc for g in groups for proc in g["process_ids"]] + [g["reset_id"] for g in groups]
    )
    heads = Counter(g["reset_names"][0] for g in groups)
    for group in groups:
        names = group["reset_names"]
        label = names[0]
        aliases = [n for n in names if n != names[0]]
        if aliases:
            label += " (= " + ", ".join(aliases) + ")"
        flavor = "async" if group["is_async"] else "sync (name heuristic)"
        conf = group["min_confidence"]
        marker = "" if conf >= 0.8 else f"  [~{conf:.1f}]"
        if group.get("collapsed"):
            # Same aliasing fault as the clock report: this group merges reset
            # nets that only a shared formal port connects (#176).
            marker += "  [collapsed]"
        click.echo(f"{label}  {flavor}{marker}")
        if group.get("instances") or heads[names[0]] > 1:
            # Several unrelated nets share a name (`rst_n` under every
            # testbench), and a net inside a module analysed per instance is
            # one entry per declaration (#201): say which net this is.
            click.echo(f"    declared: {proc_names.get(group['reset_id'], group['reset_id'])}")
        if group.get("instances"):
            click.echo(f"    in: {_instance_list(group['instances'], group['instance_count'])}")
        for proc in group["process_ids"]:
            click.echo(f"    resets {proc_names.get(proc, proc)}")


@query.command("cdc")
@_db_option
@_json_option
@click.option(
    "--all",
    "list_all",
    is_flag=True,
    help="List every crossing, not the top 50 of the stored summary (#825).",
)
@click.option(
    "--by-destination",
    is_flag=True,
    help="One finding per destination register, listing the crossings into it and "
    "their source registers (#824).",
)
def cdc_cmd(db_path: Path | None, as_json: bool, list_all: bool, by_destination: bool) -> None:
    """Report clock-domain-crossing suspects.

    A suspect is a signal driven in one domain and read by a process in
    another. Each is classified (#190): ``sync=<kind>/<stages>@<confidence>``
    names a recognized synchronizer (n_flop, gray, handshake, async_fifo),
    ``UNSYNCHRONIZED`` marks none or an unsafe one (multi_bit_n_flop: a bus synchronized bit by
    bit), with the reason for none (#203): ``UNSYNCHRONIZED(logic_before_sync:
    <driving process>)``, ``logic_in_chain``, ``no_synchronizer`` or
    ``unknown``; unsynchronized crossings are listed first. Review each finding (this
    is a report, not a gate; the exit code is always 0).

    One line per distinct crossing (#193): a crossing inside a module analysed
    per instance is listed once with the instance paths it occurs at, its
    domains named by that module's own clock nets (shown in parentheses).
    ``[ifdef alternative]`` marks a crossing that exists only in an `` `ifdef ``
    branch kept by both-branches mode; when the selected branch synchronizes
    the same crossing it is not counted as unsynchronized.

    Answered from the bounded out-of-core summary (the top 50 entries), never a
    full graph load. ``--all`` lists every entry: it recomputes the summary
    from the database (still no full graph load), so it takes as long as the
    clock part of a build.

    Each crossing names its source registers (those of the launch clock whose
    values reach it) and destination registers (those the reader loads from it)
    on a ``registers:`` line (#824). ``--by-destination`` groups the crossings
    by destination register instead: one finding per register, with every
    source register that reaches it.
    """
    query = _query(db_path)
    try:
        payload = query.clock_domains(capped=False) if list_all else query.clock_domains()
    except SchemaVersionError as exc:
        raise CliError(str(exc)) from exc
    suspects = payload["cdc_suspects"]
    if as_json:
        # Bare suspect list: the caller asked for the crossings, and the
        # degraded verdict lives in `query clock-domains --json`.
        _emit_json(_by_destination(suspects) if by_destination else suspects)
        return
    unmatched = _cdc_unmatched_note(payload)
    if unmatched:
        click.echo(unmatched)
    warning = _cdc_degraded_warning(payload)
    # Crossings not listed, and why (#227 the clock-network cap, #222 case
    # analysis, #248 declared one clock): never dropped silently.
    notes = [
        n
        for n in (
            _cdc_unread_note(payload),
            _cdc_macro_note(payload),
            _cdc_capped_note(payload),
            _cdc_static_note(payload),
            _cdc_same_clock_note(payload),
        )
        if n
    ]
    if not suspects:
        # Never "no CDC suspects found" on a degraded result: that reads as a
        # clean bill of health for a design the analysis could not see (#176),
        # nor when the clock-network cap cut a crossing (#227).
        for line in [warning, *notes] if warning or notes else ["no CDC suspects found"]:
            if line:
                click.echo(line)
        return
    if warning:
        click.echo(warning)
    for note in notes:
        click.echo(note)
    if "unsynchronized_count" in payload:
        click.echo(
            f"{payload['unsynchronized_count']} of {payload['cdc_suspect_count']} "
            "suspect(s) have no recognized synchronizer"
        )
    if payload.get("quasi_static_count"):  # #827
        click.echo(
            f"note: {payload['quasi_static_count']} unsynchronized crossing(s) on [cdc] "
            "quasi_static nets are listed [quasi-static] and not counted above."
        )
    if "cdc_group_count" in payload:
        # Counts above are per instance path; the list below is one entry per
        # site (#193), with the paths it occurs at.
        click.echo(
            f"{payload['cdc_group_count']} distinct crossing(s), "
            f"{payload['unsynchronized_group_count']} unsynchronized"
            + (
                f"; {payload['conditional_excluded_count']} `ifdef-alternative "
                "occurrence(s) not counted (synchronized in the selected branch)"
                if payload.get("conditional_excluded_count")
                else ""
            )
        )
    if payload.get("cdc_suspects_truncated"):
        # The list is capped (#207); unsynchronized crossings are listed
        # first, chosen across launch processes (#234) and (clock pair,
        # reason) groups (#217).
        omitted = payload.get("cdc_suspects_omitted", {})
        click.echo(
            f"listing {len(suspects)} crossing(s), spread over clock pairs"
            " (`query cdc --all` lists every one)" + ("; not listed:" if omitted else "")
        )
        for group, n in omitted.items():
            click.echo(f"    {n:4} x {group}")
    readers = query.qualified_names([s["reader_id"] for s in suspects])
    if by_destination:
        _print_by_destination(suspects, readers)
        return
    launchers = query.qualified_names(
        [s["driver_id"] for s in suspects if s.get("waived_launchers")]
    )
    for s in suspects:
        location = f"{s['file']}:{s['line']}" if s["file"] else "?"
        # A crossing recovered per instance (#180) names the instance paths it
        # occurs at (#193); the reader's qualified name alone is shared by
        # every copy. A summary written before #193 has one `reader_instance`.
        if s.get("instances"):
            where = "  in " + _use_list(s)
        elif s.get("reader_instance"):
            where = f"  in {s['reader_instance']}"
        else:
            where = ""
        scope = f" ({s['scope']})" if s.get("scope") else ""
        click.echo(
            f"{s['signal_name']:24} {s['driver_domain']} -> {s['reader_domain']}{scope}"
            f"  read by {readers.get(s['reader_id'], s['reader_id'])}{where}"
            f"  {location}  confidence={s['confidence']:.1f}  {_sync_label(s)}"
            f"{_branch_label(s)}{_lookers_label(s)}"
            + ("  [SDC: declared async]" if s.get("declared_async") else "")
            # SDC declares the clocks asynchronous, yet no synchronizer (#276).
            + (f"  [ifdef: with {s['only_with']}]" if s.get("only_with") else "")  # #639
            + ("  [quasi-static]" if s.get("quasi_static") else "")  # #827
        )
        if s.get("waived_launchers"):
            # A false path covers some of the launching registers only (#517).
            regs = s["waived_launchers"]
            named = _instance_list(regs, s.get("waived_launcher_count", len(regs)))
            timed = launchers.get(s["driver_id"], s["driver_id"])
            click.echo(f"    SDC waives only the paths launched by {named}, not by {timed}")
        if s.get("source_registers") or s.get("destination_registers"):
            click.echo(f"    registers: {_registers_label(s)}")  # #824
        if s.get("sources"):
            # The equal uses of one synchronizer cell (#656).
            named = _instance_list(s["sources"], s.get("source_count", len(s["sources"])))
            click.echo(f"    from: {named}")
        if s.get("clock_pairs"):
            # The real clocks a scoped crossing connects, by declaration (#196).
            pairs = ", ".join(f"{pair} ({n})" for pair, n in s["clock_pairs"].items())
            more = " (+ more)" if s.get("clock_pairs_truncated") else ""
            click.echo(f"    clocks: {pairs}{more}")


def _register_list(s: dict[str, Any], key: str, count_key: str) -> str:
    """The registers of *key* in a CDC entry (#824), ``?`` when none is known."""
    regs = s.get(key) or []
    return _instance_list(regs, s.get(count_key, len(regs))) if regs else "?"


def _registers_label(s: dict[str, Any]) -> str:
    """``src -> dst`` of a CDC entry's registers (#824)."""
    return (
        _register_list(s, "source_registers", "source_register_count")
        + " -> "
        + _register_list(s, "destination_registers", "destination_register_count")
    )


def _by_destination(suspects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The CDC entries grouped by destination register (#824): one group per
    register (those with the most unsynchronized crossings first, then the most
    crossings, then by name), with the union of the source registers of its
    crossings and the crossings, in listing order; an entry with no known destination register is
    in a last group whose ``destination_register`` is ``None``, so none is lost.
    An entry into several registers is in each of their groups."""
    groups: dict[str | None, list[dict[str, Any]]] = {}
    for s in suspects:
        for reg in s.get("destination_registers") or [None]:
            groups.setdefault(reg, []).append(s)
    from hdl_kgraph.graph.summary import counts_unsynchronized

    def rank(reg: str) -> tuple[int, int, str]:
        members = groups[reg]
        return (-sum(1 for s in members if counts_unsynchronized(s)), -len(members), reg)

    named: list[str] = sorted((k for k in groups if k is not None), key=rank)
    order: list[str | None] = [*named, *([None] if None in groups else [])]
    return [
        {
            "destination_register": reg,
            "source_registers": sorted(
                {r for s in groups[reg] for r in s.get("source_registers") or ()}
            ),
            "crossings": groups[reg],
        }
        for reg in order
    ]


def _print_by_destination(suspects: list[dict[str, Any]], readers: dict[str, str]) -> None:
    """``query cdc --by-destination`` (#824): a finding per destination register,
    then its crossings, one line each, unsynchronized ones marked as in the
    default listing."""
    from hdl_kgraph.graph.summary import counts_unsynchronized

    for group in _by_destination(suspects):
        crossings = group["crossings"]
        unsync = sum(1 for s in crossings if counts_unsynchronized(s))
        reg = group["destination_register"] or "(destination register not known)"
        sources = ", ".join(group["source_registers"]) or "?"
        click.echo(
            f"{reg}  <- {sources}  {len(crossings)} crossing(s)"
            + (f", {unsync} unsynchronized" if unsync else "")
        )
        for s in crossings:
            click.echo(
                f"    {s['signal_name']:20} {s['driver_domain']} -> {s['reader_domain']}"
                f"  read by {readers.get(s['reader_id'], s['reader_id'])}"
                f"  from {_register_list(s, 'source_registers', 'source_register_count')}"
                f"  {_sync_label(s)}"
            )


@query.command("rdc")
@_db_option
@_json_option
def rdc_cmd(db_path: Path | None, as_json: bool) -> None:
    """Report reset-domain crossings (#225, #238).

    An asynchronous reset launched by registers of one clock domain, through
    any depth of logic, that resets flops of another domain with no reset
    synchronizer (2-flop async assert / sync de-assert) re-timing it there;
    and a synchronous reset launched two or more combinational processes
    away, which the CDC report does not follow (``sync_reset_no_synchronizer``).
    Kept apart from the CDC report and its counts. One line per reason and set
    of launching registers that reach the same flops through the same resets:
    ``no_synchronizer``, ``sync_in_other_domain`` (synchronized, but to the
    launch domain) or ``logic_after_sync`` (logic after a synchronizer of the
    flops' domain mixes the foreign launcher in), marked AMBIGUOUS when a
    launcher or flop is clocked by several domains, the launch -> reset clocks,
    the launchers, the resets, how many flops, and the shortest path's depth
    and first process. Then the data paths between flops of one clock under
    different asynchronous resets, where the source's reset does not also
    reset the reader (#823): one line per pair of registers, with the resets
    on either side, the nets read and the first process on the way. Review
    each finding (the exit code is always 0).

    Answered from the bounded out-of-core summary (the first 20 entries).
    """
    query = _query(db_path)
    try:
        payload = query.clock_domains()
    except SchemaVersionError as exc:
        raise CliError(str(exc)) from exc
    keys = {k: v for k, v in payload.items() if k.startswith("rdc_")}
    if as_json:
        _emit_json(keys)
        return
    unmatched = _cdc_unmatched_note(payload)
    if unmatched:
        click.echo(unmatched)
    for warning in filter(None, (_cdc_unread_note(payload), _cdc_macro_note(payload))):
        click.echo(warning)
    entries = keys.get("rdc_crossings", [])
    if not entries:
        if not keys.get("rdc_data_crossings"):
            click.echo("no reset-domain crossings found")
        _rdc_not_listed(keys)
        _rdc_data(keys)
        return
    click.echo(
        f"{keys['rdc_count']} reset-domain crossing(s), "
        f"{keys['rdc_flop_count']} flop(s) reset from another domain"
    )
    _rdc_not_listed(keys)
    if keys.get("rdc_crossings_truncated"):
        click.echo(f"listing {len(entries)}; not listed:")
        for why, n in keys.get("rdc_crossings_omitted", {}).items():
            click.echo(f"    {n:4} x {why}")
    for e in entries:
        launchers = ", ".join(e["launchers"])
        if e["launcher_count"] > len(e["launchers"]):
            launchers += f" (+{e['launcher_count'] - len(e['launchers'])} more)"
        if e.get("launcher_instances"):
            launchers += " in " + _instance_list(
                e["launcher_instances"], e["launcher_instance_count"]
            )
        resets = ", ".join(e["resets"])
        if e["reset_count"] > len(e["resets"]):
            resets += f" (+{e['reset_count'] - len(e['resets'])} more)"
        path = f"depth {e['depth']}" + (f" via {e['via']}" if e.get("via") else "")
        mark = " AMBIGUOUS(multi-clock)" if e.get("ambiguous") else ""
        if e.get("declared_async"):  # SDC declares the clocks asynchronous (#276)
            mark += " [SDC: declared async]"
        if e.get("only_with"):  # a clock or reset of an `ifdef branch (#639)
            mark += f" [ifdef: with {e['only_with']}]"
        click.echo(
            f"UNSYNCHRONIZED({e['why']}){mark}  "
            f"{', '.join(e['launch_domains'])} -> {', '.join(e['reset_domains'])}"
        )
        click.echo(f"    launched by {launchers}")
        click.echo(f"    resets {resets}: {e['flop_count']} flop(s), {path}")
    _rdc_data(keys)


def _rdc_data(keys: dict[str, Any]) -> None:
    """The data paths between flops of one clock under different asynchronous
    resets (#823), two lines each, and those ``[rdc] implies`` hides."""
    entries = keys.get("rdc_data_crossings", [])
    if keys.get("rdc_data_implied_count"):
        click.echo(
            f"{keys['rdc_data_implied_count']} data path(s) not listed: [rdc] implies "
            "declares their source resets assert the reader's"
        )
    if not entries:
        return
    click.echo(
        f"{keys['rdc_data_count']} data path(s) between flops of one clock under "
        "different asynchronous resets"
    )
    if keys.get("rdc_data_crossings_truncated"):
        click.echo(f"listing {len(entries)}")
    for e in entries:
        signals = ", ".join(e["signals"])
        if e.get("signal_count"):
            signals += f" (+{e['signal_count'] - len(e['signals'])} more)"
        via = f" via {e['via']}" if e.get("via") else ""
        click.echo(
            f"RESET_DATA({', '.join(e['source_resets'])} -> {', '.join(e['reader_resets'])})"
            f"  {e['clock']}"
        )
        held = f"  [qualified by {e['qualifier']}]" if e.get("qualifier") else ""
        click.echo(f"    {e['launcher']} -> {e['reader']} reads {signals}{via}{held}")
        if e.get("instances"):
            more = e["instance_count"] - len(e["instances"])
            click.echo(f"    in {', '.join(e['instances'])}" + (f" (+{more} more)" if more else ""))


def _rdc_not_listed(keys: dict[str, Any]) -> None:
    """The RDC counts kept out of the list (#222, #238), one line each."""
    if keys.get("rdc_ambiguous_count"):
        click.echo(
            f"{keys['rdc_ambiguous_count']} involve a multi-clock launcher or flop "
            "(marked AMBIGUOUS)"
        )
    if keys.get("rdc_suppressed_count"):
        click.echo(
            f"{keys['rdc_suppressed_count']} declared safe by SDC "
            "(set_false_path / set_clock_groups), not listed"
        )
    if keys.get("rdc_static_suppressed_count"):
        click.echo(
            f"{keys['rdc_static_suppressed_count']} hidden by case-analysis ties, not listed"
        )


def _use_list(suspect: dict[str, Any]) -> str:
    """The listed uses of a CDC entry (#197), marked when truncated, and its
    occurrence count. A summary written before #197 lists the first paths of
    its occurrences and has no truncation mark: the count still says how many."""
    text = ", ".join(suspect["instances"])
    if suspect.get("instances_truncated"):
        text += " (+ more)"
    count = suspect.get("occurrence_count", 1)
    return text + (f"  [{count} occurrences]" if count > 1 else "")


def _instance_list(instances: list[str], total: int) -> str:
    """``a, b (+3 more)``: a capped instance-path list and its exact total (#193)."""
    more = total - len(instances)
    return ", ".join(instances) + (f" (+{more} more)" if more > 0 else "")


def _branch_label(suspect: dict[str, Any]) -> str:
    """The `` `ifdef``-alternative mark (#193), or nothing."""
    branch = suspect.get("conditional")
    if not branch:
        return ""
    if branch.get("alternative"):
        return f"  [ifdef alternative; selected branch: {branch['alternative']}, not counted]"
    return "  [ifdef alternative]"


def _lookers_label(suspect: dict[str, Any]) -> str:
    """The testbenches that read the synchronizer's first stage (#571), or nothing."""
    units = suspect.get("read_by_name")
    if not units:
        return ""
    more = suspect.get("read_by_name_count", len(units)) - len(units)
    listed = ", ".join(units) + (f" (+{more} more)" if more > 0 else "")
    return f"  [first stage also read by {listed} by name]"


def _sync_label(suspect: dict[str, Any]) -> str:
    """``sync=gray/2@0.8``, or ``UNSYNCHRONIZED`` with its kind or reason
    (#190, #203): ``UNSYNCHRONIZED(logic_before_sync: timer.assign@230)``."""
    sync = suspect.get("synchronizer")
    if sync is None and "synchronizer" not in suspect:
        return ""  # a summary written before #190
    if sync is None:
        reason = suspect.get("why")
        if reason is None:
            return "UNSYNCHRONIZED"  # a summary written before #203
        via = suspect.get("via")
        return f"UNSYNCHRONIZED({reason}" + (f": {via})" if via else ")")
    if is_unsynchronized(sync):
        return f"UNSYNCHRONIZED ({sync['kind']})"
    stages = "" if sync["stages"] is None else f"/{sync['stages']}"
    hint = "" if sync["evidence"] == "structure" else f" [{sync['evidence']}]"
    via = f" (via {sync['via']})" if sync.get("via") else ""  # a handshake's request (#235)
    return f"sync={sync['kind']}{stages}@{sync['confidence']:.1f}{hint}{via}"


@query.command("drivers")
@click.argument("signal")
@_db_option
@_json_option
@click.option("--readers", is_flag=True, help="List readers instead of drivers.")
@click.option("--module", default=None, help="Only signals inside this design unit.")
def drivers_cmd(
    signal: str, db_path: Path | None, as_json: bool, readers: bool, module: str | None
) -> None:
    """List what drives (or reads) signals named SIGNAL.

    Exits 1 if SIGNAL matches nothing (a negative result, not an error).

    Answered from the bounded path (only SIGNAL's nodes + their DRIVES/READS
    fanout), never a full graph load.
    """
    try:
        records = _query(db_path).signal_drivers(signal, module, readers)
    except SchemaVersionError as exc:
        raise CliError(str(exc)) from exc
    if as_json:
        _emit_json(records)
        if not records:
            # Empty is a documented negative result (exit 1), in JSON as in text —
            # matches `instances-of`; the JSON body is still emitted ([]).
            sys.exit(1)
        return
    if not records:
        verb = "reads" if readers else "drives"
        click.echo(f"nothing {verb} a signal named {signal!r}", err=True)
        sys.exit(1)
    for rec in records:
        click.echo(
            f"{rec['signal']:30} <- {rec['site_kind']} {rec['site']}"
            f"  {rec['file']}:{rec['line']}  confidence={rec['confidence']:.1f}"
        )


@query.command("uvm")
@_db_option
@_json_option
def uvm_cmd(db_path: Path | None, as_json: bool) -> None:
    """Report UVM topology: components by role, plus TEST_COVERS links.

    Classes are classified by walking their EXTENDS chain to the first
    uvm_* base (usually an unresolved stub — UVM itself is rarely parsed).

    Answered from the bounded class subgraph (never a full graph load).
    """
    try:
        payload = _query(db_path).uvm_topology()
    except SchemaVersionError as exc:
        raise CliError(str(exc)) from exc
    components = payload["components"]
    covers = payload["test_covers"]
    if as_json:
        _emit_json(payload)
        return
    if not components and not covers:
        click.echo("no UVM components or testbench tops found")
        return
    for role in uvm.ROLE_ORDER:
        members = [c for c in components if c["role"] == role]
        if not members:
            continue
        click.echo(f"{role}:")
        for c in members:
            chain = " -> ".join(c["base_chain"])
            click.echo(f"    {c['name']:28} {c['file']}:{c['line']}  ({chain})")
    if covers:
        click.echo("test coverage (name-pattern heuristic, 0.4):")
        for cover in covers:
            click.echo(f"    {cover['test']} covers {cover['dut']}")


@query.command("power-domains")
@_db_option
@_json_option
def power_domains_cmd(db_path: Path | None, as_json: bool) -> None:
    """Report UPF power domains: elements and isolation/retention strategies.

    Each ``create_power_domain`` lists its resolved element instances and the
    strategies that name it. Answered from the bounded power-domain subgraph
    (never a full graph load).
    """
    try:
        payload = _query(db_path).power_domains()
    except SchemaVersionError as exc:
        raise CliError(str(exc)) from exc
    domains = payload["domains"]
    if as_json:
        _emit_json(payload)
        return
    if not domains:
        click.echo("no UPF power domains found")
        return
    for d in domains:
        flags = " [isolated]" if any(s["kind"] == "isolation" for s in d["strategies"]) else ""
        click.echo(f"{d['name']}{flags}  {d['file']}:{d['line']}")
        for element in d["elements"]:
            click.echo(f"    element {element}")
        for strategy in d["strategies"]:
            click.echo(f"    {strategy['kind']} {strategy.get('name', '')}".rstrip())


@query.command("protocols")
@_db_option
@_json_option
def protocols_cmd(db_path: Path | None, as_json: bool) -> None:
    """Report bus/handshake protocols recognised from port-name families.

    Each module/entity/interface port group that matches an ``axi``/``axi-lite``/
    ``apb``/``ahb``/``valid-ready`` family, with its role and confidence (0.4
    partial, 0.6 complete signal set, 0.8 confirmed by a declared SV modport).
    Answered from the persisted summary or the bounded PROTOCOL subgraph.
    """
    try:
        payload = _query(db_path).protocols()
    except SchemaVersionError as exc:
        raise CliError(str(exc)) from exc
    if as_json:
        _emit_json(payload)
        return
    groups = payload["protocols"]
    if not groups:
        click.echo("no protocols recognised")
        return
    for p in groups:
        views = ", ".join(f"{m}={r}" for m, r in p["modports"].items())
        role = f"{p['role']} [{views}]" if views else p["role"]
        label = f"{p['unit']}.{p['name']}"
        click.echo(
            f"{label:32} {p['family']:12} {role:10} [{p['confidence']}]  {p['file']}:{p['line']}"
        )
        if p["missing"]:
            click.echo(f"    missing: {', '.join(p['missing'])}")
    if payload["truncated"]:
        shown = len(groups)
        click.echo(f"... {payload['protocol_count'] - shown} more (use --json for counts)")


@query.command("subsystems")
@_db_option
@_json_option
def subsystems_cmd(db_path: Path | None, as_json: bool) -> None:
    """Report the design's subsystems and how they relate.

    A subsystem is a direct child instance of a top-level unit, sized by its
    sub-tree; relations between siblings are ``connected`` (shared data net),
    ``shared_clock``/``shared_reset`` (bound to the same clock/reset net) and
    ``shared_protocol`` (same protocol family), with confidence and weight.
    Answered from the persisted summary or a bounded structural scan.
    """
    try:
        payload = _query(db_path).subsystems()
    except SchemaVersionError as exc:
        raise CliError(str(exc)) from exc
    if as_json:
        _emit_json(payload)
        return
    subs = payload["subsystems"]
    if not subs:
        click.echo("no subsystems (no top-level unit instantiates a module or entity)")
        return
    for s in subs:
        flag = " [?]" if s["unresolved"] else ""
        click.echo(
            f"{s['id']:32} {s['unit']}{flag}  units={s['unit_count']} "
            f"instances={s['instance_count']} depth={s['depth']} "
            f"relations={s['relation_count']}  {s['file']}:{s['line']}"
        )
    if payload["relations"]:
        click.echo("relations:")
    for r in payload["relations"]:
        via = ", ".join(r["via"])
        click.echo(
            f"  {r['a']} -- {r['b']}  {r['kind']} x{r['weight']} [{r['confidence']}]  via {via}"
        )
    if payload["truncated"]:
        click.echo(
            f"... lists capped: {payload['subsystem_count']} subsystem(s), "
            f"{payload['relation_count']} relation(s) in total"
        )
    if payload["high_fanout_skipped"]:
        click.echo(
            f"({payload['high_fanout_skipped']} net(s)/famil(ies) shared by too many "
            "subsystems were not expanded into pairwise relations)"
        )


@query.command("unresolved")
@_db_option
@_json_option
def unresolved(db_path: Path | None, as_json: bool) -> None:
    """List unresolved stub nodes and who references them.

    Answered from the bounded path (scans for unresolved nodes + hydrates only
    their referrer edges), never a full graph load.
    """
    try:
        stubs = _query(db_path).unresolved_stubs()
    except SchemaVersionError as exc:
        raise CliError(str(exc)) from exc
    if as_json:
        _emit_json(stubs)
        return
    if not stubs:
        click.echo("no unresolved references")
        return
    for stub in stubs:
        click.echo(f"{stub['kind'].value}:{stub['name']}")
        for referrer in stub["referrers"]:
            click.echo(f"    <- {referrer}")
