# Engineering judgment

Start with what a user must still be able to do and which data must remain true. A successful command, green dashboard or faster query is not that outcome. Use these questions to make a decision, not as mandatory headings.

## Decide what is safe to do now

1. **Identify the target independently of the command.** Check environment, account/Region, cluster, database, writer or reader, and the identity in use. A shell prompt or hostname alone is weak evidence, particularly after failover. If two signals disagree, stop before mutations and resolve the discrepancy.
2. **Find the costly mistake.** Is the dominant risk a lost acknowledged write, duplicate charge, stale read, downtime, exposed secret, or excess spend? An analytics replica may tolerate delayed results; an authorization check may not. Ask only for missing constraints that would change the answer.
3. **Compare intervention with waiting.** Estimate how quickly harm is growing, what a change might make worse, and how long it takes to recover. Favor the smallest reversible action that addresses the mechanism. If correctness is uncertain, preserve the original data and the evidence needed to reconstruct it. Waiting is not neutral while corrupt writes continue.
4. **Bound the experiment.** Choose a copy, partition, tenant or small batch that limits exposure and still tests the hypothesis. Specify the signal that permits expansion and the one that stops it. A small tenant does not establish safety for the hottest tenant.
5. **Separate proposal from execution.** Read access is not change authority. A request for a command does not establish the target, permission to run it or an acceptable loss window. If a necessary precondition is missing, give a safe way to check it instead of a runnable destructive sequence.

## Calibrate the recommendation

For a consequential decision, explain what you observed, what you infer, and what would reverse the recommendation. Use the product guide to distinguish a hard limit from a planning estimate. If the candidate is irreversible, name the last reversible step and a recovery route after it, or say why you would not proceed.

**Example:** A reporting query uses 90% of CPU during a quiet batch window. If the batch still finishes in time and checkout meets its latency target with adequate peak headroom, a new index may just slow every order write. Keep the current plan and watch overlap with checkout. If the batch now spills into peak demand and checkout waits on the same resource, first compare a bounded schedule or concurrency change with [indexing the query](performance-optimization.md).

**What changes the answer:** if checkout is already failing, switch to [containment](incident-response.md). If the reported CPU is a single busy core but requests queue on a lock, neither extra cores nor an index follows from that evidence.
