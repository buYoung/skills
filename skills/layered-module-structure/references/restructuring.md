# Restructuring an Existing Project

Read this reference before Gate 2 and Gate 3 of a **Restructure**. A restructure stays safe and high-DX when the entire target is agreed up front, the branch is isolated, and every step is cohesive and verified.

## Gate 1 & Gate 2: Before the first file edit

1. **Complete the exhaustive audit first.** Finish every row of [audit-checklist.md](audit-checklist.md) across the whole target and fill out the **Rule Coverage Table**. Never start moving files on a partial audit that leaves resources, tests, duplicates, unused exports, or crowded files for a later round.
2. **Check branch and working tree.** Run `git branch --show-current` and `git status --short` (or VCS equivalent).
   - If currently on a default branch (`main`, `master`, `develop`), propose switching to a dedicated refactoring branch (or isolated worktree) before making wide edits — never silently rewrite hundreds of files directly on `main`.
   - If unrelated uncommitted work exists, record those exact paths so they remain untouched, and ask whether to branch/worktree or stay clear of them.
3. **Record the baseline.** Run existing build, lint, and test commands and record exact pass/fail counts and failure messages. If the baseline already fails, report it before editing so new regressions stay distinguishable. If building/testing is impossible in this environment, say so up front and list verification limits under **Not verified**.
4. **Present the Restructure plan and settle decisions once.** Use the **Restructure plan (Gate 2)** template in [report-templates.md](report-templates.md): 12-row Rule Coverage Table, **Before → After directory tree** (with layer/role labels), cohesive file-splitting plan, branch/baseline status, planned parallel waves if parallel execution was requested, and one consolidated set of user decisions.
   - Recommend the actual structural fix by default whenever a clean, high-DX solution exists; recommend keeping an exception only when fixing degrades DX or breaks external compatibility, stating why.
   - **Confirm every proposed exception and known behavior/API tradeoff explicitly in Gate 2 decisions** (do not hide proposed exceptions in trailing footnotes or passive "defaults" prose). Never bundle major structural violations (`L1` mixed layers, `L2` cycles, `L3` forbidden edges, `F1`/`F2` monolithic types) into a take-it-or-leave-it "approve exceptions vs approve + document" question with no fix option — always present a concrete structural fix / code-decomposition option alongside any exception choice, and state plainly what remains unseparated (combined class sizes, unresolved cycles, unenforced boundaries) if skipped.
   - **Offer explicit refactoring depth when monolithic classes or internal cycles exist:** Give the user a clear choice between **(a) Structure + real code decomposition** (folder/module layout PLUS extracting collaborator types/sub-modules and breaking internal cycles — recommended when safely verifiable) and **(b) File & folder organization only** (behavior-preserving Pass 1 without changing class state ownership, explicitly listing the monolithic classes and internal couplings that will remain).
   - Wait for confirmation before modifying repository files. Once the user approves a step and its disclosed behavior change in Gate 2, do **not** pause in Gate 3 to ask the same question again.

## Gate 3: Ordered execution (9 steps)

Apply all approved steps in this order by default. Each step lowers the risk of later steps and leaves the project building and passing. Skip steps with no findings. If a later finding blocks an earlier step, pull only that prerequisite immediately ahead and note why in **Steps applied**.

1. **Clean tree (`C1–C3`).** Add ignore rules, delete approved dead prototypes/templates (preserving active workspace/monorepo orchestrator config unless dismantling the workspace was explicitly approved), move scratch files out, and (with approval) untrack committed build outputs (`git rm --cached`). Keeps generated noise out of all later diffs.
2. **Establish physical layer layout and Layer 0 modules (`L5`, `L1`).** Create the target layer containers (`core/`, `services/`, `apps/`, `tools/` — or role-grouped `domain/`, `platform/`, `ui/` at scale) and any new Layer 0 modules with public surfaces in place. Bring shipped source files outside every build unit into the right module; leave genuinely unbuilt orphans untouched and ask whether to include or delete them.
3. **Consolidate shared definitions and SSOT (`S1–S3`).** Move shared types, constants, routes, keys, bindings, and external config schemas into cohesive Layer 0 topic/contract modules, remove duplicates, and update consumers.
   - Unify copies differing only in form. Stop and ask when copies disagree in runtime value or shape.
   - Keep cross-boundary contracts cohesive (split Layer 0 only under `L4` or substrate isolation) and avoid proliferating one generator binary per tiny constant set. Add codegen or automated cross-language checks (`--check`) with approval.
4. **Break cycles and fix forbidden dependency edges (`L1`, `L2`, `L3`).** Resolve every upward edge, cycle, and forbidden `L3` matrix cell (`Domain → Platform/UI`, `UI → Platform`, `Platform → Domain/UI/Platform`, `Pure → Non-Pure`, `Layer 2 → Layer 2`), leaving allowed acyclic `UI → Domain`, `UI → UI`, `Domain → Domain`, and `Layer 1 → Pure` DAGs intact:
   - Lower module needs a *definition* from above → move definition to Layer 0.
   - Lower module needs to *call* a platform capability → Layer 0 contract, Layer 1 platform implementation, Layer 2 wiring.
   - Lower module *notifies* an upper module → Layer 0 event/observer contract, upper module subscribes.
   - Two modules tangled throughout → merge into one cohesive module, or extract shared kernel downward.
   - One module mixes layers → split along the layer boundary.
5. **Isolate execution units and strip non-shipped code (`L1`, `L4`, `S4`).** Give each execution unit its own Layer 2 module and Composition Root. Move construction, wiring, and external env/file/flag/persistent-storage reads up to Layer 2 (or a wired Layer 1 adapter), passing values down as arguments. Remove unused packages and move dev/debug/diagnostic harness code into separate dev targets or compile-excluded hook files so release artifacts contain none of it.
   - Preserve object count and lifetime: pass a factory whenever workers/requests previously created separate instances (silently sharing one instance changes behavior and requires approval).
   - Apply the `S4` DX distinction before rewriting ubiquitous read-only view utilities into mass constructor injection.
6. **Encapsulate surfaces and narrow visibility (`E1–E4`).** Work bottom-up from Layer 0, and innermost sub-units outward: move business logic out of entry modules into implementation files, standardize surface/split conventions per language, remove wildcard re-exports, redirect deep imports to public surfaces, and narrow unused public items on internal modules (checking serialized data, reflection, and external tools first).
7. **Colocate resources, tests, and packaging allowlists (`R1`, `R2`, `V1`, `C4`).** Move module-owned templates, locales, static assets, media, and plugins into owning modules (updating sidecar metadata, scripts, and manifests together), expose shared resources through owner accessors where approved, move unit tests beside their module (keeping multi-module integration tests beside the Composition Root and shared helpers in test-support), and update publish allowlists (`C4`, re-checked after step 8 if paths change).
8. **Cohesive directory and file decomposition (`F1–F3`).** Run after structural moves because earlier steps shrink or relocate crowded files.
   - Group flat crowded directories (including large prefix-clustered single-category folders) into clear feature/role folders.
   - Split multi-role files into role folders — **strictly matching the per-language surface and folder convention established in Step 6 (`E4`)** (keeping the coordinator/entry file inside the folder, avoiding redundant long prefixes where allowed, and never creating single-file sub-directories) — or clean sibling files where the toolchain mapping constrains sub-directories.
   - **Real decomposition vs file-only splitting (`F1`):** By default (whenever approved and verifiable), extract cohesive collaborator types, pure/stateless sub-modules, or small typed context objects with clear state ownership — never slice lines mechanically into helpers taking many raw mutable/reference arguments. Only when the user explicitly chose a behavior-preserving Pass 1 (or a monolithic stateful class has no safe runtime verification), split by clean role files without altering state ownership, disclose the combined class size transparently in the final report, and never claim class decoupling is complete. Verify exact observable behavior via tests, snapshot/determinism checks, or output comparisons.
9. **Add mechanical enforcement (`V2`).** With approval, add or tighten build, visibility, or import/layer checks once the tree is clean. Verify every new rule with a **negative test** (introduce a real forbidden reference → confirm rejection for the right reason → revert → confirm clean pass). Without a negative test, list enforcement under **Not verified**.

## Parallel execution (when requested)

Default to sequential execution across the 9 steps. Use parallel modification **only when the user asks to work in parallel**:

- **Concurrency cap:** If the user specifies a maximum number of concurrent workers (`N`), cap concurrent modifying workers at `N`. Otherwise, cap concurrent modifying workers at **3**. When more independent slices exist than the cap, schedule them in waves of at most `cap` workers.
- **Strict disjoint-ownership rule:** Parallelize only slices with completely non-overlapping write targets — for example, independent modules in different languages/sub-projects, independent Layer 1 modules after Layer 0 contracts are settled, or independent Step 8 file splits in separate folders/modules. (Read-only Gate 1 audit slices may also fan out up to the same cap.)
- **Serialize shared touchpoints:** Never let concurrent workers edit shared workspace manifests, lockfiles, ignore/lint configs, project/solution indexes, shared Layer 0 contracts, or the same file/sidecar directory. Also respect step prerequisites (never run Step 8 splitting in parallel with earlier moves touching the same module).
- **Wave protocol:**
  1. Partition each wave with explicit file/directory ownership per worker, and pass the active **user language lock**, approved Gate 2 scope, and established per-language `E4`/`F1` conventions in every worker brief.
  2. Each worker modifies only its assigned files, keeps temporary scripts outside the repository, and reports changed paths plus any required shared-manifest updates back to the coordinator.
  3. After a wave finishes, the coordinator applies deferred shared-manifest/index updates, runs repository-wide path/reference checks, and runs build/lint/test/graph verification once on the integrated tree before starting the next wave. If one slice breaks verification after a focused fix attempt, revert only that slice while keeping verified slices intact.
- **Fallback:** If the current runtime has no parallel-worker capability, run sequentially and note that briefly.

## Per-step execution discipline

1. State what changes and which rule(s) it resolves (in the user's language).
2. Use the VCS move command (`git mv` or equivalent) for relocations and keep content edits minimal during the move step to preserve rename history. Move sidecar metadata and project index entries together with every file.
3. Search the entire repository as plain text for every old path, old qualified name, and **programmatically assembled path or directory regex** (see below).
4. Build, run lint/tests, and re-check the dependency graph to confirm the violation is gone and no new failures appeared beyond baseline. After fixing any late test or build failure, re-run the full verification suite for affected packages (or report explicitly under **Not verified** if only a subset was re-run).
5. If a step fails after one focused repair attempt, revert only that step (preserving earlier verified steps and unrelated changes) and report the blocker. Never stack steps on a failing build.
6. **Scratch hygiene (`C2`):** Put temporary analysis/refactor scripts, backups, and scratch logs strictly **outside the repository** (OS temp directory). Before writing the final report, check that no session-created scratch files or folders remain inside the tree.
7. **Post-compaction re-anchor:** If context compaction occurs during a long restructure, immediately re-confirm the user language lock (including short narration lines), approved Gate 2 scope/exceptions, and established per-language `E4`/`F1` conventions before making further edits.

Keep steps cleanly separable for review or revert. Commit only when asked.

## What breaks silently

Search plain text across the repository after every move:
- **Build & packaging:** manifests, workspace member lists, include/exclude globs, bundler/task-runner configs, container files, install scripts.
- **CI & repo config:** path filters, cache keys, code-owner files, lint/architecture allowlists, coverage configs.
- **String-named code:** reflection, DI registration by name, dynamic imports, plugin IDs, serialized type/namespace names, routes, log categories.
- **Assets, resources & assembled paths:** literal resource paths, embedded resource keys (often derived from folder path), asset manifests, sidecar metadata and asset-ID registries, **programmatically joined paths** (path-join/combine helpers, concatenated path segments), and **regexes or globs matching moved directory names**.
- **Generated code:** generator input/output paths, staleness check scripts.
- **Docs & scripts:** developer scripts, build helpers, READMEs, and architecture docs referencing paths.

## Compatibility & when to stop

- **Published libraries:** Keep a deprecated compatibility re-export or type forward at the old path unless the user approved a breaking change.
- **Scoped target inside a monorepo:** When restructuring only a single app or package inside a monorepo, treat shared workspace packages outside the target as read-only by default. If a fix requires changing a shared workspace package, list every affected sibling app/package, get explicit user approval in Gate 2, and verify affected sibling builds/tests in Gate 3 (listing any unverified siblings under **Not verified**).
- **Temporary internal shims:** Remove before finishing; any shim left behind is reported as unfinished work.
- **Persisted data:** Check whether serialized data stores qualified type names before moving types, and keep stored names stable.
- **Stop and report** when: baseline fails without approval to proceed; a step still fails after one focused fix attempt; ownership or conflicting duplicate values are ambiguous; or a genuinely **unforeseen** trade-off not already settled in Gate 2 arises. Do not interrupt Gate 3 to re-confirm changes already approved in Gate 2; continue independent approved steps where safe.
