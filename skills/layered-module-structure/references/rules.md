# Detailed Rules & Placement Guide

Read this reference when judging rules, designing target layouts, planning decompositions, or deciding where new code belongs.

**Scope of E and F rules.** Encapsulation (`E1–E4`) and decomposition (`F1–F3`) judge *shipped code* (what builds into an execution unit or publishes as a library). Tests, test support, examples, design-time previews, benchmarks, and experiments are not split by role or given entry surfaces unless the user asks. All other rules still govern them: where they live (`V1`, `C2`), what they may reference and what may reference them (`L2`, `V1`), and that they stay out of shipped artifacts (`L4`, `C4`).

## 1. Layers (`L1–L5`)

### L1 — Three layers, construction at the top

Every shipped module belongs to exactly one layer:

- **Layer 0 (Core):** Shared types, constants, error types, contracts (interfaces, message/protocol schemas), external configuration schema, raw low-level bindings (FFI, native, OS declarations). References other Layer 0 modules only (acyclic).
- **Layer 1 (Services & Integrations):** Four roles — *pure libraries* (stateless algorithms, math, data structures, codecs), *domain services* (product rules and state), *UI / presentation* (views, screens, rendering, view-host toolkits), and *platform integrations* (storage, databases, network clients, OS/hardware adapters, external SDKs). References Layer 0, and Layer 1 along `L3`.
- **Layer 2 (Apps):** One module per execution unit. Each is a Composition Root that builds concrete Layer 1 modules, reads external configuration values, wires everything together, and starts. Holds no reusable domain logic (logic any second execution unit or test suite could need belongs in Layer 1, because Layer 2 modules cannot share code).

**Layer 0 purity without micro-module bloat.** Layer 0 defines; it performs no I/O and makes no product decisions.
- An external dependency used for *behavior* in Layer 0 is always an `L1` finding. Move that behavior into an existing fitting Layer 1 module — create a new Layer 1 pure library only when multiple unrelated Layer 1 consumers genuinely need it independently, never to isolate one trivial helper.
- An external dependency required strictly to *express* definitions (serialization/schema substrate, native binding library, runtime/framework base type) is recorded in the layer map with its justification and confirmed once with the user.

**Top-down construction.** Modules below Layer 2 receive collaborators as arguments. They do not construct another module's concrete implementation, look one up in a project-built singleton/service-locator registry, or self-register into any global registry at load time.
- Where a framework owns construction via a DI container, keep wiring at the Composition Root (registration function, declaration file, or passive metadata marker that runs no project code on load) and receive dependencies at the framework's injection points. Pulling from the container mid-code is a hidden lookup (the sole exception is a framework-instantiated component offering no injection point). Layer 0 requests nothing from a container.

### L2 — One direction, zero cycles

References flow downward (or along allowed same-layer `L3` cells). Zero upward references and zero cycles are allowed at any granularity the language permits — build units, directories, or files. Developer tools (unshipped scripts, generators, benchmarks) sit `outside`; shipped modules never reference them.

### L3 — DX-balanced same-layer boundaries

- **Layer 2 → Layer 2 is forbidden.** Execution units communicate through Layer 0 contracts so each stays independently linkable (`L4`).
- **Layer 1 follows the 4×4 role matrix (always acyclic; any cycle is `L2`):**
  - **Allowed without ceremony or exception ledgers:**
    - `Any Layer 1 → Pure library`
    - `Domain → Domain` (strict acyclic DAG: higher-level domain orchestrating lower-level domain)
    - `UI / Presentation → Domain` (views reading domain state and dispatching commands)
    - `UI / Presentation → UI / Presentation` (screens composing shared UI kits; rendering, media, typography, and widget-host modules used only by views belong in `ui`, not `platform`)
  - **Forbidden by default (`L3` finding):**
    - `Domain → Platform` or `Domain → UI` (keeps domain logic buildable and testable without I/O or UI)
    - `Platform → Domain` (keeps storage/network/OS adapters decoupled from product rules)
    - `UI → Platform` (prevents views from bypassing domain/contracts straight into raw storage or network drivers)
    - `Platform → Platform` (keeps platform adapters independent; a documented low-level transport primitive can justify an exception, but the user still has to accept it)
    - `Pure → anything other than Layer 0 or Pure`
  - Resolve forbidden edges by merging a single-consumer module into its consumer when both have the same role; otherwise place a concise contract in Layer 0, implement it in the target Layer 1 module, and wire it in Layer 2 — or record a user-accepted exception with concrete DX rationale.

### L4 — Execution units reference the minimum

Each execution unit with a separate lifecycle, privilege, or role gets its own Layer 2 module and Composition Root, linking only what it uses (client/server, UI/worker, elevated helper/normal app, design-time tool/runtime, host/separately loaded plugin). Strip unused packages/dependencies, dead prototypes/templates, and dev/debug/diagnostic harness code from shipped artifacts. When removing unused starter or template apps/packages inside a monorepo, **preserve active workspace/monorepo orchestrator configuration** (root workspace definitions and task-runner configs) unless the user explicitly approves dismantling the workspace itself. When a unit uses only a slice of a heavy lower module, split along that boundary instead of linking all of it.

### L5 — Physical folder tree reveals the layers

Opening the file tree — at the repository root and inside any sub-project that hosts multiple modules — should immediately reveal Layer 0, Layer 1, Layer 2, and developer tools without consulting build configs or architecture lint files. Do not dump Layer 0, Layer 1, Layer 2, and tools flat into one folder (`modules/`, `packages/`, `internal/`, `src/`).

**Scale container depth to module count** (adapt placeholder names to toolchain/community conventions, avoiding names that collide when directories become import paths):

- **Small / medium (few Layer 1 modules):**
  ```text
  <root>/
    core/          L0   cohesive contracts, config, bindings
    services/      L1   domain services, pure libraries, UI, platform integrations
    apps/          L2   one module per execution unit
    tools/         out  scripts, generators, benchmarks
  ```
- **Large (many Layer 1 modules across distinct roles):** Group Layer 1 by role so the directory tree mirrors the `L3` dependency direction (`apps → ui → domain → core` and `apps → platform → core`) rather than turning `services/` into a 25-folder flat dump:
  ```text
  <root>/
    core/          L0   contracts, config, bindings
    domain/        L1   domain services & pure libraries   (or services/domain/)
    platform/      L1   storage, network, OS, SDK adapters (or services/platform/)
    ui/            L1   views, screens, UI/rendering kits  (or services/ui/)
    apps/          L2   execution units (Composition Roots)
    tools/         out  scripts, generators, benchmarks
  ```
- **Single-build-unit small project:** Top-level layer directories (`core/`, `services/`, `apps/`) are the layer containers, and the feature directories inside them, or single source files not yet split into a directory, are the modules, held by an import rule (`V2`). Promote to separate build units once there are multiple execution units, differing privileges, or reused libraries (`L4`).
- **Constraints that override physical relocation:**
  1. Framework- or toolchain-fixed paths stay where required, kept thin while delegating logic to the owning layer module.
  2. Publicly published external import paths move only with user approval or a compatibility re-export.
- **Monorepo & multi-product scaling:**
  1. *Workspace-wide vs app-local promotion:* Keep code consumed by only one app/execution unit inside that app's local layer structure (`core/`, `domain/`, `platform/`, `ui/`, `app/`). Promote a module to workspace-root `core/` or `services/` only when two or more execution units consume it (or it is published independently).
  2. *Preserving a locked `packages/` root:* When CI, deployment tooling, or workspace conventions lock a top-level `packages/` container, place layer containers directly inside it (`packages/core/`, `packages/domain/`, `packages/platform/`, `packages/ui/`) instead of leaving a flat mixed `packages/` dump or forcing an all-or-nothing root rename.
  3. *Multi-product monorepos:* When one repository hosts multiple independent products, give each product its own layered root (`<product>/{core,services,apps}`) and reserve workspace-root `core/` and `services/` strictly for cross-product modules.

## 2. Single source of truth (`S1–S4`)

- **S1 — Shared definitions exist once, in Layer 0.** A type, constant, or identifier (event name, key, error code, route, catalog ID, schema version, protocol ID) needed by two modules that may not reference each other lives once in Layer 0. A type belonging to one module's API stays in that module (allowed consumers import it from there). Raw low-level bindings and external config schemas live in Layer 0 regardless of consumer count. No parallel copies or repeated literals across modules, build manifests, or languages.
- **S2 — Layer 0 stays small and cohesive.** Move an item to Layer 0 only under `S1` or when crossing a process/language boundary. Avoid generic `common`/`utils` bags. **Split Criterion:** split Layer 0 into separate build modules *only* when distinct execution units must link different subsets (`L4`) or when native/external substrate dependencies must stay isolated from pure definitions; otherwise group related contracts as cohesive topic sub-units inside one Layer 0 contracts module.
- **S3 — Across languages or processes, generate or mechanically verify.** One side holds the authoritative definition (schema, IDL, or owning-language contract), and a build step generates the other side. Never hand-edit generated files; either produce them during builds or commit them with an automated staleness check (`--check` / diff check). Keep cross-boundary contracts cohesive rather than spawning a separate generator binary per tiny constant set. For a very small cross-language boundary where a full generator is disproportionate, an automated cross-language verification check in the test/lint suite is a valid lower-friction option to propose.
- **S4 — Schema below, values above; no hidden mutable state.** External configuration schema (shape, defaults, validation of settings from outside the program) lives in Layer 0; ordinary constructor parameters are module API, not config schema. Reading env vars, CLI flags, config files, persistent device storage, or remote config belongs at Layer 2 (or a dedicated Layer 1 config/storage adapter wired by Layer 2), with values passed down as arguments. Lower modules do not read process environment, fixed paths, or mutable global state. Secrets never live in source.
  - **DX distinction for ambient read-only utilities:** A process-wide read-only lookup or stateless UI helper initialized once by the Composition Root and called across hundreds or thousands of view sites is not equivalent to hidden mutable state or direct environment/storage I/O. If constructor injection adds heavy boilerplate across dozens of view constructors with no multi-instance or isolated-test gain, keep single-point Composition Root initialization and record the DX rationale transparently.

**Shared-code placement (instead of `common/` or `utils/`):** Manage shared code by splitting it into four explicit homes rather than dumping it into ownerless generic folders (`F3`):
1. *Shared definitions, constants, contracts, keys, routes, schemas, and raw bindings* → cohesive **Layer 0** topic modules (`S1`–`S3`).
2. *Stateless pure shared algorithms, math, data structures, and codecs* → topic-named **Layer 1 `pure`** libraries (`L1`, `L3`).
3. *Reusable view/style kits, ubiquitous read-only view utilities, and cross-cutting services* → **Layer 1 `ui`** kits, single-init read-only Layer 1 modules (`S4`), or standard-library / Layer 0 contract + Layer 1 implementation + Layer 2 wiring.
4. *Shared resources and shared test helpers* → one owning module exposing a typed accessor (`R2`), and an `outside` test-support module never referenced by shipped code (`V1`).

## 3. Resources (`R1–R2`)

- **R1 — Resources live with their owner.** Templates, schemas, queries, locale tables, static assets, media, fixtures, and default configs belong inside the module that owns them, accessed via a module-relative mechanism (embedding, module-relative path, or build packaging). No parent-climbing paths (`../..`), no hardcoded absolute paths, no working-directory dependence. Do not leave module-owned resources dumped in one global root folder.
- **R2 — A shared resource still has one owner.** That owner exposes the loaded content or a typed accessor through its public surface rather than leaking raw internal paths across modules.

## 4. Encapsulation (`E1–E4`)

- **E1 — One intentional public surface per unit.** Every module exposes its API in one clear place through its toolchain's native mechanism. Implementation files hold logic; entry modules only declare, assemble, and re-export — never accumulate business or runtime logic inside an entry module. Every surface entry must resolve to something that exists.
  - **Sub-directories by toolchain capability:**
    - *Native directory/module privacy:* apply the entry-module rule to every module and cohesive sub-unit.
    - *Entry files supported, but privacy is convention-only without lint:* put one clean entry surface at each **module or cohesive feature boundary** (backed by a lint rule under `V2` when approved); do **not** spam barrel files into tiny internal sub-folders where they invite self-import cycles and build overhead. In existing projects lacking these surfaces, group them into one consolidated finding and decision rather than one finding per folder.
    - *No entry-file mechanism (module-level visibility or headers only):* never invent artificial barrel files or flag internal subfolders as missing a surface; enforce visibility at the module boundary and organize internal files into clean role directories (`F1`).
  - **Multi-context directories:** Files built into separate runtime contexts (such as server and client bundles) get one surface per context; never merge separate contexts into one entry file.
  - **Exempt directories:** Layer containers (`core/`, `services/`, `domain/`, `apps/`), non-code directories (resources, fixtures, outputs), and framework-auto-loaded folders (routes, migrations); project code still does not import framework-auto-loaded files directly.
- **E2 — Private by default.** Hide everything not deliberately consumed outside the unit using the strongest native visibility mechanism. Export named items only — no wildcard re-exports. On internal (non-published) modules, narrow public items unused outside the module (after checking serialized data, reflection, and cross-tool references).
- **E3 — No reaching inside.** Consumers import through the unit's public surface, never internal implementation files or nested private directories. Inside a unit, sibling files import each other directly instead of cycling through their own entry module.
- **E4 — One consistent form per language.** Choose one surface convention and one folder-splitting convention per language and apply it uniformly across the repository. Never mix flat sibling dumps in one module with role subfolders in another within the same language.

## 5. Decomposition (`F1–F3`)

- **F1 — Organize crowded directories and split multi-role files cohesively.**
  - **No flat file dumps:** When a directory accumulates many files spanning multiple features or roles, group them into clear feature/role sub-directories (`dialogs/`, `billing/`, `rendering/`, `storage/`) so navigation is immediate. Inspect **every** large flat directory (not only top-level source roots): even when each file inside is small and single-role (`F2` clean), dozens of flat files sharing repeating entity or feature prefixes still constitute an `F1` crowded directory — propose cohesive entity/feature sub-grouping (or confirm keeping flat if the user prefers).
  - **Folder and naming form:**
    - Default: replace `foo.<ext>` with a role directory `foo/` holding one file per role (plus an entry file if the toolchain uses one). Keep the coordinator/main file *inside* `foo/` with its parts — never leave `foo.<ext>` sitting outside a `foo/` subfolder.
    - Inside a dedicated directory `foo/`, avoid repeating a long parent prefix on every file (`foo/foo.bar.<ext>`) unless the toolchain or multi-file type convention strictly requires matching prefixes.
    - **No single-file sub-directories:** Never create a sub-directory holding only one implementation file (or one implementation file + one entry file). Keep it as a single file until at least two real role files exist.
    - **Toolchain-constrained form:** Where the toolchain mapping shows a sub-directory changes qualified names with no re-export able to preserve them, or breaks directory-level private sharing, split into well-named sibling files inside the owning feature folder and note why in the toolchain mapping.
  - **Real code decomposition vs file-only splitting (DX + honesty):**
    - *Real decomposition (default):* Extract distinct top-level types, pure/stateless sub-modules, and self-contained collaborator types with clear state ownership and small typed context/parameter objects. Never slice lines mechanically into helper functions taking many raw mutable/reference arguments.
    - *File-only splitting of one monolithic class/type:* Splitting one large class across multiple files without separating state ownership or responsibilities improves file navigation, **not** class decoupling. Use it only as an explicitly chosen behavior-preserving Pass 1 when a monolithic stateful type lacks automated runtime verification — **never** report file-only splitting as completed class decomposition. Disclose the combined monolithic type size and remaining coupling transparently, and offer concrete collaborator extraction in Gate 2.
- **F2 — Split on responsibility and cognitive-load signals, not arbitrary line counts.**
  - **Signals requiring decomposition:** Multiple unrelated reasons to change; multiple distinct types/components packed in one file; filenames joining unrelated concepts (`a-and-b`); banner comments or region markers dividing distinct sub-responsibilities; registration/routing tables mixed with implementations; repeated merge conflicts; needing search to navigate; or monolithic functions/methods combining many sequential phases or dispatching across many distinct variants.
  - **Balanced discipline:** Never split a genuinely single-role file solely because it passes an arbitrary line cutoff. Conversely, never hide behind "length alone is not a signal" or "one feature per file" to skip inspecting huge files — inspect every large file's nested/helper types, sections, and monolithic functions before judging it single-role.
- **F3 — Group by feature or cohesive role, never by generic kind.** No project-wide `utils/`, `helpers/`, `common/`, `shared/`, `types/`, or `misc/` buckets. Move single-user helpers to their owner; shared definitions to Layer 0 topic modules (`S1`/`S2`); shared pure algorithms to Layer 1 pure libraries.

## 6. Clean tree (`C1–C4`) & Verification (`V1–V2`)

- **C1 — Outputs stay out.** Build outputs, caches, IDE/tool state folders, and downloaded dependencies stay outside the tree or ignored by version control.
- **C2 — Scratch stays out.** Temporary analysis, experiments, one-off scripts, logs, dumps, and profiles stay in one ignored scratch area or outside the repository. Keep-worthy experiments become examples; once code ships, every rule applies.
- **C3 — Ignoring is not untracking.** Already-committed artifacts remain tracked after adding ignore rules; untrack them (`git rm --cached`) with user approval. Keep tracking reproducible build inputs (lockfiles, required metadata).
- **C4 — Packages ship an allowlist.** Modules published or packaged by file list explicitly allowlist shipped files.
- **V1 — Tests stay with their module.** Unit/module tests live inside the module or in a companion test module beside it (same layer, referencing nothing above it, referenced by no shipped module). Multi-module integration tests live beside the Composition Root or in a dedicated integration suite outside shipped code. Shared test helpers form a test-support module never referenced by shipped code. Fixtures are resources (`R1`).
- **V2 — Enforce boundaries mechanically.** Prefer build-system-enforced module boundaries; where layers are directories in one build unit, enforce them with an import lint rule or architecture test. Any new enforcement check counts as verified only after a **negative test** proves it rejects a real forbidden reference (not a syntax or missing-name error) and passes again when reverted.

## 7. Where things go

| Item | Location |
|---|---|
| Type or constant belonging to one module (including its API types) | That module; exported only if consumers need it |
| Type, constant, route, key, or ID shared by modules that may not reference each other | Layer 0 cohesive topic/contract module (`S1`, `S2`) |
| Platform capability needed by a domain service (storage, network, OS, SDK) | Contract in Layer 0, implementation in Layer 1 `platform`, wiring in Layer 2 |
| UI / presentation reading domain state and dispatching actions | Layer 1 `ui` referencing Layer 1 `domain` and Layer 0 (`L3`) |
| Rendering, media, typography, or widget-host utilities used only by views | Layer 1 `ui` (shared UI kit), not `platform` I/O (`L3`) |
| Cross-cutting capability (logging, clock, IDs, metrics) | Standard library contract if present; else Layer 0 contract + Layer 1 implementation + Layer 2 wiring |
| Ubiquitous read-only view utility (text lookup, stateless UI style helpers) | Dedicated Layer 1 module initialized once by Layer 2; weigh DX before mass constructor DI (`S4`) |
| Variants per OS, device, or vendor | One Layer 1 `platform` module per variant behind one Layer 0 contract; Layer 2 selects |
| Raw FFI or native declarations (even with one consumer) | Layer 0 bindings module, separate from pure definitions when non-native consumers exist; behavior built on it is Layer 1 |
| Message, IPC, or HTTP contract between execution units | Cohesive Layer 0 contract module; generated or mechanically cross-checked on the other side (`S3`) |
| External configuration schema & defaults; reading env, files, flags, persistent storage | Layer 0; Layer 2 Composition Root (or wired Layer 1 adapter) (`S4`) |
| Database schema, migrations, queries | Owning Layer 1 `platform` storage module (`R1`) |
| Reusable UI components and their styles/assets | Layer 1 `ui` module, styles and assets beside the component (`R1`) |
| App shell: window/routing bootstrap, dependency wiring, startup | Layer 2 |
| Dev/debug/diagnostic overlays, sandboxes, and test harnesses | Separate dev build target or compile-excluded hook files stripped from shipped builds (`L4`) |
| Plugin contract; host discovery/loading | Layer 0; host's Layer 2 module |
| Compiled-in plugin; separately loaded plugin artifact | Layer 1 registered by Composition Root; its own Layer 2 module referencing only the contract |
| Framework-fixed files (file-system routes, special framework/runtime folders, manifests) | Where required; keep thin and delegate logic to the owning layer module (`L5`) |
| Mixed `utils` / `common` module | Split: single-user helpers to owner; Layer 0 definition helpers to Layer 0 topic module; shared pure algorithms to Layer 1 `pure` library |
| Generated code | Build output directory, or committed inside the exposing module with an automated staleness check (`S3`) |
| Unit tests, fixtures, shared helpers, integration tests | Unit tests & fixtures beside module (`V1`, `R1`); shared helpers in `outside` test-support; integration tests beside Composition Root |
| Developer scripts, code generators, benchmarks | `tools/` directory (`outside`); shipped code never references them |
| Shared workspace tooling configs (lint, compiler, formatter, build presets) | `tools/` (`outside`); never mixed into Layer 0 or Layer 1 |
| Infrastructure, deployment, and environment definitions | Dedicated `infra/` or `deploy/` directory (`outside`); shipped code never references them |
| Vendored or third-party source | Dedicated vendor directory, exempt from these rules, treated like an external dependency |
