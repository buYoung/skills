# Termination Triggers

Three categories, nine triggers. Evaluate in priority order each iteration; the first trigger that fires ends or pauses the loop.

User clarification is **not** a termination trigger. It is a Phase B routing branch handled in `routing_rules.md`. If the current iteration accepted any non-minor fix, defer the user question until a new verification round confirms those fixes.

There is no hard iteration cap. The loop continues until every non-minor item is resolved, unless a defensive or convergence trigger proves the loop cannot currently make progress.

## Priority order

Evaluated in Step 6 of every iteration:

1. **Regression** (Defensive)
2. **Verifier invalid report** (Defensive)
3. **Sub-agent invocation failure** (Defensive)
4. **Oscillation** (Convergence)
5. **Stable findings** (Convergence)
6. **No-progress safeguard** (Convergence)
7. **Clean pass** (Positive)
8. **Severity floor** (Positive)
9. **No-op iteration** (Convergence)

Defensive triggers come first because rollback or failure reporting must outrank optimism. Convergence triggers that prove the loop cannot productively improve come before positive triggers so a stalled loop is not presented as success. There is intentionally no `hard_cap`: non-minor findings are retried until fixed, clarified, hedged, or blocked by a convergence/defensive trigger.

## Defensive triggers

### 1. Regression
- **Definition**: This iteration's response has more blocker- or major-severity issues than the previous valid iteration.
- **Detection**: Deterministic count of the `blocker` and `major` findings that remain after routing. Leave out every rejected finding, whatever the reason, every finding downgraded per `report_format.md`, and every finding the user has already decided on.
- **Action**: Stop. Discard the current response and adopt the previous valid iteration's response as final. Surface the regression in metadata.

### 2. Verifier invalid report
- **Definition**: The sub-agent's report violates `report_format.md` enforcement for two consecutive attempts after re-call. Invalid examples include missing `artifact_inspections`, missing `skipped_artifacts`, missing uncertainty fields, or `verdict: issues_found` with no reportable items. Two problems do not make the report invalid: for a finding without a direct quote, downgrade that finding; for `verdict: clean` with listed items, read the verdict as `issues_found`. Handle both per `report_format.md` and continue.
- **Detection**: Deterministic schema and cross-field check against `report_format.md`.
- **Action**: Stop. Adopt the last iteration whose report was valid. If no prior valid iteration exists, adopt the current draft and surface the verifier failure in metadata.
- **Rationale**: Without a valid verifier report, no positive trigger can be trusted.

### 3. Sub-agent invocation failure

Sub-agent call failures are classified before they affect iteration state.

#### Transient / environmental failures

Retry with the byte-identical prompt for the same round, up to three attempts:

- Agent thread limit or capacity error.
- Rate limit.
- Network reset, gateway timeout, or 5xx provider/API failure.
- Spawn failure whose message indicates environment rather than malformed input.

If all three attempts fail, convert to `sub_agent_failure`, stop, and surface the retry log.

#### Permanent / content-driven failures

Stop the current round and surface `sub_agent_failure` without guessing or self-recovering:

- Empty response.
- Truncated response.
- Banned tool attempt.

A complete report that violates `report_format.md`, including a cross-field mismatch or missing inspection records, is not an invocation failure. Handle it through trigger #2.

## Convergence triggers

### 4. Oscillation
- **Definition**: A semantic issue is accepted in one iteration and rejected, or rejected then accepted, in another iteration of the same loop. A single flip is sufficient. A rejection logged as `redundant` is not a flip, because the finding was already accepted and its fix is confirmed. Uses the rejection log defined in `routing_rules.md`.
- **Detection**: The same semantic issue appears with opposing accept/reject decisions across any two iterations, ignoring `redundant` rejections.
- **Action**: Stop. Adopt the response from the iteration where the main agent last rejected the oscillating finding, then surface the oscillation.

### 5. Stable findings
- **Definition**: The set of `blocker` and `major` findings that remain after routing, selected the same way as in trigger #1, is not empty and is semantically identical to the previous iteration's.
- **Detection**: A separate sub-agent (equivalence judge) is asked, "Are these two issue sets semantically equivalent?" — yes/no only. No similarity scores or numeric thresholds. If ambiguous, treat as "not equivalent" and continue.
- **Action**: Stop. Further iterations would only reproduce the same findings. Adopt the current response, including the fixes accepted in this iteration, and tell the user which of them were not re-verified.

### 6. No-progress safeguard
- **Definition**: For two consecutive iterations, at least one accepted non-minor fix was applied, but the total `blocker + major` count did not decrease.
- **Detection**: Deterministic count across valid iterations, counted the same way as in trigger #1.
- **Action**: Pause the loop and report the stall to the user. If the user ends it there, adopt the current response and say which fixes were not re-verified. The fix may not address the root cause, or the finding may require user intent that has not been supplied.
- **Rationale**: This replaces a hard cap without allowing silent infinite churn.

## Positive triggers

**Gating precondition for every positive trigger:** The Step 5.5 routing-completion gate in `routing_rules.md` must have passed for the current iteration, and there must be no pending Phase B user-decision item. If the gate has not passed or a user decision is still pending, no positive trigger may fire.

**Verdict handling:** Use the verdict after the correction in `report_format.md`. `clean_pass` requires `verdict: clean`. `severity_floor` may evaluate a report with `verdict: issues_found`, but only after routing has resolved, downgraded, rejected, or completed user decisions for every non-minor issue.

### 7. Clean pass
- **Definition**: Sub-agent report has `verdict: clean`, `issues=[]`, `missing=[]`, `unverified_assertions=[]`, a complete `artifact_inspections` manifest, present `skipped_artifacts`, and the Step 5.5 routing-completion gate passed.
- **Action**: Stop. Adopt the current response.

### 8. Severity floor
- **Definition**: All remaining findings are `minor` or downgraded, all non-minor findings are resolved, downgraded per `report_format.md`, or rejected with logged reasons, all Phase B user decisions are completed, the Step 5.5 routing-completion gate passed, and trigger #9 does not apply.
- **Action**: Stop. Adopt the current response and surface residual minor items only when useful. Always list downgraded `blocker` and `major` findings, as described under "Final response metadata schema".

## Post-positive convergence

### 9. No-op iteration
- **Definition**: The report had findings and routing rejected every one of them, at least one for a reason other than `redundant`. Nothing was accepted, downgraded, hedged, or left as a residual minor, and no Phase B user-decision item remains.
- **Action**: Stop. Adopt the current response and surface why the loop stopped, including the rejected findings.
- **Distinction from Stable findings**: Stable = the same `blocker` and `major` findings remain after routing across iterations; no-op = every finding rejected this iteration (main-agent routing signal).
- **Distinction from Severity floor**: Severity floor = something other than a rejection remains to report, or every rejection was `redundant`; no-op = the main agent overruled the whole report, so the user should see it.

## Equivalence-judge sub-agent call (for Stable findings)

When the main agent needs to evaluate trigger #5, invoke a separate sub-agent with the two issue sets and the following constraints:

- Spawn: without the parent conversation, the same way as the verification sub-agent (Step 2 of `SKILL.md`).
- Inputs: only the two YAML issue sets (current iteration and previous iteration), each limited to the `blocker` and `major` findings that remain after routing. No reasoning, no draft, no prior verdicts.
- Question (verbatim): *"Are these two issue sets semantically equivalent? Answer `yes` or `no` only. If uncertain, answer `no`."*
- Output: a single token — `yes` or `no`.
- Forbidden: numeric scores, similarity ratios, partial answers, explanations, or any other text.

This sub-agent is distinct from the verification sub-agent and exists to keep equivalence judgments independent of the main agent's self-bias.

## Final response metadata schema

Append to the final response:

```yaml
termination:
  trigger: clean_pass | severity_floor | regression | verifier_invalid_report | sub_agent_failure | oscillation | stable_findings | no_progress | no_op
  iterations: <count>
  residual_issues:
    - severity: minor
      problem: <one-line description; for a downgraded finding, add its original severity>
  rejected_findings:
    - problem: <one-line description>
      reason: scope_creep | redundant | factually_wrong | weak_evidence
  user_decisions:
    - question: <asked>
      answer: <user's answer>
  failure_log:
    - type: transient | permanent
      cause: <one-line description>
      attempt: <number>
```

The trigger name identifies the category via the priority table above. Surface `regression`, `verifier_invalid_report`, `sub_agent_failure`, `oscillation`, `stable_findings`, `no_progress`, and `no_op` to the user; do not hide them behind a normal-looking response. Only `clean_pass` and `severity_floor` represent successful termination.

Whatever the trigger, list every `blocker` or `major` finding that was downgraded for missing evidence in `residual_issues`, unless a later iteration fixed it. The user can then see what the verifier raised without a quote.

Use empty arrays for unused metadata fields.

## Continue conditions

All must hold to proceed to the next iteration:

- No defensive trigger has fired.
- No convergence trigger has proven the loop is stalled.
- The Step 5.5 routing-completion gate has either produced at least one accepted non-minor item to integrate or identified a Phase B user-decision item.
- If an accepted non-minor item was integrated, the next round is mandatory before surfacing Phase B items.
