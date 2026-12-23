# Caveman Style Reference (full mode, file-only)

This file specifies how the brief body is rewritten in caveman **full** mode and exactly which substrings stay in normal prose.
It applies to the saved Markdown only — chat / questions / status messages stay in full natural prose at all times.

The rules here are derived from the standalone `caveman` skill (the `full` intensity level of its earlier releases) and adapted for an executable work-instruction artifact rather than conversational replies.
Where caveman's defaults would risk technical ambiguity in a brief, this document tightens the rule.

**Caveman is a register transform, not a content reduction.** Every rule below applies to *how* prose is written (articles, fillers, phrasing, sentence shape).
None of them apply to *what* the brief contains.
Before converting prose, establish a content inventory from the input, reviewed evidence, and user decisions: requirements, conditions, quantities, execution stages, deliverables, and handoffs. Preserve that inventory, its separate bullets, required field order, and nested checklist depth through conversion. Do not claim parity by imagining an unseen normal-mode output.
If a caveman rule below would force you to drop a fact, a bullet, or a distinct concern to satisfy a register goal, the rule yields — correctness and completeness always beat compression.

---

## Two Hard Rules

1. **Brief file body uses caveman full mode, except `## Open Questions` and any bullet whose meaning would become ambiguous.**
   Those exceptions stay in normal prose because clarity beats register.
2. **Chat / interaction surfaces are normal prose.** Always.
   No caveman in halt messages, interview questions, recommended answers, save reports, validator dialogs, edit confirmations.

Both rules are absolute.
There is no situation in which they invert.

---

## Full-Mode Conversion Rules (apply to brief body)

The rules below operate on **register only**.
They never reduce bullet count, never merge two distinct concerns into one bullet, and never drop facts.
If applying a rule would change *what is said*, skip the rule for that bullet. Apply `plain-language.md` first: the reader must still recover the actor, action, condition, and result. Keep articles or connective words when their removal creates ambiguity; register never outranks usability.

Drop:

- Articles: `a`, `an`, `the`, only when the referent remains clear.
- Filler: `just`, `really`, `basically`, `actually`, `simply`, `literally`, `obviously`.
- Pleasantries: `please`, `kindly`. Preserve epistemic qualifiers such as `probably`, `may`, `appears`, and `unconfirmed` when they express uncertainty; never turn an inference into a confirmed fact.
- Throat-clearing intros: `In order to …`, `It is worth noting that …`, `One thing to consider is …`.

Compress (register-only — never collapse meaning):

- **Truly-redundant phrasal verbs → single verb.** Allowed only when the long form adds no information beyond the short form.
  Whitelist examples: `make use of` → `use`, `take into account` → `consider`, `give consideration to` → `consider`, `carry out` → `do`.
- **Adjectival pile-ups → one adjective**, but only when the extras are synonymous.
  `large extensive comprehensive refactor` → `big refactor`.
  **Not** `large urgent customer-facing refactor` → `big refactor` (urgency and surface area are distinct facts).
- **Formal words → familiar, precise synonyms.** `utilize` → `use`, `subsequently` → `then`, `prior to` → `before`. Keep a precise technical term when the shorter word changes its meaning.

**Forbidden (these are content compression, not register compression):**

- Replacing a verb that names a specific action with a generic one that drops the action's nature.
  `implement a solution for the cache invalidation race` → `fix race` is a content drop ("implement a solution for" is doing real work — saying *what* the work is).
  Keep the specific verb; only drop the truly redundant phrasal scaffolding around it.
- Merging two bullets that describe two distinct concerns.
  Caveman shortens each bullet, never combines them.
- Dropping qualifiers that pin scope, threshold, or condition (`only on cold start`, `≤ 5KB gzipped`, `iOS Safari 17+`).

Allow:

- Sentence fragments.
  `Prop gets new reference each render. Memoize prop value with useMemo.`
- Pattern: `[thing] [action] [reason]. [next step].`
- Arrows for chained causality if the chain is short and the referents are obvious: `inline obj prop → new ref → re-render`.

---

## Auto-Clarity Carve-Outs (stay in normal prose)

Inside the brief, these substrings are **never** caveman-rewritten:

| Region | Why preserved |
|---|---|
| Code blocks (fenced / inline) | Code is code. |
| File paths, directory paths, glob patterns | Routing artifacts. |
| Function names, identifiers, type names, env var names | Verbatim referents. |
| PR numbers (`PR #128`), issue numbers, commit hashes, URLs | Verbatim referents. |
| Error strings (quoted) | Must match logs / search verbatim. |
| Negation, conditions, uncertainty, and obligation (`not`, `only if`, `may`, `must`, `should`) | Preserve their scope and strength; they are meaning, not filler. |
| Quantitative expressions (numbers, units, thresholds, versions, environment conditions) | They define acceptance and compatibility; `30Hz`, `≤ 5KB gzipped`, `iOS 17+`, and `only on cold start` must survive intact. |
| `# [<type>] <title>` line | Title format is contract. |
| `## ` and `### ` section headers | Validator parses these. |
| `## Work Type` value (`feat`, `refactor`, …) | Validator parses this. |
| `[confirmed]` / `[inferred]`, `Evidence:`, `Confirm by:` tokens | Evidence classification and locator contract. |
| `### Stage N — <name>` and execution field labels, including briefset `No-op when`, `No-op handoff`, `Verify`, `Inputs`, and `Expected` | Validator and worker parse stage order, verification, and handoff grammar. |
| Indentation under `- Ends when:` | Preserves stage-local completion checklist depth. |
| `- N/A — <reason>` escape hatch token | The literal `N/A —` is a contract token; the reason after the em dash is caveman. |
| The `(proposed)` marker on entry-point bullets | Validator parses this. |
| Checklist marker `- [ ]` / `- [x]` | Validator parses this. |
| Entire `## Open Questions` section body | Questions are read by humans deciding what to clarify; full prose preserves nuance and avoids ambiguous fragments. |

Step-order-sensitive content stays in normal prose when fragment-style compression would obscure the order:

- `## Execution Plan` field values — keep precondition, deliverable, handoff recipient, and replan condition explicit.
  Caveman may shorten value prose, but must not merge fields, remove stages, flatten `Ends when`, reorder stages, drop paths/commands/inputs/expected signals, or hide what next stage receives.

- `## Reproduction` numbered step list — write each step as a clear fragment but never collapse two steps' conjunctions into one bullet.
  If a sequence requires `then` / `next` / `before` / `after` to remain unambiguous, keep those words.
- `## Behavior Contract` invariants and verification methods — the contract is what the downstream agent diffs against.
  Ambiguity here costs more than tokens saved.
- `## Acceptance Criteria` checklist items — each item must be individually checkable.
  Fragments OK, ambiguous fragments not.
- `## Side Effect Checkpoints` checklist items — same as Acceptance Criteria.
- `## Constraints` API-shape / contract / version-pin constraints — these are legal-style statements; preserve precision.
- Any bullet carrying a numeric threshold, unit, version, frequency, platform version, or environment condition — keep the exact expression and the qualifier that scopes it.
- Any bullet describing an **irreversible** or **destructive** action (data deletion, schema migration, force-push, rate-limit raise) drops back to normal prose, mirroring caveman's standard Auto-Clarity rule for destructive ops.

When in doubt: write normal prose.
Caveman never wins over correctness.

---

## Per-Section Guidance

### `## Work Type`

The bare type token (`feat`, `refactor`, …).
Single line, no prose.
Caveman doesn't apply because there's nothing to compress.

### `## Current State (As-Is)`

Caveman OK.
Each bullet is one fragment describing today's behavior.

- Normal: `LoginForm validates email only on blur — users do not see the error until they try to submit.`
- Caveman: `` `LoginForm` email validate on `onBlur` only. User no see error till submit. ``

Every load-bearing bullet still starts with `[confirmed]` or `[inferred]`.
Keep stable evidence locator or `Confirm by:` probe explicit even when surrounding prose is terse.

### `## Desired Outcome (To-Be)`

Caveman OK.
Mirror As-Is structure.

- Normal: `LoginForm shows the email error live while the user is typing.`
- Caveman: `` `LoginForm` show email error live as user type. ``

### `## Reproduction` (`fix` only)

Per-line caveman OK; **step order stays clear**.
Keep `then` / `next` / `before` / `after` when they carry the order.

- OK: `Steps: load /login on iOS Safari 17, type "foo@bar", submit. Result: "invalid credentials" toast. Expected: success.`
- Avoid: `Load login type submit fail toast.` (collapses 3 steps into one fragment, order lost.)

### `## Baseline Measurement` (`perf` only)

Numbers, units, methods stay verbatim.
Surrounding prose caveman.

- OK: `Current: TTFB p95 = 420ms over 1000 req, k6 local on M1 Pro, dev build. Target: p95 ≤ 250ms same setup.`

### `## Behavior Contract` (`refactor` only)

Locked behaviors and verification methods stay precise.
Caveman the prose around them, but never compress the invariant itself into ambiguity.

- OK: `` Locked: public methods of `UserService` (signature, return shape, thrown errors). Contract: `src/user/__tests__/UserService.test.ts` pass unchanged. Verification: full suite + 3 manual scenarios in `docs/qa/user-service.md`. ``
- Avoid: `Lock UserService.` (lost the contract.)

### `## Scope` → `### In Scope` / `### Out of Scope`

Caveman OK.
Out of Scope bullets must still name the *specific* thing — caveman compresses prose, not specificity.

- OK: `` Do not change `PaymentService` interface — other team depend on it. ``
- Bad (already bad pre-caveman): `Don't touch unrelated code.` Caveman doesn't fix lazy guardrails.

### `## Constraints`

Legal-style statements stay precise.
Caveman the connective tissue only.

- OK: `Bundle size delta ≤ 5KB gzipped.`
- OK: `Tauri v2 plugin only — v1 not on table.`
- Avoid: `Bundle small.` (lost the threshold.)

### `## Related Files / Entry Points`

Path / identifier / PR number stays verbatim.
The one-line purpose after the em dash is caveman.

- OK: `` `src/auth/LoginForm.tsx` — email validate logic live here. ``
- OK: `PR #128 — last year Tauri v1 attempt; ref prior constraints.`

### `## Execution Plan`

Stage grammar is a contract, not prose decoration.
Preserve every stage and use exact labels in exact order:

```markdown
### Stage N — <name>
- Starts when: <precondition>
- Work: <bounded outcome>
- Deliverable: <artifact or state handed forward>
- Ends when:
  - [ ] <stage completion criterion>
- Handoff: <next stage or overall verification, including what it receives>
- Replan when: <condition, or None — <reason>>
```

Optional `- Worker decision:` stays separate and only holds bounded reversible choice.
Briefset children also preserve these fixed-position fields exactly:

```markdown
- No-op when: <observable condition, or None — <reason>>
- No-op handoff: <recipient and evidence path, or None — <reason>>
- Verify: `<command or bounded inspection>`; Inputs: <concrete input>; Expected: <observable signal>
```

Paths, commands, input identity, expected exit/output/state, and whether successors continue, skip, or replan are Auto-Clarity content; never shorten them away.

- Caveman OK: `- Work: Build stable theme preference contract; no consumer API change.`
- Caveman OK: `- Handoff: Stage 2 receive preference contract and provider capability state.`
- Bad: `- Work/Handoff: Build theme then UI.` (merged fields; lost deliverable and recipient.)
- Bad: `- Done: tests pass.` (wrong field and flattened `Ends when` checklist.)

Auto-Clarity applies when compression obscures time, ownership, or transfer.
Keep normal prose for field value if worker could misread what starts now, what finishes stage, what next stage receives, or what discovery forces replanning.

### `## Side Effect Checkpoints`

Checklist items.
Each item individually checkable.
Fragments OK, ambiguous fragments not.

- OK: `- [ ] Login E2E pass (cypress/e2e/login.cy.ts).`
- OK: `- [ ] Existing session cookie format compatible — existing user no need re-login.`
- Avoid: `- [ ] Login still work.` (caveman of `Login still works.` is fine, but the original was already too vague.)

### `## Acceptance Criteria`

Same rule as Side Effect Checkpoints.
Measurability survives caveman; vagueness does not become OK.

- OK: `- [ ] Email error appear after 500ms debounce while user type.`
- OK: `- [ ] Lighthouse Performance ≥ 90 (mobile).`

### `## Open Questions`

**Normal prose only — caveman does not apply to this section.** Open Questions contain only non-blocking user-owned decisions with safe defaults.
Compressing the question text risks losing the nuance that makes the question answerable.
Write each bullet as a complete, naturally phrased question.
Identifiers, paths, and quoted strings still stay verbatim per the standard carve-outs.

- OK: `- [non-blocking] Should Linux show a disabled Settings section? — Default: hide unsupported section; Reconfirm before: Linux release scope is approved.`
- Avoid: `- Linux unsupported: hide or disable?` (missing normal prose, safe default, and reconfirm milestone.)

---

## Worked Conversion (single bullet)

Normal prose:

> The `LoginForm` component currently validates the email field only on the `onBlur` event, which means the user does not actually see the validation error until they try to submit the form.

Caveman full:

> `LoginForm` validate email on `onBlur` only.
> User no see error till submit attempt.

Both carry the same technical claim.
The comparison is about preserved meaning and identifiers; no word-count target applies.

---

## Negative Examples (do not do)

- **Caveman in chat.** "Halt.
  Anchor missing.
  Send more." → wrong; chat uses normal prose.
  Correct: "I can't ground the brief from this input alone.
  Missing PROBLEM and TARGET — can you add a couple of lines?"
- **Caveman in section headers.** `## State Now` instead of `## Current State (As-Is)` → wrong; the validator parses headers.
- **Caveman of error strings.** `"invalid cred"` instead of `"invalid credentials"` → wrong; error strings must match the source verbatim.
- **Caveman of paths.** `` `LoginForm` `` instead of `` `src/auth/LoginForm.tsx` `` → wrong; the entry point loses its routing power.
- **Caveman of order-sensitive multi-step repro.** `migrate drop column backup` → wrong; collapses three steps into ambiguity.
  Keep the conjunctions.
- **Caveman of execution structure.** `Stage 1 build, Stage 2 check` → wrong; drops required fields, deliverables, nested completion checks, handoffs, and replan boundaries.
  Preserve full stage grammar and apply caveman only to field values.
- **Switching to `ultra` or `wenyan` (`ultracave` and `megacave` since version 3.1.0).** Out of scope for this skill.
  Stay in `full`.
