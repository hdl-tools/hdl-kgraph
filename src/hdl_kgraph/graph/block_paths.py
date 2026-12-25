"""Pass 2's reading of an SDC object that names a net or register in a
generate block (#476).

A timing tool names such a net with its block: ``gg.a_q`` for the ``a_q`` that
``begin : gg`` of the top level declares, ``u/gg.a_q`` for that of the instance
``u``, ``u/gg[*].a_q`` for every iteration of a loop. :class:`BlockPaths` reads
an object so, before the linker's own readers look for the nets outside any
block. It takes the spellings they take for the path to an instance: ``/``,
``.``, Quartus ``:`` or the file's separator between the steps, an unnamed block
by its ``genblk<n>`` name, a flattened name (``u_gg_a_q``, ``gg_a_q_reg/Q``) and
a glob.

A name binds less rather than more:

- a net or instance called so as written wins, and ``gg.a_q`` names neither the
  net in the block nor the SV escaped ``\\gg.a_q`` if a design has both;
- a flattened name that also reads another way names neither (#351);
- one iteration of a loop (``gg[0].a_q``) names nothing: the graph holds the net
  of all iterations as one. Nor does the loop without an index (#427).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from itertools import product
from typing import TYPE_CHECKING, Any, NamedTuple

from hdl_kgraph.graph.builder import (
    _CONSTRAINS_QUERY_KINDS,
    CONFIDENCE_AMBIGUOUS,
    CONFIDENCE_RESOLVED,
    CONFIDENCE_UNIQUE_MATCH,
    MAX_CELL_PATHS,
    _cell_steps,
    _element_attrs,
    _every_copy,
    _folds,
    _has_glob,
    _implicit_name,
    _is_glob_name,
    _is_glob_step,
    _is_vector,
    _pin_leaf,
    _Selects,
    _shown_step,
)
from hdl_kgraph.graph.clocks import (
    BLOCK_NET_QUERY,
    BLOCK_REGISTER_QUERY,
    REGISTER_QUERY,
    register_any_case,
    register_cell,
    register_net,
    register_of_vector,
    register_role,
    sdc_step_matches,
    split_sdc_path,
)
from hdl_kgraph.graph.name_globs import register_glob
from hdl_kgraph.names import vhdl_name
from hdl_kgraph.parser.base import UnresolvedRef
from hdl_kgraph.schema import Node

if TYPE_CHECKING:
    import re

    from hdl_kgraph.graph.builder import _Linker
    from hdl_kgraph.graph.name_globs import CellGlob

#: The steps of a path, as :func:`_cell_steps` reads them.
_Steps = list[tuple[str, str]]
#: A net an object names: its id, the instances above its unit (outermost first)
#: and the elements the path selects of them.
_Bound = tuple[str, tuple[str, ...], _Selects]


class _Block(NamedTuple):
    """The nets that one generate block declares."""

    unit: str
    vhdl: bool
    #: One of them, for the blocks around it.
    node: Node
    nets: list[Node]


class _Object(NamedTuple):
    """An SDC object as a path to a net."""

    path: _Steps
    #: The net's name, or a glob.
    leaf: str
    #: The register cell that is named, if it is no net.
    cell: re.Match[str] | None
    #: The rest of the object, after the net's name: a bit, a register's suffix
    #: and pin.
    rest: str
    #: Its :func:`register_role`.
    role: str | None = None
    #: The register cell, where that is a glob (#705).
    glob: CellGlob | None = None


class BlockPaths:
    """The nets and registers in generate blocks an SDC object names, bound by
    CONSTRAINS edges of *linker*."""

    def __init__(self, linker: _Linker) -> None:
        self._linker = linker
        blocks: dict[tuple[str, tuple[int, ...]], _Block] = {}
        for net in linker._block_signals():
            node = linker.node_obj[net]
            unit, vhdl = linker._unit_name(net)
            key = (linker._enclosing_unit_id(net) or "", tuple(node.attrs.get("blocks") or ()))
            blocks.setdefault(key, _Block(unit, vhdl, node, [])).nets.append(node)
        #: By the name of the innermost block, a VHDL one as pass 1 stores it.
        self._blocks: dict[str, list[_Block]] = defaultdict(list)
        labels: tuple[set[str], set[str]] = (set(), set())
        for _key, block in sorted(blocks.items()):
            names = _block_names(block.node)
            self._blocks[names[-1]].append(block)
            labels[block.vhdl].update(filter(None, names))
        #: What a step of a flattened name may be (:meth:`_Linker._flat_steps`).
        self._names: tuple[frozenset[str], frozenset[str]] = frozenset(), frozenset()
        if blocks:
            known, known_vhdl = linker._known_steps()
            self._names = known | labels[0], known_vhdl | set(map(vhdl_name, labels[1]))

    def resolve(self, ref: UnresolvedRef, query: str, sep: str) -> bool:
        """Bind the object *ref* to the nets in generate blocks that it names.
        True when it is read, so that no other reader is to look at it."""
        if not self._blocks or query not in ("nets", "pins", "cells"):
            return False
        for obj in self._objects(ref, query, sep):
            pairs = self._pairs(obj, obj.path)
            if pairs:
                outside = self._outside(obj, obj.path, query)
                globs = any(_is_glob_step(name) for name, _selects in obj.path)
                if globs and outside and obj.glob is not None:
                    continue
                if globs and outside:
                    return False  # the nets outside blocks are what a glob means
                self._emit(ref, obj, pairs, obj.path)
                if obj.glob is not None:
                    continue  # it names instances too
                return not outside  # both, of two units: see `low_objects`
            if done := self._flattened(ref, obj, query, sep):
                return done
        return False

    def _objects(self, ref: UnresolvedRef, query: str, sep: str) -> list[_Object]:
        """The ways *ref* reads as a path to a net: a register's cell or pin, and
        a net; none for a name some net has as written, with its ``.``."""
        linker = self._linker
        name = ref.target_name
        steps = _cell_steps(name, sep=sep) or [(name, "")]
        if not all(step for step, _selects in steps):
            return []
        parts = split_sdc_path(name, sep)
        last = _pin_leaf(parts[-1])
        out: list[_Object] = []
        src = linker.node_obj.get(ref.src_id)
        role = None
        if src is not None:
            role = register_role(src.kind, src.attrs, str(ref.attrs.get("role", "")))
        plain = "/".join(step + selects for step, selects in steps)
        if role is not None and register_net(query, plain, role) is not None:
            at = len(steps) - (1 if query == "cells" else 2)
            cell = "".join(steps[at])
            match = register_cell(cell)
            whole = parts[-1 if query == "cells" else -2].removesuffix(cell)
            if (
                match is not None
                and not self._escaped(whole + match["stem"])
                and not linker._path_chains(steps[: at + 1])
            ):
                pin = f"/{''.join(steps[-1])}" if query == "pins" else ""
                rest = cell[len(match["stem"]) :] + pin
                out.append(_Object(steps[:at], match["stem"], match, rest, role))
        elif role is not None and (glob := register_glob(query, plain, role)) is not None:
            at = len(steps) - (1 if query == "cells" else 2)
            if at >= 0:
                out.append(_Object(steps[:at], "".join(steps[at]), None, "", role, glob))
        if query != "cells":
            kinds = _CONSTRAINS_QUERY_KINDS[query]
            if "." not in last or not (linker._defined(kinds, last) or self._escaped(last)):
                out.append(_Object(steps[:-1], steps[-1][0], None, steps[-1][1]))
        return out

    def _escaped(self, name: str) -> bool:
        """Whether *name*, with its ``.``, is also that of an SV escaped net
        (``\\gg.a_q``), which a tool shows without the backslash: it may be either."""
        kinds = _CONSTRAINS_QUERY_KINDS["nets"]
        return "." in name and bool(self._linker._defined(kinds, f"\\{name}"))

    def _nets(self, block: _Block, obj: _Object, leaf: str) -> list[str]:
        """The nets of *block* the *leaf* of *obj* names."""
        if (glob := obj.glob) is not None:
            return [
                net.id
                for net in block.nets
                if glob.fits(f"{net.name}_reg", block.vhdl)
                or (glob.may_fit_bits(net.name, block.vhdl) and _is_vector(net.attrs))
            ]
        if obj.cell is not None and register_any_case(obj.cell) and not block.vhdl:
            return []  # as :meth:`_Linker._register_signals`
        return [
            net.id
            for net in block.nets
            if sdc_step_matches(net.name, leaf, block.vhdl)
            and (
                obj.cell is None
                or not register_of_vector(obj.cell)
                or _is_vector(net.attrs, obj.role)
            )
        ]

    def _pairs(self, obj: _Object, steps: _Steps, leaf: str | None = None) -> list[_Bound]:
        """The nets that *obj*, read as the path *steps* and the net *leaf*,
        names in generate blocks."""
        if not steps:
            return []
        linker = self._linker
        step = steps[-1][0]
        if _is_glob_name(step):
            found = [b for _name, blocks in sorted(self._blocks.items()) for b in blocks]
        else:
            found = [
                b for name in sorted({step, vhdl_name(step)}) for b in self._blocks.get(name, ())
            ]
        out: list[_Bound] = []
        for block in found:
            nets = self._nets(block, obj, obj.leaf if leaf is None else leaf)
            inside = nets and linker._match_blocks(block.node, steps, len(steps) - 1, block.vhdl)
            if not inside:
                continue
            at, _blocks, _loops, some = inside
            if some:
                continue  # not every iteration of a loop
            for via, selects in linker._parent_chains(block.unit, block.vhdl, steps, at):
                out += [(net, via, selects) for net in nets]
            if len(out) >= MAX_CELL_PATHS:
                return out[:MAX_CELL_PATHS]
        return out

    def _outside(
        self, obj: _Object, steps: _Steps, query: str, leaf: str | None = None
    ) -> list[tuple[str, tuple[str, ...]]]:
        """The nets outside generate blocks that *obj*, read as :meth:`_pairs`
        does, names, each with the instances above it."""
        linker = self._linker
        kinds = _CONSTRAINS_QUERY_KINDS["pins" if query == "cells" else query]
        if obj.glob is not None:
            signals = linker._unscoped(linker._registers_fitting(obj.glob))
        else:
            signals = linker._leaf_signals(kinds, obj.leaf if leaf is None else leaf)
        pairs = linker._bind_register_chains(linker._path_chains(steps), signals)
        return [(net, (*via, inst)) for net, inst, via, _selects in pairs]

    def _flattened(self, ref: UnresolvedRef, obj: _Object, query: str, sep: str) -> bool:
        """Bind *obj* read as the name a flattening tool gives a net (#351,
        #417): ``u_gg_a_q``, ``u_gg/a_q``. False if it has none of a net in a
        block, or if something has the name as written."""
        linker = self._linker
        name = ref.target_name
        if _has_glob(name.replace("[*]", "")):
            return False  # a glob does not look into blocks
        if obj.path:
            if self._outside(obj, obj.path, query):
                return False
        elif linker._leaf_signals(_CONSTRAINS_QUERY_KINDS["pins"], obj.leaf):
            return False
        if query != "cells" and linker._path_chains(_cell_steps(name, sep=sep) or [(name, "")]):
            return False  # an instance
        above: list[_Steps] = [[]]
        for step, selects in obj.path:
            ways = linker._flat_steps(step, self._names) or [[(step, "")]]
            ends = [[*way[:-1], (way[-1][0], way[-1][1] + selects)] for way in ways]
            above = [[*a, *way] for a, way in product(above, ends)][:MAX_CELL_PATHS]
        readings = [(steps, obj.leaf) for steps in above if steps != obj.path]
        for head, leaf in _folds(obj.leaf):
            ways = linker._flat_steps(head, self._names)
            readings += [([*a, *way], leaf) for a, way in product(above, ways)]
        if len(readings) >= MAX_CELL_PATHS:
            return False
        found: dict[frozenset[Any], tuple[str, _Steps, list[_Bound]]] = {}
        for steps, leaf in readings:
            shown = "/".join(_shown_step(*step) for step in steps) + f"/{leaf}{obj.rest}"
            if pairs := self._pairs(obj, steps, leaf):
                found.setdefault(frozenset(pairs), (shown, steps, pairs))
            if nets := self._outside(obj, steps, query, leaf):
                found.setdefault(frozenset(nets), (shown, steps, []))
        if not any(pairs for _shown, _steps, pairs in found.values()):
            return False
        if len(found) > 1:
            paths = sorted(shown for shown, _steps, _pairs in found.values())
            linker._record_flat_ambiguous(ref, name, paths, instance=False)
            return True
        ((_shown, steps, pairs),) = found.values()
        self._emit(ref, obj, pairs, steps)
        return True

    def _emit(
        self, ref: UnresolvedRef, obj: _Object, pairs: Iterable[_Bound], steps: _Steps
    ) -> None:
        """One edge for each of *pairs*, which the path *steps* names. Its
        ``via`` are the instances above the net's unit. A net of a unit the path
        starts in has none; its ``query`` says that the path is one of blocks, not
        of instances."""
        pairs = sorted(set(pairs), key=lambda pair: pair[:2])
        glob = _is_glob_name(obj.leaf) or _every_copy(steps)
        if len(pairs) == 1:
            confidence = CONFIDENCE_UNIQUE_MATCH if glob else CONFIDENCE_RESOLVED
        else:
            confidence = CONFIDENCE_AMBIGUOUS
        for net, via, selects in pairs:
            extra: dict[str, Any] = {}
            if via:
                if obj.cell is not None or obj.glob is not None:
                    extra["query"] = REGISTER_QUERY
                extra["via"] = list(via)
                extra.update(_element_attrs(selects))
                instances = len(_block_names(self._linker.node_obj[net]))
                if glob and not _every_copy(steps[:-instances]):
                    extra["leaf_glob"] = True  # one instance, of which it may name more nets
            else:
                net_only = obj.cell is None and obj.glob is None
                extra["query"] = BLOCK_NET_QUERY if net_only else BLOCK_REGISTER_QUERY
            self._linker._emit(ref, net, confidence, extra=extra)


def _block_names(node: Node) -> list[str]:
    """The names of the generate blocks around *node* in its unit, outermost
    first; ``""`` for an unnamed one whose IEEE 1800 §27.6 name is not known."""
    implicit = list(node.attrs.get("implicit_blocks") or ())
    return [
        str(scope).removesuffix("[]") or _implicit_name(implicit, at)
        for at, scope in enumerate(node.attrs.get("generate") or ())
    ]
