# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.9.0] - 2026-12-24

### Added

- Added `clear-writing` for drafting, revising, and reviewing practical documents using ISO 24495-1 principles.
- Added `pi-package-creator` for building, validating, and publishing Pi packages, with starter examples and guidance for Pi v1.11.0.
- Added `dba-guide` with version-specific administration guidance, defaults, and lifecycle dates for eleven database products.
- Added `layered-module-structure` for designing, auditing, and restructuring modules with three layers and one-way dependencies.
- Added `blender-gamedev` for modeling game assets in Blender, with optional Python automation.
- Added `rust-guide` with guidance on Rust language features, common libraries, and practical coding patterns.
- Added README and usage guide support to `document-writing`, with checks against published packages and quick-start instructions.

### Improved

- Improved `document-writing` with evidence-based outlines, checks for missing or unsupported claims, and revisions limited to the requested scope.
- Improved installation and first-use guides with prerequisite checks, verified link destinations, and clearer next steps.
- Improved design system documents with component specifications, platform constraints, and provisional defaults for mockups awaiting approval.
- Improved `skill-creator` with independent design proposals and a combined review.
- Expanded `agents-md-generator` with coding rules for task scope, function extraction, type safety, and external data validation.
- Improved both task brief variants with clearer instructions and earlier parallel execution of independent tasks.
- Improved `release-it` guidance on version selection, interactive confirmations, dry runs, and recovery after failed releases.
- Added side-by-side visual checks to `blender-gamedev` revisions to preserve distinct material finishes.

### Fixed

- Fixed build examples and Grammar-Kit and JFlex setup instructions in `jetbrains-plugin-development`.
- Corrected `release-it` guidance for CalVer, changelog presets, and `setup-node`.
- Corrected `rust-guide` guidance on thread detachment, thread-per-connection designs, and disabled logging.

### Changed

- Made cold-pickup checks opt-in for both task brief variants. Request a check explicitly to run it.
- Replaced the five-round task brief review loop with structural validation and up to two content and intent checks.
- Disabled automatic invocation in Codex for skills that require an explicit request.
- Marked `skill-creator`, `code-review`, `react-guide`, `vite-guide`, and `task-brief-creator-caveman` as reviewed in the catalog.

### Removed

- Removed `biz-opportunity-scout`, `linear-issue-creator`, `linear-issue-worker`, `linear-issue-reviewer`, and `orchestration`.

## [1.8.1] - 2026-09-09

### Internal

- Removed redundant `document-writing` validation jobs from CI and release workflows.

## [1.8.0] - 2026-09-09

### Added

- Added `document-writing` for human-readable structured documents, with ten routed document types, design system templates, branding guidance, design direction workflows, structural validation, and fixture-backed behavior and selection evals. Design System Documents keep product UI and storefront visual assets in separate output sets, and any in-scope digital storefront is researched from current first-party material.
- Added React 18/19 SSR, streaming, and hydration guidance, plus Vite 7/8 SSR integration guidance.

### Improved

- Expanded `kysely-converter` to cover query authoring, modification, refactoring, and type error diagnosis, with Kysely 0.29.5 guidance.
- Improved code reviews with full uncommitted-change coverage, version-specific behavior tracing, and false-positive checks.
- Separated defects from maintainability feedback in code reviews, with verdicts provided only when requested.
- Improved `agents-md-generator` with source tracing, preservation checks, and confirmation before managing existing content.
- Improved `release-it` guidance with version selection, step-by-step confirmations, cancellation, and remaining-state reporting.
- Added requirement-based evaluation guidance to `system-prompt-creator`, including evidence and comparisons across prompt revisions.
- Expanded `typst-creator` guidance for long documents, exports, and presentations, with compatibility checks across seven stable releases.
- Improved both task brief variants with clearer requirement questions, bounded review rounds, and complete briefset examples.

### Fixed

- Fixed `document-writing` guidance for storefront contracts, PNG validation, grounded FDD reviews, and policy applicability.
- Fixed `agents-md-generator` detection of multiline Gradle declarations.
- Updated `jetbrains-plugin-development` guidance to IntelliJ 2026.2.2 and required public APIs.
- Fixed `jetbrains-vmoptions` guidance to use actual runtime evidence, minimal tuning changes, restart verification, and rollback.
- Fixed path, Markdown structure, and dependency validation in both task brief variants.

### Changed

- Required `[hard]` or `[deferred]` on every top-level Out of Scope exclusion in task briefs, or only `None — <reason>` in the section.
- Required `Route:` labels and separate filesystem entry points for task brief route references.
- Changed `release-it` confirmations to native y/n prompts with decline as the default.

### Removed

- Removed the unused `veo-prompt-director` skill.
- Removed the standalone `feature-design-doc` package after merging its create, update, fact-check, normalize, template, and validator contracts into `document-writing`.

## [1.7.1] - 2026-08-10

### Fixed

- Fixed `orchestration` so it no longer activates automatically.

## [1.7.0] - 2026-08-10

### Added

- Added separate `react-guide` and `vite-guide` skills, with Vite v8 support.

### Improved

- Improved `task-brief-creator` to produce definitive work instructions instead of ambiguous handovers.
- Improved the Typst skill with support for versions 0.13, 0.14, and 0.15.

### Fixed

- Fixed `iterative-self-review` so it no longer activates automatically.

### Removed

- Removed the retired `react-vite-guide` skill and outdated React composition and performance references.

## [1.6.0] - 2026-07-06

### Added

- Added `orchestration` for explicit multi-agent task orchestration workflows.
- Added `fable5` operating instructions and skill guidelines for agent workflow guidance.

### Improved

- Improved `agents-md-generator` to produce an `Ownership Map` instead of a `Folder Structure` section.
- Improved `task-brief-creator` guidance.

### Fixed

- Fixed `iterative-self-review` instructions.

### Internal

- Updated release tooling and repository guidance.

## [1.5.0] - 2026-06-11

### Added

- Added `iterative-self-review` for repeated improvement using a delegated sub-agent — passes the sub-agent a minimal prompt focused on the user query and work output, and runs only on explicit user requests.
- Added `feature-design-doc` for FDD workflows.
- Added `prompt-engineering.md` and `delegated-review-loop` documentation.

### Improved

- Improved `task-brief-creator` and `task-brief-creator-caveman` guidance.
- Improved `system-prompt-creator` and `agents-md-generator` guidance.

## [1.4.0] - 2026-05-10

### Added

- Added decision tables to `task-brief-creator` for capturing user choices before brief handoff.
- Added content coverage self-checks before `task-brief-creator` hands off a brief.

### Improved

- Improved briefset guidance and examples for the new decision-table workflow.

### Changed

- Replaced Stage 4 branch-walking interviews with user decision tables.
- Clarified caveman mode as a writing register, not a content compression step.

## [1.3.0] - 2026-05-07

### Added

- Added `analysis-skills` and `devops-skills` plugin bundles to the install instructions.

### Improved

- Listed `jetbrains-plugin-development` as Available and moved `ux-design-guide` back to Under Evaluation in the README.
- `agents-md-generator`: Cleaner `AGENTS.md` updates with refreshed Working Agreements; user content stays preserved under `## Custom Instructions`.

### Internal

- Refreshed the project's own `AGENTS.md` to match the current repository layout.
- Added the `2026-05-07-json-query-explanation-review` review folder under `agents-md-generator/updates/`.

## [1.2.0] - 2026-05-05

### Added

- Added the `grill-me` skill for `task-brief-creator`.
- Added the `task-brief-creator-caveman` skill.

### Removed

- Removed an unusable skill from the catalog.

### Internal

- Updated release automation to include the Claude plugin version.

## [1.1.0] - 2026-05-01

### Added

- Added `agents-md-generator` helper scripts `loc_to_limit.py`, `detect_monorepo.py`, and `parse_sections.py` for character budgets, monorepo detection, and update-mode section parsing.

### Improved

- Improved `task-brief-creator` with type-conditional sections (Reproduction, Baseline Measurement, Behavior Contract) for fix, perf, and refactor briefs.
- Improved `task-brief-creator` validation to check type-conditional section bodies and verify Entry Points paths point at real files.
- Improved `task-brief-creator` Stage 3 codebase review to allow Serena, ast-grep, and short-lived subagents instead of inline tools only.
- Improved `task-brief-creator` examples with a "Picked Up Cold — Coding Agent's First Actions" block and clarified that saved briefs are work instructions.
- Improved `agents-md-generator` with a 6-step Execution Workflow and a "Single-Context Execution (No Subagents)" scope boundary.
- Improved `agents-md-generator` monorepo detection by adding moonrepo and Buck2 markers.
- Improved `agents-md-generator` to prefer Serena MCP symbol tools for read-only exploration, with rg, grep, and find as fallback.
- Improved `agents-md-generator` working agreements so tests and lint guidance only appears when the user asks for it.

## [1.0.0] - 2026-04-30

### Initialize

- `agents-md-generator`: Use when creating or updating `AGENTS.md` from repository structure.
- `task-brief-creator`: Use when turning rough implementation notes into scoped work briefs.
- `code-review`: Use when reviewing commits, ranges, or files from a production code perspective.
- `code-security-audit`: Use when checking a codebase for OWASP-aligned security risks.
- `kysely-converter`: Use when converting raw SQL into type-safe Kysely code.
- `react-vite-guide`: Use when designing, implementing, or improving React 19 and Vite screens.
- `ui-guide`: Use when documenting UI style rules from the actual codebase.
- `ux-design-guide`: Use when reviewing usability, accessibility, and layout issues in an existing UI.
- `doc-coauthoring`: Use when drafting docs, proposals, technical specs, or decision records.
- `typst-creator`: Use when creating Typst documents, reports, papers, or slide content.
- `system-prompt-creator`: Use when designing production-ready system prompts from requirements.
- `release-it`: Use when configuring `release-it`, release workflows, or changelog generation.
- `jetbrains-vmoptions`: Use when tuning JetBrains IDE VM options and memory settings by version.
- `jetbrains-plugin-development`: Use when designing or implementing IntelliJ Platform plugins.
- `biz-opportunity-scout`: Use when evaluating markets, unit economics, and competitive positioning.
- `veo-prompt-director`: Use when structuring Google Veo video generation prompts.
- `linear-issue-creator`: Use when creating structured Linear main issues and sub-issues. - private only
- `linear-issue-worker`: Use when implementing work from Linear sub-issues. - private only
- `linear-issue-reviewer`: Use when reviewing completed Linear sub-issues against done criteria. - private only
