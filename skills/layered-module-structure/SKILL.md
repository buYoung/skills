---
name: layered-module-structure
description: Use only when the user explicitly invokes this skill.
---

# Layered Module Structure

Organize a codebase into three visible layers whose dependencies flow one way, whose shared contracts have one source of truth, whose resources and tests live with their owners, and whose structure maximizes **Developer Experience (DX)**: fast navigation, small edit blast radius, cohesive files, low ceremony, and zero unnecessary indirection.

## Core principles

- **User language lock.** Communicate, ask questions, write brief step-by-step progress narration, and write every plan and report in the user's language throughout the entire session (including after context compaction). Keep paths, module names, commands, identifiers, and rule IDs verbatim.
- **Language-neutral, mechanism-native.** Apply every rule through the project's own toolchain mechanism (entry re-exports, visibility modifiers, build targets, or public headers). Never copy another language's file convention into a toolchain that works differently. Where a toolchain lacks mechanical enforcement, note the gap and address it through rule `V2` where enforcement adds value.
- **DX litmus test.** Architecture serves daily engineering ergonomics, not compliance theater. Before proposing a new module, interface, or injection boundary, verify that its benefit exceeds its maintenance cost:
  - **No trivial micro-modules.** Do not split off a single-file build unit unless it protects a deployment/privilege boundary (`L4`), breaks a real cycle (`L2`), or isolates heavy transitive dependencies from Layer 0 (`L1`).
  - **No speculative single-implementation interfaces.** Extract a Layer 0 contract to break a cycle, keep domain logic free of I/O/platform/UI dependencies, or cross a process/language boundary — not to wrap ordinary acyclic calls.
  - **No ceremony-heavy DI for ubiquitous read-only utilities.** Distinguish hidden mutable/environmental state and service locators (which hurt determinism and testability) from process-wide read-only utilities initialized once at startup (such as localization lookup tables or stateless UI style helpers called across hundreds of view sites). Weigh constructor churn against actual testability value before proposing mass injection rewrites.
  - **Idiomatic low-friction mechanisms first.** Prefer the toolchain's cleanest native mechanism (compile-excluded hook files, separate build targets, native visibility scopes) over scattered conditional blocks or bloated bridge interfaces.

**Key terms.** *Module*: smallest unit declaring dependencies to the build system (or, in a single-build-unit project, feature directories inside each layer, or single source files not yet split into a directory; layer folders themselves are containers, not modules). *Unit*: a module or cohesive source directory inside one. *Execution unit*: anything that starts on its own (app, CLI, service, worker, helper, design-time tool). *Composition Root*: the one place in an execution unit that constructs and wires concrete lower modules.

## 1. Settle the task

Infer the task from the invoking request and state any inferred task on the first line so the user can redirect:

| User asks to | Task | File edits |
|---|---|---|
| Design, set up, or scaffold a project or module | **Design** | Only when asked to create a skeleton |
| Check, review, or audit (or names no action when code exists) | **Audit** | None |
| Clean up, apply, restructure, migrate, or fix structure | **Restructure** | Only after Gate 2 approval |
| Add something or asks where code belongs | **Place** | As the request requires |

- **Target:** the named path, or the whole repository. For a narrow target inside a larger workspace/monorepo, still include modules it references in the layer map so layers stay meaningful, treat shared workspace packages outside the target as read-only by default, and require user approval plus affected-sibling verification before modifying any shared package.
- **No action named & no code:** Design from what the request describes (or ask what is being built).
- **Combined request** (e.g. "audit and fix"): run in sequence and deliver the final task's report containing earlier results.

## 2. Architecture & rule index

Every shipped module sits in one of three layers; developer tools, generators, shared test-support, examples, benchmarks, and design-time previews sit `outside`.

| Layer | Holds | Allowed dependencies |
|---|---|---|
| **0 Core** | Shared contracts, types, constants, external config schema, raw low-level bindings | Other Layer 0 modules (acyclic); no external dependencies for behavior |
| **1 Services** | Four roles: `pure` (stateless algorithms), `domain` (product rules/state), `ui` (views/rendering), `platform` (storage/network/OS/SDK adapters) | Layer 0, plus Layer 1 roles along the `L3` matrix below |
| **2 Apps** | One module per execution unit (Composition Root: wiring, startup, app shell; no reusable domain logic) | Layer 1 and Layer 0 (never another Layer 2) |

**Layer 1 same-layer matrix (`L3`)** — all edges must be acyclic (any cycle is `L2`):

| From \ To | Pure | Domain | UI | Platform |
|---|---|---|---|---|
| **Pure** | Allowed | Forbidden (`L3`) | Forbidden (`L3`) | Forbidden (`L3`) |
| **Domain** | Allowed | Allowed (DAG) | Forbidden (`L3`) | Forbidden (`L3`) |
| **UI** | Allowed | Allowed | Allowed | Forbidden (`L3`) |
| **Platform** | Allowed | Forbidden (`L3`) | Forbidden (`L3`) | Forbidden (`L3`) |

Allowed cells need no exception ledger. Forbidden cells require merging a single-consumer module into its consumer when both have the same role, a Layer 0 contract + Composition Root wiring, or an explicit user-accepted exception with concrete DX rationale.

**24-rule index** (read [references/rules.md](references/rules.md) for full definitions, scaling rules, and the placement table):

- **Layers:** `L1` Three layers & top-down construction · `L2` One direction, zero cycles · `L3` DX-balanced same-layer matrix · `L4` Execution units link minimum (strip unused deps & dev code) · `L5` Physical folder tree reveals layers (and Layer 1 roles at scale)
- **Single source of truth:** `S1` Shared definitions once in Layer 0 · `S2` Layer 0 stays small & cohesive · `S3` Generate or mechanically cross-check across boundaries · `S4` Schema below, values above; ambient read-only DX distinction
- **Resources:** `R1` Resources live with owner · `R2` Shared resources exposed via owner accessor
- **Encapsulation:** `E1` One intentional surface per unit (mechanism-native, no fake barrels) · `E2` Private by default · `E3` No reaching inside · `E4` One consistent form per language
- **Decomposition:** `F1` Cohesive role folders & type extraction (no flat dumps, no 1-file subfolders, no redundant prefixes, no mechanical parameter-sprawl slicing) · `F2` Split on responsibility & cognitive-load signals (inspect large files & monolithic functions) · `F3` Group by feature/role, never generic kind buckets
- **Clean tree:** `C1` Outputs ignored/outside · `C2` Scratch outside · `C3` Untrack committed outputs · `C4` Packaging allowlists
- **Verification:** `V1` Tests beside module · `V2` Mechanical enforcement verified by negative test

## 3. Workflow & reference routing

Load only the reference files needed for the current step:

| When | Read | Purpose |
|---|---|---|
| **Step 1 of every task** | [references/toolchain-mapping.md](references/toolchain-mapping.md) | Answer the 10 toolchain questions from evidence and check recurring traps |
| **Any rule judgment or placement** | [references/rules.md](references/rules.md) | Full 24-rule definitions, physical layout scaling, real vs file-only decomposition, and *Where things go* table |
| **Audit or Restructure Gate 1** | [references/audit-checklist.md](references/audit-checklist.md) | Whole-target 24-rule completeness matrix, inventory discipline, and Fix/DX validation |
| **Restructure Gate 2 & Gate 3** | [references/restructuring.md](references/restructuring.md) | Branch/baseline safety, consolidated plan approval, 9-step execution order, optional parallel waves, silent-breakage checks |
| **Writing any plan or report** | [references/report-templates.md](references/report-templates.md) | Mandatory Rule Coverage Table, Before → After trees, and task templates |

### Task flows

- **Design:** Map toolchain → design layer map, physical folder tree (`L5`), public surfaces, resources, ignores, and enforcement using [references/rules.md](references/rules.md) → deliver the Design report. If asked to scaffold, create the smallest building skeleton, verify the build and dependency graph, and negatively test any new enforcement rule.
- **Audit (read-only):** Map toolchain → run every check in [references/audit-checklist.md](references/audit-checklist.md) across the entire target with zero silent skips → deliver the Audit report (including the **Rule Coverage Table** and **Before → After directory tree**). Change no repository files.
- **Restructure (3 strict gates):**
  1. **Gate 1 — Exhaustive Audit:** Complete the full [references/audit-checklist.md](references/audit-checklist.md) over the whole target, record build/lint/test baseline, and check current branch and working tree (`git branch --show-current`, `git status --short`).
  2. **Gate 2 — Plan & Confirmation (before the first file edit):** Present the concise **Restructure plan** from [references/report-templates.md](references/report-templates.md) containing the Rule Coverage Table, Before → After directory tree, branch/worktree proposal if on a default branch or dirty tree, complete planned steps (no silent deferrals), and one consolidated set of user decisions. Wait for approval. *(Skip pausing only when the user already explicitly settled branch, scope, and all open decisions, or requested a single narrow unambiguous fix.)*
  3. **Gate 3 — Ordered Execution:** Apply all approved steps end to end following [references/restructuring.md](references/restructuring.md), verify builds/tests/graphs/negative checks, and deliver the **Restructure report**.
- **Parallel execution (on request):** Run sequentially by default. When the user explicitly asks to work in parallel, honor their stated maximum concurrency; if no maximum is specified, cap concurrent modifying workers at **3** (running larger sets in waves). Parallelize only strictly disjoint file/module slices — serialize shared manifests, Layer 0 contracts, and wave-level verification as detailed in [references/restructuring.md](references/restructuring.md).
- **Place:** Map only relevant toolchain facts → choose location via *Where things go* in [references/rules.md](references/rules.md) (if an existing convention violates a rule, show both and default to the rule-compliant path) → answer using the Place template.

## 4. Decisions that belong to the user

Settle affected items once in Gate 2 (or list them under **Decisions needed** in Design/Audit). **Anti-passivity rule:** put the actual structural improvement as `(Recommended)` whenever a clean, high-DX fix exists; recommend keeping an exception only when fixing clearly degrades DX or breaks external compatibility, and explain why. An acceptance covers only the specific item asked — never extrapolate it to unrelated items.

- Switching to a dedicated branch or isolated worktree when currently on a default branch (`main`, `master`, `develop`) or when unrelated uncommitted work exists.
- Proceeding when the pre-change build/test baseline already fails.
- Resolving an ambiguous layer assignment that reverses dependency direction.
- Large physical top-level folder reorganizations (`L5`) when parallel active branches exist (recommend physical layer grouping by default while noting merge-conflict cost).
- Accepting **any proposed exception** (any rule — including Layer 0 substrate dependencies, `L1` mixed-layer modules, `L2` cycles, `L3` forbidden edges, `L4` diagnostic/dev code remaining in release, `S3` missing staleness checks, `S4` ambient utilities, or `E2` unused public exports). Present exceptions explicitly in Gate 2 decisions rather than burying them in passive footnotes. Never bundle major structural violations into a fake "approve exceptions vs approve + document" choice with no fix option — always include an actual structural-fix / code-decomposition option and state plainly what remains unseparated (combined class sizes, unresolved cycles, unenforced boundaries) if an exception is accepted.
- Choosing which copy wins when duplicated definitions disagree in value or shape.
- Breaking public APIs or import paths of externally published libraries.
- Deleting unpreserved files (dead prototypes/templates) or untracking committed artifacts (`git rm --cached`).
- Adding new tools, code generators (`S3`), dependencies, or mechanical enforcement checks (`V2`).
- Splitting or merging modules in a way that changes deployed/released artifacts.
