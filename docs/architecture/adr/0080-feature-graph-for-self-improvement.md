# ADR-0080: A feature graph found from the code, so every feature and every link improves

- **Status:** Accepted
- **Date:** 2026-11-23
- **Related:** ADR-0079 (evolve loop), ADR-0077 (study improvement), ADR-0073 (plan evidence), product plan v5 H1–H8

## Context

- The developer wants every feature to improve without asking: the ones that exist, the ones added later, the
  features that depend on them, and the features that work together through shared data.
- Only study improves itself today (`study/improve.py`). Evolve (ADR-0079) runs whole-repo checks and proposes
  ideas, but it cannot see features: it cannot say which feature has no tests, which features a change can break,
  or which features share a data folder with no test of the two together.
- Hand-written feature manifests would cover about 7 of the 100+ features and fall behind each new one. The list
  of features and their links must come from the code.

## Decision

1. **Units.** `agents/improve/units.py` finds the repo's main package (`src/<pkg>` or `<pkg>/`). Each top-level
   module or package is a feature unit. A package with a subpackage and at least 10 entries is a *container*
   (like `workgraph.agents`), and its own modules and packages are the units. A new file or folder is a new unit
   the next time the graph is built; nothing is registered.
2. **Links, from the AST only (no import, no model).**
   - *Imports* (`deps`), including lazy imports inside functions and relative imports.
     `from pkg import mod` links to `mod`, not to `pkg`. Imports under `if TYPE_CHECKING:` do not count.
   - *Shared data* (`shared`): `<x_dir|home|x_root> / "name"` in two or more units is a cross feature on that
     folder or file.
   - *Hidden links* (`cochange`): units changed in the same commits at least 3 times (last 400 commits; at
     most 6 units per commit) with no import or shared data between them. The root package is left out because
     every release bumps its version.
   - *Tests*: a test file covers the units it imports.
3. **Dependents.** The reverse of the import links. Import graphs are dense, so `affected` follows 2 hops by
   default (`--depth 0` = all). A *dispatcher* (a unit importing at least 15 units and a quarter of them, such
   as a CLI) is listed as a dependent, but the walk does not go on through it to everything it imports.
4. **Command.** `workgraph agents improve graph|show|affected|gaps [--repo] [--json]`:
   `affected [--since REF] [--depth N] [--run]` lists the changed units, their dependents and those units'
   tests, and runs them. `gaps [--strict]` lists untested units, cross features with no test that covers two of
   their units together, and hidden links; `--strict` exits 1 so a hook or CI can enforce it.
5. **Every feature reaches the improvement loop.** `improve/facts.py` turns the graph into evolve facts `F<n>`
   (kind `feature`): untested features, untested cross features, hidden links, and features changed this week
   with their direct dependents. Product ideas may cite them, so evolve proposes improvements to any feature,
   its dependents and its cross features with grounded facts and evidence checks, and tracks them as before.

## Consequences

- Coverage is automatic: on workgraph itself the graph finds 102 units, 478 import links, 20 shared data folders
  and 8 cross features without a joint test, from no configuration.
- The shared-data rule is a naming heuristic. It misses paths built another way and may join unrelated files that
  use the same name; facts say "shared data", not "same data".
- Two hops can still miss a far dependent; `--depth 0` and the full daily test run in evolve cover that.
- Python only for now. Other languages can add a scanner with the same unit and link output.
- Feature-specific quality metrics, keep-if-better changes and change propagation (plan v5 H2–H5) build on this
  graph; this ADR does not apply any change by itself.
