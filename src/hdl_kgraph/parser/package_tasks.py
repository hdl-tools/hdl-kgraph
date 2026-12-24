"""What pass 1 keeps of a package task for the calls in other files (#284)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NamedTuple

from hdl_kgraph.parser.positional import Branches, read_branches


class PackageTask(NamedTuple):
    """One declaration of a package task that a call in another file may inline."""

    text: str  # its ``inline_source``
    #: The `` `ifdef `` branches it is in: a compile has it if it reads them (#575).
    branches: Branches = ()

    @classmethod
    def of(cls, attrs: Mapping[str, Any]) -> PackageTask:
        """That of a TASK node with the *attrs*, which hold an ``inline_source``."""
        return cls(attrs["inline_source"], read_branches(attrs.get("branches")))
