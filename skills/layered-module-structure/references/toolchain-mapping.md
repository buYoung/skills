# Toolchain Mapping & Recurring Traps

Read this reference at Step 1 of every task before judging code or proposing moves.

## 1. Ten mapping questions

Answer each question from the project's build manifests, command outputs, and official documentation for the exact version in use — never from stale memory. Cite the source (manifest line, command output, or doc) in the report's toolchain-mapping table. Mark `unconfirmed` only when a fact could not be checked, and `n/a` with a reason when a question does not apply. A tool the project does not already have is a proposal, not an automatic requirement.

| Question | What the answer decides |
|---|---|
| 1. What is the smallest unit that declares its dependencies to the build system? | What a module is, and where layers can be build-enforced. If the project is one unit, layers are top-level directories held by an import rule |
| 2. Does the toolchain reject dependency cycles, and at which level: build unit, package, or file? | What `L2` must check by hand or by a tool |
| 3. What hides an implementation: access modifiers, export lists, naming conventions, module descriptors? Does it work at directory level, and is a sub-directory its own visibility scope? | Form of `E2`, whether directory surfaces are enforced or absent (`E1`), and whether a split under `F1` shares private state |
| 4. Is there an entry file that re-exports? If not, what defines the public surface? Does moving code into a sub-directory change its qualified name, and can a re-export preserve it? | Form of `E1`, and whether `F1` splits into sub-directories or sibling files |
| 5. How does a module bundle files with itself and load them without depending on the working directory? | Form of `R1` |
| 6. How are low-level bindings declared, and can the other side of a language/process boundary be generated or mechanically verified from one definition? | Form of `S1` and `S3` |
| 7. Where does an executable start, and can each executable declare its own dependencies? | Composition Root and what `L4` needs |
| 8. Which directories receive build outputs, caches, and downloaded dependencies? Which generated files must stay tracked? | Entries for `C1` and `C3` |
| 9. Which files or directories does the toolchain or framework require at a fixed path? | What stays thin in place (`L5`) |
| 10. Which command prints the real dependency graph, which boundaries are already enforced (lint rule, architecture test, build check), and which tool can fail builds on forbidden imports? | Audit evidence and what `V2` already holds or could hold |

An answer of "the toolchain has no mechanism" never removes a rule's intent and never justifies importing another language's file convention. Note the gap honestly and apply the closest native form.

## 2. Recurring cross-toolchain traps

Check every trap while answering the ten questions:

1. **Declared dependencies understate real ones.** Transitive references, workspace-hoisted dependencies, and shared include/install roots let code import undeclared packages. Compare manifests against actual imports.
2. **Cycle checks cover one level only.** Build-unit cycle rejection rarely catches directory-level or file-level cycles inside one unit.
3. **A directory is not always a visibility boundary.** Where only the build unit hides symbols, do not invent fake barrel files; rely on module visibility plus clean role folders (`E1`, `F1`).
4. **A sub-directory can be its own visibility scope.** Moving code into one may require internal-visibility modifiers; where none exist at directory level, follow the constrained form in `F1`.
5. **A directory can be part of a qualified name.** Where folder path sets the qualified symbol name with no re-export to preserve it, moving a file renames symbols for all consumers, including string-based references (`F1`).
6. **One entry file can merge separate runtime contexts.** Where files in one directory build into different bundles (such as server and client), one combined re-export drags each context into the other. Use one surface per context (`E1`). A different caller is not a different context.
7. **Multiple executables in one manifest share dependencies.** `L4` needs a separate dependency declaration per execution unit, except where the toolchain builds each unit strictly from what it imports (judge `L4` there on each built artifact's contents).
8. **Build flags and conditional compilation hide coupled code.** Optional integrations or dev/debug code gated only by compile flags inside a shipped module still couple to it. Prefer separate build targets or compile-excluded hook files so release artifacts contain none of it (`L4`).
9. **Entry modules have a cost.** Broad re-exports or load-time side effects slow builds and startup. Re-export only needed names and keep entry files side-effect-free.
10. **File identity can live outside the file.** Where the toolchain tracks sidecar metadata or project index files, move them together with the source file or move through the tool.
11. **References can live in data.** Serialized assets, declaration files naming types as strings, registration by name, and reflection hold edges invisible to static import graphs. Search for them before marking code unused or moving/renaming it.

## 3. Multi-toolchain repositories

A repository spanning multiple toolchains (such as a native core under a managed or web front end) gets one mapping table per toolchain and **one unified layer map**:

- A module in one language may sit below a module in another.
- Every boundary across languages or processes (FFI, IPC, HTTP, schemas) is a contract: authoritative definition in Layer 0 on the owning side, other side generated or mechanically cross-checked (`S3`).
- Each build system sees only its own edges; list cross-language edges explicitly in the layer map's **Notes** column (which side calls which native symbol or consumes which schema).
