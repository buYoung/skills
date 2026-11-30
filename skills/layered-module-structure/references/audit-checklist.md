# Exhaustive Audit Checklist & Inventory Guide

Read this reference before running an **Audit** or **Restructure Gate 1**. An audit modifies **no repository files**.

## 1. Evidence-first inventory

Build the inventory from real build/import evidence rather than guessing from folder names:

1. **Modules & edges:** Read manifests, workspace configs, targets, and actual import/reference graphs (prefer tools already installed in the repo; if a graph command writes into a read-only tree, run it on an outside copy).
2. **Execution units & artifacts:** Identify every execution unit and check what actually ships inside its built artifact (including transitive packages and dev/debug code).
3. **Non-project & generated code:** Separate vendored/third-party code (exclude from judgment), generated code (judge only on `S3`, `C1`, `C3`), and session-created temp files (exclude). Note orphaned source files included by no target or data reference under **Other observations** without treating them as real edges.
4. **Existing records:** Read any existing layer map or accepted-exception record in the repository first. Recorded exceptions stay accepted unless code drifted from the record.
5. **Assign layers by what a module actually holds:**
   - Execution unit / Composition Root → `2`.
   - Definitions, contracts, schemas, raw bindings only → `0` (even if it currently violates `L1`/`L2` — keep it `0` and raise the finding).
   - Other shipped modules → `1` with role `pure`, `domain`, `ui`, or `platform`.
   - Tools, generators, shared workspace tooling configs, infra/deploy definitions, shared test-support, examples, benchmarks, design-time previews → `outside`.
   - Single-module companions (tests, design-time/IDE extensions) share that module's row or sit directly under it and never ship (`L4`).
   - Mixed-layer modules (`1+2`, `0+1`) are `L1` findings requiring a split. A pure re-export facade takes the highest layer it re-exports. A library-only repo has no Layer 2; do not invent an app.
   - **Never collapse multi-package sub-projects or large single-build-unit modules into one opaque row.** Whenever an execution unit or single build unit hosts multiple internal packages or feature directories, expand and inspect its internal structure for `L1`, `L2` (directory/file cycles), `L3`, `L5`, and `S4` rather than labeling the whole sub-project `2` or `1` without looking inside.

## 2. Mandatory 24-rule completeness matrix

Execute **every row** over **every non-excluded module, sub-project, and language** across the entire target (never sampled files, and never mark a rule clean after inspecting only one module such as a core library while skipping client/server modules). Account for all 12 rows in the report's mandatory **Rule Coverage Table** (`clean`, `finding #...`, or `not checked (reason)`) so nothing is silently skipped for a later pass.

| Rule | Mandatory whole-target search |
|---|---|
| **L1** | Modules mixing layers (`1+2`, `0+1`), including inside multi-package execution units; reusable domain logic in Layer 2; below Layer 2: constructing other modules' concrete implementations, load-time self-registration, project-built service-locator lookups; external deps in Layer 0 (separate behavior deps vs definition substrates) |
| **L2** | Declared deps AND actual imports/symbol references vs layers across every module and internal package (including transitive/undeclared or workspace-hoisted phantom deps, cross-language, and data-held edges); upward edges; cycles at module, directory, and file levels — **when a single build unit hosts multiple role or feature directories, inspect actual code references across those directories rather than stopping at build manifests**; shipped code referencing `outside` tools |
| **L3** | Layer 2 → Layer 2 edges; forbidden Layer 1 cells from the `L3` matrix (`Domain → Platform/UI`, `UI → Platform`, `Platform → Domain/UI/Platform`, `Pure → Non-Pure`), measured from actual code references across internal packages and role directories of single-build-unit apps/services. Do **not** flag allowed acyclic cells (`UI → Domain`, `UI → UI`, `Domain → Domain`, `Layer 1 → Pure`) |
| **L4** | Everything each execution unit transitively links or bundles vs what it actually uses: unused packages/libraries, dead prototypes/templates (distinguishing active workspace/monorepo orchestrator config from dead sample apps), dev/debug/diagnostic harness code inside release builds, execution units sharing one manifest (note workspace-wide external version drift under **Other observations** unless bundled duplicates hurt an execution unit) |
| **L5** | Layer 0, Layer 1, Layer 2, tooling configs/infra, and tool modules mixed flat in one directory (at repo root, inside `packages/`, or inside multi-module/multi-package sub-projects), oversized flat Layer 1 dumps with no role grouping, or single-app code unnecessarily hoisted into workspace-root shared layers (excluding framework-fixed paths) |
| **S1** | Duplicated types, constants, routes, catalog IDs, error codes, event/i18n keys, schema versions, or copy-pasted shared utilities — **both** across languages/manifests **and** between same-language modules or feature directories; raw bindings or external config schemas outside Layer 0 |
| **S2** | Single-module items unnecessarily placed in Layer 0; mixed `common`/`utils` bags inside Layer 0; over-fragmented trivial Layer 0 modules |
| **S3** | Hand-maintained mirrors across language/process boundaries lacking generation or automated cross-checking; hand-edited generated files; committed generated files without a staleness check |
| **S4** | Across **every** module below Layer 2 (core, domain, UI, client, and server internal packages): env reads, CLI flags, fixed config paths, remote config, persistent device storage, or mutable global state; reading another module's config section; secrets in source (apply the DX check for read-only ambient view utilities) |
| **E1–E4** | In shipped code: entry modules holding business/runtime logic; broken surface entries; missing surfaces where the toolchain supports them (`E1`); wildcard re-exports and unused public items on internal modules (`E2`); deep imports bypassing surfaces or sibling self-entry cycles (`E3`); inconsistent surface/split conventions within one language (`E4`) |
| **R1–R2** | Global centralized resource/asset/media/plugin folders sitting outside owning modules; parent-climbing, absolute, or working-directory-dependent paths (`R1`); shared resources exposed as raw paths instead of owner accessors (`R2`) |
| **F1–F3** | In shipped code: **every** crowded flat directory dumping many unrelated or prefix-clustered files together (even if individual files are small and single-role); single-file sub-directories or main files left outside their split folder; large files (and combined multi-file monolithic classes) with multiple roles/nested types/banner sections or monolithic multi-phase/multi-variant functions — actually inspect every large file before judging it single-role (`F1`, `F2`); project-wide `utils/`/`helpers/`/`common/`/`types/` buckets and scattered duplicate shared helpers that belong in Layer 0, Layer 1 `pure`, or shared `ui` kits (`F3`) |
| **C1–C4** | Unignored build outputs, caches, IDE/tool state dirs, or downloaded deps in the tree (`C1`); scratch files in the tree (`C2`); tracked files matching ignore rules, e.g. `git ls-files -ci --exclude-standard` (`C3`); file-list packages lacking an allowlist (`C4`) |
| **V1–V2** | Centralized unit-test folders away from owning modules (distinguishing multi-module integration tests); tests mixed into shipped or unrelated tool modules; tests referencing above their module's layer; shipped code referencing tests or test-support (`V1`); boundaries enforced mechanically vs convention-only (`V2`) |

## 3. Finding accuracy, ordering & Fix validation

- **Reproducible evidence:** Take every line number from line-numbered output and every count from actual command output; omit numbers that cannot be reproduced.
- **Sort order:** Sort findings strictly by rule ID: `L1, L2, L3, L4, L5, S, E, R, F, C, V`. Number after sorting.
- **Overlap tie-breakers (cite the more specific rule):**
  - Any cycle or upward edge → `L2`.
  - Mixed bag inside Layer 0 → `S2`; elsewhere → `F3`.
  - Shipped code referencing tests or test-support → `V1`.
- **No false positives:** Never flag a rule when the toolchain satisfies it natively, and never report style preferences. Genuine defects outside these rules go under **Other observations** with no rule ID.
- **Validate every Fix before writing it (prevents mid-execution surprises):** Check against the toolchain mapping, actual callers/tests, and the DX litmus test during Gate 1 — name the native toolchain mechanism, verify up front whether the fix changes **public APIs, test call sites, or observable runtime/release behavior**, state any visibility widening or data-held/path references affected, ensure the fix improves DX rather than adding gratuitous indirection, and mark `unconfirmed` if the toolchain behavior could not be verified. Surface real API or runtime tradeoffs in Gate 2 decisions instead of deferring discovery to Gate 3.
- **Close every Audit** with the **Before → After directory tree** and ordered migration steps matching [restructuring.md](restructuring.md).
