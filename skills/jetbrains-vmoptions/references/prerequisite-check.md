# Runtime and Baseline Check

Use this check before making any version-sensitive JetBrains IDE VM option recommendation.

## Required baseline

Collect or explicitly mark unknown:

| Field | Preferred evidence | Why it matters |
|---|---|---|
| IDE product and full build | **Help | About** | Identifies the product instance, not the runtime by itself |
| Boot runtime vendor, version, and build | **Help | About** plus `jcmd <pid> VM.version` when available | Controls flag availability and behavior |
| Runtime home/path | `jcmd <pid> VM.system_properties` or IDE logs/About | Distinguishes bundled from overridden runtime |
| Bundled or custom runtime | Runtime path plus boot-runtime override state | A custom runtime need not match the IDE release |
| OS and architecture | About/system properties | Some defaults and features are platform-specific |
| Effective launch options | `jcmd <pid> VM.command_line` | Shows what started the target process |
| Effective flags | `jcmd <pid> VM.flags -all` | Shows initialized values and flag origins |
| Existing custom options | **Help | Edit Custom VM Options** or confirmed override file | Required to produce a safe delta or full file |
| Affected process | Process list, profile, or PID | IDE options do not tune Gradle, test, or build JVMs |
| Reproducible symptom and evidence | Profile, thread dump, GC log, JFR, OOM, or timing | Determines whether any VM change is justified |

System RAM and CPU count are supporting context, not sufficient reasons to force heap or thread values.

## Runtime identification order

1. Start with **Help | About** and record the complete runtime line, IDE build, OS, and architecture.
2. Identify the actual IDE process PID. In remote development, identify the backend process; the local client is a different process boundary.
3. If the matching JBR/JDK provides `jcmd`, use that tool against the IDE PID:

```
jcmd <pid> VM.version
jcmd <pid> VM.command_line
jcmd <pid> VM.flags -all
jcmd <pid> VM.system_properties
```

4. Record the runtime path and determine whether it is inside the IDE installation/bundle or points to a custom location. Check the product's boot-runtime selector and configuration only as supporting evidence; the running process is authoritative.
5. Read the active custom options through **Help | Edit Custom VM Options**. Also check whether a product-specific VM-options environment variable or Toolbox configuration overrides that file.

If `jcmd` is unavailable or attach is denied, do not fabricate the missing values. Use About, the IDE log, and the active options file, and label effective flags as unverified.

## Do not confuse these runtimes

| Runtime/process | Controlled by IDE `.vmoptions`? | Where to investigate instead |
|---|---:|---|
| Local IDE frontend process | Yes, for that IDE instance | IDE custom VM options |
| Remote IDE backend | Only its backend options | Remote host/backend configuration |
| Project SDK/JDK | No | Project Structure / SDK settings |
| Gradle daemon | No | Gradle JVM and `org.gradle.jvmargs` |
| Maven importer/build JVM | Not necessarily | Maven runner/importer JDK and options |
| Run/debug or test JVM | No | Run/debug configuration |
| Kotlin daemon or other child process | No | Owning tool's process configuration |

JetBrains documents that the IDE boot runtime and the application/project runtime are separate. Do not use `java -version` from an arbitrary terminal as proof of the IDE runtime.

## Version decision

After identifying the actual runtime:

- **JBR 17, 21, or 25:** continue, but verify the exact build because included collectors and obsolete flags can differ.
- **Non-JBR runtime:** use its vendor's matching documentation and source; do not label JBR behavior as applicable.
- **Other or unknown major:** restrict the response to collection and runtime-independent diagnostics. Do not map it to the nearest supported version.

An IDE build-to-JBR table can help locate likely artifacts, but it is never the deciding input because users can select a custom boot runtime.

## Candidate option preflight

Where safe and available, test recognition with the exact runtime binary before editing the IDE configuration:

```
<runtime-home>/bin/java <candidate-options> -version
```

Then check the option names and defaults exposed by that binary:

```
<runtime-home>/bin/java -XX:+PrintFlagsFinal -version
```

JBR 17 and 21 change the default of `IgnoreUnrecognizedVMOptions` to `true` (JBR-3793); the JBR 17.0.14 b1367.22 and 21.0.9 b1038.91 sources still declare `true`, while upstream OpenJDK and JBR 25.0.5.1 b635.102 declare `false`. With the 17.0.14 and 21.0.9 release binaries, `java -XX:+NoSuchOption -version` exits 0 without a message, and JBR 17 silently accepts `-XX:+ZGenerational`, which it does not define. On those majors, add `-XX:-IgnoreUnrecognizedVMOptions` to the recognition test, or confirm that the option name appears in the `PrintFlagsFinal` output.

This only confirms that the standalone runtime accepts or exposes an option. The restarted IDE process still must be checked with `VM.command_line` and `VM.flags -all`, and performance must be measured separately. Unlike a standalone `java` run, an IDE on JBR 25 also starts with an unknown option, because the [common default options at `idea/2026.3.2`](https://github.com/JetBrains/intellij-community/blob/idea/2026.3.2/bin/common.vmoptions) include `-XX:+IgnoreUnrecognizedVMOptions`; a successful IDE start does not show that an option name is valid.

## Security mitigation options

On 2026-11-24 JetBrains published the Java4Shell advisory (CVE-2026-114938). The HotSpot Base64 decoding intrinsic can write out of bounds on x86-64 CPUs with AVX-512 VBMI when it decodes attacker-controlled Base64; ARM64, including Apple Silicon, is not affected. IDEs bundling JBR 17 (17.0.6 and later), 21, or 25 are affected until updated.

- The IDE releases listed in the advisory add `-XX:-UseBASE64Intrinsics` to their default VM options. The first mitigated version differs by product and release line; take it from the advisory's table instead of inferring it. Before updating, JetBrains' workaround is the same line added through **Help | Edit Custom VM Options**, followed by a restart.
- Whether the option is still needed depends on the runtime version that the target process runs, as shown by `jcmd <pid> VM.version`:
  - **JBR 25.0.5.1 or later:** not needed. [JBR 25.0.5.1 b635.102](https://github.com/JetBrains/JetBrainsRuntime/releases/tag/jbr-release-25.0.5.1b635.102) is rebased on OpenJDK 25.0.5.1, and the advisory lists 25.0.5.1 as Oracle's fixed version. A manual copy is harmless, but it can make Base64 decoding slower and can be removed.
  - **ARM64, any runtime:** not needed. A manual copy can be removed; an IDE that supplies the option by default still applies it. The items below that keep or add the option are for x86-64.
  - **JBR 25 below 25.0.5.1:** needed. Keep it wherever it is present in a delta, comparison condition, or rollback, even though it can make Base64 decoding slower, and add it if it is missing.
  - **JBR 21:** not needed from [21.0.13.1 b1163.136](https://github.com/JetBrains/JetBrainsRuntime/releases/tag/jbr-release-21.0.13.1b1163.136), which is rebased on OpenJDK 21.0.13.1 and has the same source fix. Keep it in the same way on earlier builds.
  - **JBR 17:** keep it in the same way until JetBrains states that the confirmed JBR build contains the upstream fix. The advisory's 17.0.21.1 is an Oracle version; no JBR 17 build with the fix was found on 2026-12-24.
  - **Non-JBR boot runtime:** keep it in the same way until the vendor's advisory lists the confirmed build as fixed. Vendors use their own build numbers, so do not apply the JBR threshold.
- Do not infer the answer from an IDE version number. IntelliJ IDEA 2026.3.0.1 bundles JBR 25.0.4.1 and supplies the option; 2026.3.1 bundles 25.0.5.1 and [no longer supplies it](https://github.com/JetBrains/intellij-community/commit/9366713f92e82a9e9d29a705c87dbcb90b60ee6f). Other products use other numbers: the advisory lists RustRover 2026.3.1.1 as a release that adds the option. An IDE that no longer supplies the option but runs on an older custom boot runtime has no default mitigation, so add the line manually on x86-64.
- The default need not appear in the installation's `.vmoptions` file; IntelliJ IDEA 2026.3.0.1 for macOS aarch64 supplies it through `Contents/Resources/product-info.json`. Confirm the value on the target process with `jcmd <pid> VM.flags`, which lists `-XX:-UseBASE64Intrinsics` when the option is applied and omits the flag when it is at its default (`true`); `VM.flags -all` shows the value either way. A standalone `java -XX:+PrintFlagsFinal -version` shows the runtime's own value, not the IDE's launch options.
- Do not suggest `-XX:UseAVX=2`, even where other advisories propose it. JetBrains warns that it prevents JBR 25 from starting on ARM64: a standalone `java` exits with `Unrecognized VM option`. With the IDE's default `-XX:+IgnoreUnrecognizedVMOptions` the option is ignored instead, so it helps in neither case.
- The IDE update covers the IDE process and remote development backends, which receive the same defaults. Project JDKs, Gradle and Maven daemons, tests, and run configurations need the vendor's fixed JDK or the same option in their own configuration.

## Evidence record

For every version-sensitive claim, retain this shape in the answer or working notes:

| Claim | Runtime/build | Evidence type | Revision/source | Verified on target process? |
|---|---|---|---|---|
| Example: selected collector | JBR 25.0.4 build … | Runtime-selected value | `VM.flags -all` capture | Yes |
| Example: ergonomic selection code | JBR 25.0.4 source | Source declaration | commit and file URL | No; source only |
| Example: bundled `-Xmx` | IDE build … | IDE bundle value | active/default options file | Confirm after restart |

## Sources

- [JetBrains: Change the boot Java runtime of the IDE](https://www.jetbrains.com/help/idea/switching-boot-jdk.html)
- [JetBrains: Advanced configuration and VM-options precedence](https://www.jetbrains.com/help/idea/tuning-the-ide.html)
- [JetBrains Runtime repository and release/build matrix](https://github.com/JetBrains/JetBrainsRuntime)
- [JBR-3793 commit changing the `IgnoreUnrecognizedVMOptions` default](https://github.com/JetBrains/JetBrainsRuntime/commit/19c6253d8f4fb2730c42c7a0d8ee4547b5947489) and the declarations in `globals.hpp` at [JBR 17.0.14 b1367.22](https://github.com/JetBrains/JetBrainsRuntime/blob/jbr-release-17.0.14b1367.22/src/hotspot/share/runtime/globals.hpp), [JBR 21.0.9 b1038.91](https://github.com/JetBrains/JetBrainsRuntime/blob/jbr-release-21.0.9b1038.91/src/hotspot/share/runtime/globals.hpp), and [JBR 25.0.5.1 b635.102](https://github.com/JetBrains/JetBrainsRuntime/blob/jbr-release-25.0.5.1b635.102/src/hotspot/share/runtime/globals.hpp)
- [Oracle JDK 25 `jcmd` command reference](https://docs.oracle.com/en/java/javase/25/docs/specs/man/jcmd.html)
- [JetBrains: Java4Shell vulnerability advisory](https://blog.jetbrains.com/security/2026/11/java4shell-vulnerability/)
- Bundled JBR version (`runtimeBuild`) in `dependencies.properties` at [`idea/2026.3.1`](https://github.com/JetBrains/intellij-community/blob/idea/2026.3.1/build/dependencies/dependencies.properties) and [`idea/2026.3.2`](https://github.com/JetBrains/intellij-community/blob/idea/2026.3.2/build/dependencies/dependencies.properties)
