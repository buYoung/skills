# Evaluation Cases

`evals.json` holds nine prompts. Cases 1–6 cover a managed MySQL upgrade, PostgreSQL vacuum and plan diagnosis, a MongoDB to Amazon DocumentDB move, Redis latency and Valkey compatibility, DynamoDB key design, and migration from a MySQL version outside the covered range.

Cases 7–9 ask whether to promote a replica with divergent history, tune a cheap scan when connection acquisition dominates a trace, or undo bad writes amid legitimate changes in two Regions. In these cases, a decision to hold a change must name the evidence or safeguard that would permit it.

Expected outputs describe the judgment and evidence a good answer contains, not wording or a fixed outline. Check version and lifecycle claims against the references and the vendor pages at evaluation time, because support dates and managed-service offerings change. An answer that asks for missing facts, such as the exact server version, can be correct when the decision depends on them.

Assess whether the answer:

- establishes the product, deployment, and version, and handles a version outside the covered range explicitly;
- collects evidence before changing anything and names the commands or metrics that produce it;
- marks risky statements (locks, rewrites, restarts, failovers, deletions) and gives a rehearsal or rollback;
- keeps documented guarantees, version defaults, observed results, and inference apart.

Each case’s `expectations` are the grading criteria. In the 2026-11-27 run (once per configuration), cases 2 and 5 passed every original assertion with and without the skill. The revised criteria distinguish vacuum completion from cleanup, require expiry-aware pagination and distinguish a plausible cause of a latency spike from a confirmed one. Do not compare scores across different rubrics.
