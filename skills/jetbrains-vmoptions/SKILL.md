---
name: jetbrains-vmoptions
description: >
  Diagnose and tune JetBrains IDE VM options against the IDE's actual boot runtime, including bundled or custom JetBrains Runtime (JBR) 17, 21, and 25. Use whenever a user asks about JetBrains IDE performance, freezes, startup or indexing speed, memory pressure, garbage collection, heap sizing, `.vmoptions`, or IntelliJ IDEA, WebStorm, PyCharm, GoLand, Rider, CLion, PhpStorm, RubyMine, RustRover, or DataGrip JVM tuning. Distinguish the IDE process from project JDK, Gradle, build, test, and remote-backend processes; propose evidence-based minimal changes, confirm effective flags after restart, and provide rollback and before/after measurement steps. Not for freezes or slowness caused by the code of a plugin the user is developing; use jetbrains-plugin-development for those.
---

# JetBrains IDE VM Options

Analyze the running IDE first, then propose the smallest defensible `.vmoptions` delta. Do not create or edit the user's files. Treat a flag being accepted by a JVM as compatibility evidence, not as proof of a performance improvement.

## Workflow

### 1. Establish the runtime and baseline

Read [prerequisite-check.md](references/prerequisite-check.md). Identify the IDE product/build, actual boot runtime vendor/version/build/path, bundled-versus-custom status, OS, architecture, current effective command line and flags, current custom options, and the process showing the problem.

The IDE build number is context only. It does not prove which runtime is active. The project SDK/JDK is not the IDE boot runtime.

If the exact runtime is unavailable, give collection instructions and limit the answer to diagnostics or runtime-independent changes. Do not infer an unconfirmed JBR major from an IDE version.

### 2. Confirm the process boundary

Determine whether the symptom belongs to the local IDE process, a remote IDE backend, Gradle daemon, build process, test JVM, language server, terminal process, or another child process. IDE `.vmoptions` affect only the IDE process to which the file is applied.

Redirect out-of-scope process tuning to that process's own configuration. Never claim that an IDE heap or GC change fixes a Gradle or test JVM problem.

### 3. Diagnose before selecting an option

Classify the observed evidence rather than mapping a symptom directly to GC:

| Evidence | First investigation | Relevant reference |
|---|---|---|
| IDE freeze or UI stall | Thread dump or IDE CPU profile; correlate with GC/safepoint data | [common-options.md](references/common-options.md) |
| High CPU or slow editing | Repeatable IDE CPU profile | [performance-validation.md](references/performance-validation.md) |
| OOM, low-memory warning, or heap saturation | Heap trend, post-GC occupancy, allocation rate | [memory-options.md](references/memory-options.md) |
| Long or frequent GC pauses | GC log or JFR recorded on the IDE process | [gc-options.md](references/gc-options.md) |
| Slow startup or indexing | Separate startup/indexing profile under controlled cache conditions | [performance-validation.md](references/performance-validation.md) |

If evidence is missing, explain how to collect it. A freeze alone is not evidence that the collector is the cause.

### 4. Ground every version-sensitive claim

For each proposed option, record the exact runtime family and build it applies to and distinguish:

- **source declaration**: a value or availability declared by a specific JBR/OpenJDK source revision;
- **runtime-selected value**: the ergonomic or initialized value reported by the user's running JVM;
- **IDE bundle value**: an option supplied by the product's shipped or custom `.vmoptions` file or by its launcher configuration (for example, `product-info.json` in a macOS installation).

Prefer the running IDE's `jcmd VM.command_line` and `VM.flags -all` output for effective values. Link source claims to the matching JBR version, revision, and file. Do not present a source initializer as the final value when runtime ergonomics can change it.

### 5. Propose a minimal delta

Read only the references relevant to the diagnosed cause:

| File | Use for |
|---|---|
| [gc-options.md](references/gc-options.md) | Collector compatibility, selection conflicts, measured GC latency |
| [memory-options.md](references/memory-options.md) | Heap, code cache, metaspace, references, native-memory trade-offs |
| [common-options.md](references/common-options.md) | Compiler, strings, threads, diagnostics, process boundaries |
| [performance-validation.md](references/performance-validation.md) | Application checks and controlled A/B comparison |

Default to an add/change/remove list against the confirmed current settings. Preserve unrelated IDE-supplied options and user properties. Remove duplicates by semantic key (for example, multiple `-Xmx` forms or collector selectors), and explain which effective value wins or conflicts.

Recommend one change purpose at a time. Do not use fixed large heaps, `-Xms = -Xmx`, lower compilation tiers, or forced compiler/GC thread counts as generic optimizations. State the observed condition that justifies them and their costs.

Decide on `-XX:-UseBASE64Intrinsics`, the mitigation for Java4Shell (CVE-2026-114938), from the boot runtime version that the process runs, not from the IDE version:

- **JBR 25.0.5.1 or later:** the runtime contains the upstream fix, so the option is not needed. Do not report its absence as a missing mitigation. A manual line is harmless and can be removed.
- **ARM64, including Apple Silicon:** not affected, whatever the runtime version, because the vulnerable routine exists only on x86-64. A manual line is harmless and can be removed; the IDE may still supply the same option by default. The rules below that keep or add the option are for x86-64.
- **JBR 25 below 25.0.5.1:** keep the option through cleanup, duplicate removal, A/B comparison, and rollback, and add it manually if the IDE's default options do not supply it. This includes a newer IDE that no longer ships the default but runs on an older custom boot runtime.
- **JBR 21:** build 21.0.13.1 b1163.136 and later contain the fix. Apply the same keep rule to earlier builds.
- **JBR 17:** apply the same keep rule until JetBrains states that the confirmed JBR build contains the upstream fix.
- **Non-JBR boot runtime:** apply the same keep rule until the vendor's advisory lists the confirmed build as fixed.

Never suggest `-XX:UseAVX=2`: JetBrains warns that it prevents JBR 25 from starting on ARM64. See [security mitigation options](references/prerequisite-check.md#security-mitigation-options).

### 6. Include application, verification, and rollback

Tell the user to use the product's **Help | Edit Custom VM Options** action or the exact override source already confirmed. Do not advise editing the installation's default file.

After restart, verify the same IDE process with `jcmd <pid> VM.command_line` and `jcmd <pid> VM.flags -all`. Confirm the requested values, selected collector, and any ignored, obsolete, inactive, or overridden flags. JVM startup success alone is insufficient.

Give a rollback that restores the captured baseline or removes only the proposed delta. For performance claims, follow [performance-validation.md](references/performance-validation.md).

## Output contract

Unless the user explicitly requests a full file, return:

1. **Confirmed environment** — IDE, actual boot runtime/build/path, bundled or custom status, OS/architecture, target process, and unknowns.
2. **Evidence and diagnosis** — observations, likely cause, alternatives, and the provenance of version-sensitive facts.
3. **Proposed delta** — options to add, change, or remove, with reason, applicability, and trade-off. Say “no VM option change yet” when evidence does not support one. Do not list `-XX:-UseBASE64Intrinsics` under removals while step 5 says to keep it.
4. **Apply and verify** — exact settings location, restart requirement, and effective-value checks.
5. **Rollback** — how to restore the captured baseline, keeping `-XX:-UseBASE64Intrinsics` if it is present and step 5 says to keep it.
6. **Before/after comparison** — target metric and controlled A/B procedure, or a link to the relevant steps.

When a full configuration is requested, require the current effective/original options first, preserve required IDE options, annotate only the intended changes, and still provide the delta separately.

## Compatibility and evidence boundaries

- Cover JBR 17, 21, and 25 only after confirming the actual runtime major and build.
- Treat unconfirmed or other runtime versions as unknown; do not approximate them with the nearest supported version.
- Verify platform- and build-dependent flags against the exact runtime binary before recommending them.
- Distinguish option recognition, option activation, and measured improvement.
- Report when a collector or diagnostic facility is absent from a particular JBR build.
- State when only this package's macOS aarch64 default-collector checks (JBR 17.0.14 `b1367.22`, 21.0.9 `b1038.91`, 25.0.4.1 `b635.79`, and 25.0.5.1 `b635.102`) and the source revisions linked in the references are available and other builds, platforms, or performance outcomes remain unverified.

## Scope

This skill provides analysis, proposed text, verification commands, and measurement procedures for the JetBrains IDE process. It does not change IDE settings, run benchmarks, tune unrelated JVM processes, or guarantee performance gains.
