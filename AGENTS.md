# AGENTS.md

Guidance for AI coding agents (and humans) working in this repository. It
complements [CONTRIBUTING.md](CONTRIBUTING.md); where the two overlap, both
apply.

hdl-kgraph builds an SQLite property graph from SystemVerilog/Verilog/VHDL
(plus SDC/XDC, UPF, Tcl and other build inputs), and exposes it through a CLI
and an MCP server. It also runs analyses on that graph: clocks, resets, CDC and
RDC, lint, and metrics.

## The rule: every fix ships with its own regression check

**Each new fix must come with its own tests (and, where it fits, a lint or
type check) that fail without the fix and pass with it, so the bug cannot
silently come back.**

- Reproduce the bug first: on `main`, with the smallest self-contained input
  that shows it. Put that input in `tests/fixtures/<topic>/` (one subfolder per
  topic; fixtures are data and are not linted), and write a test that fails on
  `main`.
- Then fix it, and keep the test. A fix without a test that pins its behaviour
  is not done.
- Test the boundary, not only the happy path. Cover the case that was wrong,
  the nearest case that must stay unchanged, and any warning or
  `unmatched_names` entry the fix adds or removes. Assert exact warning text
  when users see it.
- If the bug was in an analysis that both builders compute (see
  [Invariants](#invariants)), add the fixture to the NetworkX/SQL parity sets.
  If it involves incremental `update`, add a case to the update == build
  tests.
- If a class of mistake can be caught statically (a type, a missing branch,
  an unused value), prefer tightening `mypy`/`ruff` or adding an assertion over
  relying on review.
- Never skip, `xfail` or loosen an existing test to make a change pass. If a
  test's expectation really changes, update it in the same commit and say why
  in the commit message and the PR.

## Setup and checks

```bash
uv sync --frozen --extra dev --extra mcp --extra watch --extra enrich --extra layout
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen mypy
uv run --frozen python -m pytest -q
```

- All four checks must pass before every push. CI runs them on Python
  3.10–3.13 (plus macOS and Windows on 3.12) with an 85% branch-coverage
  gate, so new code needs tests that reach its branches. On Windows four jobs
  share the tests; `TEST_SHARD=2/4 pytest` runs the part of the second one.
- `pip install -e .[dev,mcp,watch,enrich,layout]` works too if you don't use
  `uv`.
- Don't commit `uv.lock` changes unless the PR is about dependencies.

## Layout

| Path | What lives there |
|---|---|
| `src/hdl_kgraph/parser/` | Pass 1: per-file extraction (SV, VHDL, Tcl/SDC/XDC, UPF, C, Python, Perl, filelists). No cross-file resolution here. |
| `src/hdl_kgraph/graph/builder.py` | Pass 2: the linker that resolves cross-file references. Every cross-file edge gets a confidence score (see `schema.py`). |
| `src/hdl_kgraph/graph/` | Analyses on the NetworkX graph: `clocks.py` (clock domains, CDC, SDC handling), `rdc.py`, `synchronizers.py`, `lint.py`, `metrics.py`, … |
| `src/hdl_kgraph/storage/` | SQLite store, the IR codec, and the **SQL twins** of the analyses (`summaries.py`), used for out-of-core reads and bounded updates. |
| `src/hdl_kgraph/pipeline.py`, `incremental.py`, `watch.py` | `build`, incremental `update`, and `watch`. |
| `src/hdl_kgraph/cli/`, `mcp/` | Command-line interface and MCP server. |
| `src/hdl_kgraph/schema.py` | The graph schema: the project's contract. |
| `tests/` | Tests; inputs in `tests/fixtures/<topic>/`. |
| `docs/` | User docs (`usage/`), internals (`internals/`), measurements (`scale/`). |

## Invariants

These hold for every change. Each one has tests that enforce it; extend them
when you add behaviour.

- **NetworkX == SQL.** Every stored summary is computed by both the NetworkX
  builder and its SQL twin, and the two must agree byte for byte. Change both
  together, preferably through a shared helper. Add new fixtures to
  `_FIXTURE_SETS` in `tests/test_summaries_sql.py`.
- **update == build.** An incremental `update` must produce exactly what a
  full `build` produces. Cover new behaviour with a case in
  `tests/test_incremental_equivalence.py`, including an edit that flips the
  result (for example, renaming a port that an SDC guard checks).
- **Parsers stay pass 1.** Cross-file logic belongs in the linker or the
  analyses, never in a parser.
- **Schema and payload stability.**
  - New node or edge kinds are fine. Changing what an existing one means needs
    an issue first.
  - Follow [schema-migrations.md](docs/internals/schema-migrations.md): prefer
    additive changes that need no `SCHEMA_VERSION` or IR-codec bump, and
    record each change there.
  - New payload keys go last and are present only when non-empty, so existing
    payloads stay byte-identical.
- **Err on the side of reporting.** When the analysis can't read something
  (an unsupported SDC form, an unresolved name), it keeps the finding listed and
  warns. It never silently suppresses.

## Docs and changelog

- Any user-visible change gets a bullet under `[Unreleased]` in
  [CHANGELOG.md](CHANGELOG.md). CI enforces this for PRs that touch `src/`;
  use the `skip-changelog` label only for internal or docs-only PRs.
- Update the user doc the change affects: `docs/usage/analyses.md` for
  analysis behaviour, and `docs/usage/mcp.md` if an MCP payload changes.
- When a change affects analysis results on a real design, record the
  before/after numbers in `docs/scale/benchmarks.md`. If nothing changes,
  say that too.

## Commits and pull requests

- One issue per branch and PR; keep the diff focused on that issue.
- Use merge commits to bring `main` into a branch. Don't rebase, amend or
  force-push shared branches. When two PRs touch the same lines, merge `main`
  in and keep both changes.
- PR descriptions follow
  [`.github/PULL_REQUEST_TEMPLATE.md`](.github/PULL_REQUEST_TEMPLATE.md),
  link the issue (`Closes #N`), and say which tests pin the fix.
- Don't put credentials, internal hostnames or model identifiers in code,
  commits or PRs.
