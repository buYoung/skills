# Report Templates

Read this reference before writing a **Design**, **Audit**, **Restructure plan (Gate 2)**, **Restructure report (Gate 3)**, or **Place** output. Keep headings and their order; omit an optional section only when it has nothing to say. **Directory tree** and **Layer map** are mandatory in Design, Audit, and Restructure; **Rule coverage** is mandatory in Audit and Restructure plan (Gate 2).

**Language:** Write all prose, headings/explanations, and table notes in the user's language. Keep module names, paths, commands, identifiers, and rule IDs verbatim.

When one request combines tasks (such as audit then restructure), use the final task's template and ensure every audit finding appears either in **Steps applied** or in **Remaining findings & recorded exceptions**.

**Persisting records:** Write the layer map into the repository only when the user asks for a written record; otherwise manifests and enforcement configs serve as the record. Because manifests cannot hold accepted exceptions, whenever a report records accepted exceptions that are not yet persisted in the repository, state clearly that they exist only in the report and offer to save them (in the project's enforcement config or a short structure document) so future audits recognize them.

## Shared building blocks

### Rule coverage (Audit & Gate 2 Plan — mandatory)

Force explicit accounting of every rule across **all non-excluded modules, sub-projects, and languages** so nothing is silently skipped or checked in only one module:

```markdown
| Area | Rules | Status | Scope / evidence (all modules & languages) |
|---|---|---|---|
| Layers & cycles | L1–L2 | clean / findings #... / not checked | <commands, manifests, internal packages & cycle checks> |
| Same-layer matrix | L3 | | |
| Minimum links & dev code | L4 | | |
| Physical layout | L5 | | |
| Shared defs & L0 cohesion | S1–S2 | | <both cross-language & same-language duplicate checks> |
| Cross-boundary sync | S3 | | |
| Config, storage & state | S4 | | <checked across every module below L2> |
| Resources | R1–R2 | | |
| Encapsulation | E1–E4 | | |
| Decomposition & buckets | F1–F3 | | |
| Clean tree & packaging | C1–C4 | | |
| Tests & enforcement | V1–V2 | | |
```

### Before → After directory tree (Audit, Gate 2 Plan & Restructure)

Show the physical structure paired side by side so the user sees layer containers, module boundaries, and split role directories at a glance. Tag each module with `L0`, `L1` (`pure` / `domain` / `ui` / `platform`), `L2`, or `outside`.

Small/medium layout example:

```text
Before                                 After
<root>/                                <root>/
├─ modules/                            ├─ core/
│  ├─ shared_types/                    │  ├─ contracts/         L0
│  ├─ billing/                         │  └─ config/            L0
│  └─ app/                             ├─ services/
└─ scripts/                            │  ├─ billing/           L1 domain
                                       │  ├─ storage/           L1 platform
                                       │  └─ ui/                L1 ui
                                       ├─ apps/
                                       │  └─ cli/               L2
                                       └─ tools/                outside
```

Large multi-role layout example (when Layer 1 has many modules across roles):

```text
<root>/
├─ core/                               L0 contracts, config, bindings
├─ domain/                             L1 domain & pure modules
├─ platform/                           L1 storage, network, OS adapters
├─ ui/                                 L1 views, screens, UI/rendering kits
├─ apps/                               L2 execution units (Composition Roots)
└─ tools/                              outside scripts, generators, benchmarks
```

For large repositories, display down to module and split-role directory depth (omitting leaf assets and generated noise) while showing every moved, created, or split folder.

### Toolchain mapping

```markdown
| Question | <toolchain> | Source |
|---|---|---|
| Module unit | | |
| Cycle check, and at which level | | |
| What hides an implementation; directory visibility and sub-directory scope | | |
| Entry file, or what defines the surface; whether a sub-directory changes qualified names | | |
| Resource access | | |
| Bindings, and cross-boundary generation or verification | | |
| Executable entry; dependencies per executable | | |
| Output, cache, and dependency directories; tracked generated files | | |
| Fixed-path files and directories | | |
| Graph command; enforcement already present, and available | | |
```

Include all ten rows (one table per toolchain) in Design, Audit, and the first Restructure report. On follow-up Restructure passes within the same session, show only changed rows (noting that unchanged rows match the prior report). Cite manifest lines, commands, or docs in **Source**; write `unconfirmed` only when unchecked, and `n/a` with a reason when inapplicable.

### Layer map

```markdown
| Module | Path | Layer | Role | References | Public surface | Notes |
|---|---|---|---|---|---|---|
| contracts | core/contracts/ | 0 | contracts | — | <entry or equivalent> | external: none |
| billing | services/billing/ | 1 | domain | contracts | <entry or equivalent> | |
| storage | services/storage/ | 1 | platform | contracts | <entry or equivalent> | owns migrations/ |
| ui | services/ui/ | 1 | ui | contracts, billing | <entry or equivalent> | |
| desktop | apps/desktop/ | 2 | app | contracts, billing, storage, ui | — (executable) | Composition Root: <entry> |
| gen | tools/gen/ | outside | tool | contracts | — | |
```

**References** lists project modules only. **Layer** is `0`, `1`, `2`, `outside`, or mixed (`1+2`) when raising an `L1` finding. **Role** is `contracts`/`config`/`bindings` (Layer 0), `pure`/`domain`/`ui`/`platform` (Layer 1), `app` (Layer 2), or `tool`/`test-support` (`outside`). Companion test or design-time extension modules share their module's row or sit directly under it.

**Notes** records cross-language edges undeclared by build systems, unenforced boundaries, Layer 0 external dependencies (with reason if accepted, finding # until then, or `proposed` in Design), and accepted deviations.

### Forbidden / excepted same-layer references

List **only** forbidden same-layer references (`Layer 2 → Layer 2`, `Domain → Platform/UI`, `UI → Platform`, `Platform → Domain/UI/Platform`, `Pure → Non-Pure`, or cycles) and explicitly accepted exceptions. Never bloat this table with allowed acyclic `UI → Domain`, `UI → UI`, `Domain → Domain`, or `Layer 1 → Pure` references (already shown in **Layer map → References**).

```markdown
| From | To | Direction kind | What it uses | Status |
|---|---|---|---|---|
| billing | storage | domain → platform | <names used> | finding <n> |
| legacy-sync | billing | platform → domain | <names used> | accepted: <DX/cost reason> |
```

Keep this section in Audits and write `None` when empty.

### Execution units

```markdown
| Unit | Role and privilege | Composition Root | References | Unneeded / dev-only references |
|---|---|---|---|---|
```

## Design

```markdown
# Structure design: <project>

## Target directory tree
<Tree with L0 / L1 (role) / L2 / outside labels.>

## Toolchain mapping

## Layer map

## Forbidden / excepted same-layer references

## Execution units

## Layer 0 contents
<Cohesive shared definitions, owning modules, cross-language contracts, and generation/verification strategy.>

## Resources
<Which module owns which resources and how they are accessed.>

## Ignore and packaging
<Ignore entries; scratch location; publish allowlist.>

## Enforcement
<What the toolchain enforces already; what low-maintenance enforcement is proposed.>

## Decisions needed
<Each item with recommended option, DX rationale, and assumption used.>
```

## Audit

```markdown
# Structure audit: <project>

## Scope & rule coverage
<Toolchains found, modules and internal packages examined, vendored/third-party/generated code set aside, how the graph was obtained.>

<Mandatory 12-row Rule coverage table covering L1–L5, S1–S4, R1–R2, E1–E4, F1–F3, C1–C4, V1–V2 across all modules and languages.>

## Before → After directory tree
<Current layout vs proposed target layout with layer/role labels.>

## Toolchain mapping

## Layer map (current)

## Forbidden / excepted same-layer references

## Execution units

## Findings
<Sorted by rule ID: L1, L2, L3, L4, L5, S, E, R, F, C, V. Number after sorting. Every finding carries all four fields.>

### <n>. <Rule ID> — <short title>
- **Where:** <path, path:line from line-numbered output, or manifest entry>
- **Evidence:** <quoted import, reference, duplicate, or path>
- **Effect:** <what this hurts in architecture or DX>
- **Fix:** <structural change, native toolchain mechanism, DX benefit, and anything it breaks or widens>

## Other observations
<Real defects outside the rules. No rule ID.>

## Migration steps
<Ordered steps following restructuring.md (noting any prerequisite re-ordering); each names the findings it resolves.>

## Decisions needed
<Consolidated user decisions; recommend the structural fix whenever DX improves, and explain concrete DX tradeoffs.>

## Not checked
<Any rule, area, or module not examined, and why. Write None if all checks ran.>
```

Omit passing rules from **Findings**. If zero findings exist, state that under **Findings** and still include **Rule coverage**, **Directory tree**, and **Layer map**.

## Restructure plan (Gate 2 — before first edit)

Present concisely before editing repository files:

```markdown
# Restructure plan: <project>

## Branch & baseline
<Current branch, working-tree cleanliness (listing any unrelated uncommitted files to leave untouched), baseline build/lint/test results.>

## Rule coverage
<Mandatory 12-row Rule coverage table proving all 24 rules were checked across every module and language.>

## Before → After directory tree
<Visual tree showing physical layer/role layout, module changes, and cohesive file splits.>

## Complete findings & planned steps
<Ordered step summary covering every finding from Gate 1 — no silent deferrals. If parallel execution was requested, note the active concurrency cap (user-specified N or default 3) and planned disjoint waves.>

## Decisions needed (confirm before edits)
<Consolidated decisions: branch/worktree choice, baseline approval if failing, **every proposed exception** (any rule) with fix/phased alternatives where applicable, and any known API/runtime-behavior tradeoffs — with DX-grounded recommendations.>
```

## Restructure report (Gate 3 — after execution)

```markdown
# Restructure: <project>

## Status
<Done, partly done, or stopped; one sentence on what remains, branch name, and baseline vs final build/lint/test result.>

## Before → After directory tree
<Actual before and after structure with layer/role labels.>

## Steps applied
| Step | What changed | Rules resolved | Verification |
|---|---|---|---|
<Verification names the command and its actual result.>

## Toolchain mapping
<Full tables on first pass; changed rows only on follow-up passes.>

## Layer map (after)

## Forbidden / excepted same-layer references

## Remaining findings & recorded exceptions
<Unresolved findings, temporary shims still present, monolithic classes that were only split across files without extracting separate collaborating types (stating combined line counts), unresolved internal cycles, and accepted exceptions with DX rationale. Note whether exceptions live only in this report or were persisted in repo config/docs.>

## Decisions needed
<Only if something still requires user input.>

## Not verified
<What could not be built, tested, or negatively checked, and why.>
```

## Place

Answer briefly in the user's language:
1. Target location (path and module) and the rule or table row that decides it.
2. Execution units the code runs in, and any Layer 0 contract required if more than one.
3. Relevant toolchain-mapping answers with their sources.
4. Any conflict with an existing bad convention (showing both locations and the rule separating them) or prerequisite structural change.
5. Layer-map row(s) added or changed, and no others.
