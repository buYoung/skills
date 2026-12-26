# Vite 7/8 Build and Plugins

## Read When

Read for resolved Vite 7 or 8 dynamic import/chunk/import graph, CSS/modulepreload, `import.meta.glob`, Rollup/Rolldown splitting, non-ESM entry exports, plugin capability, or measured dev/build performance. Combine UI-framework guidance for rendering/Compiler semantics with this reference for adapters. Use deployment, migration, or SSR guidance when implicated.

## Collect Inputs

Identify the relevant `chunk`, `exports`, `plugin`, or `dev-performance` paths and exact Vite/Node/plugin versions. For `exports`, check the resolved bundler version, entry source, external dependencies, output format, and consuming code. For `chunk`, collect production bundle, active bundler/config key, import/module owner, fixed interaction, cache/deploy requirement, rollback point, optional framework-boundary evidence, and optional performance or migration evidence. For `plugin`, collect the capability gap, existing chain, exact Vite/bundler compatibility, maintenance/config cost, fallback/rollback, authority, and optional migration evidence. For `dev-performance`, collect the exact startup/full-reload/HMR symptom and baseline, module/request counts, browser cache/extensions/proxy conditions, plugin timing evidence, experimental-version pin, third-party plugin compatibility, and rollback point.

## Decision Sequence and Table

1. Select one responsibility. 2. Apply the exact version/bundler gate. 3. Compare current/built-in behavior. 4. Select one minimum action. 5. Run responsibility-specific verification.

| Observation | Selection | Action | Related guidance |
|---|---|---|---|
| UI-framework lazy path lacks boundary/interaction/baseline | inspect framework behavior | Read framework guidance and gather current evidence | framework guidance |
| UI-framework lazy boundary evidence is present | output evaluation | Preserve its boundary and metric; compare version-native output | none |
| Generic path lacks module owner/interaction/baseline | blocked | Do not invent a framework boundary | none |
| Entry mixes a default export with `export *` from an external module | output compatibility | Compare the emitted API with the consumer, not just the build status | [External re-exports](#external-re-exports) |
| Generic default output meets goal | retain defaults | No manual splitting | none |
| Vite 7 measured cache/initial/shared-dependency problem | minimal Rollup split | Change one evidenced `build.rollupOptions.output.manualChunks` boundary | none |
| Vite 8 measured cache/initial/shared-dependency problem | minimal Rolldown split | Prefer one evidenced `codeSplitting` rule; do not add deprecated `manualChunks` | none |
| Migration requires a splitting change | migration-owned split | Apply one native Rolldown rule, compare output, preserve arrival evidence | none |
| Framework-owned chunk output regresses | rollback | Restore Vite config and return output evidence | none |
| Generic chunk regression | rollback | Restore config/boundary | none |
| Built-in/current config solves plugin gap | no new plugin | Use existing capability | none |
| Existing compatible plugin solves gap | configure existing | Minimum config edit | none |
| Framework-specific plugin semantics are unresolved | framework owner first | Preserve exact Vite/bundler/plugin evidence | framework guidance |
| Vite 7 with `@vitejs/plugin-react` v6 requested | blocked compatibility | Keep a Vite 7-compatible plugin or complete Vite 8 arrival first | none |
| Vite 8 with `@vitejs/plugin-react` v5 | staged retain | Keep v5 at 5.2.0 or later unless a separate plugin-major need is authorized; 5.1.4 accepts Vite only through 7 | none |
| `@vitejs/plugin-react` v6 replaces existing inline Babel or Compiler config | external Babel adapter | Use authorized `@rolldown/plugin-babel`; preserve the existing Compiler options for `reactCompilerPreset` | none |
| `@vitejs/plugin-react` 6.1+ native Compiler is separately authorized | experimental native Compiler | Use the `compiler` option with a peer-compatible `oxc-transform-react`; do not switch an existing Babel Compiler integration as part of a plugin-major upgrade | framework guidance |
| Plugin lacks exact Vite/bundler compatibility or authority | blocked | Return user decision need | none |
| Dev slowness lacks a comparable baseline or simpler cause audit | measure first | Check browser, resolver, barrels, plugins, and warmup evidence | none |
| Vite 8.1+ bundled-dev trial (SSR from 8.4, highly experimental) is authorized, pinned, and compatible | reversible experiment | Enable only for the measured large-module path | none |
| Bundled-dev plugin/feature incompatibility or neutral result | rollback | Restore unbundled dev | none |

## Actions and Prohibitions

For `chunk`, measure defaults before one reversible rule and preserve the active bundler's native config contract. Prohibit fake UI-framework boundaries, blanket vendor chunks, tiny first-screen splits, unanalyzable paths, Vite 7's removed `splitVendorChunkPlugin`, and Vite 8's unsupported object or deprecated function `manualChunks`. For `plugin`, prove the gap and compare built-in/current paths; prohibit installation without authority and establish framework semantics from the current project and relevant framework guidance before validating an adapter. Keep Vite core, framework-plugin major, and Compiler adoption separately reversible. For `dev-performance`, remove measurement confounders and inspect plugin/resolve work before an experimental bundled-dev trial; never present experimental behavior as a stable default.

## External re-exports

For CJS, IIFE and UMD, check the resolved Rolldown version even on a Vite patch upgrade. [Vite 8.4.5](https://github.com/vitejs/vite/blob/v8.4.5/packages/vite/package.json) requests `~1.5.1`; [8.4.6](https://github.com/vitejs/vite/blob/v8.4.6/packages/vite/package.json) requests `~1.6.0`. [Rolldown 1.6.0](https://github.com/rolldown/rolldown/releases/tag/v1.6.0) counts an entry's `export * from 'dep'` when selecting the export mode if `dep` is external.

For example, suppose the only other export is `export default function make() {}` and `dep` exports `helper`. With automatic exports, 1.5.1 returned the function directly and dropped the external names. In 1.6.0, `const api = require('./entry.cjs')` exposes `api.default()` and `api.helper`. Test the same properties on the browser global for IIFE and UMD; supply the external's global name in `build.rolldownOptions.output.globals` and load that dependency first.

For this mixed entry, setting `output.exports` to `'named'` silences `MIXED_EXPORTS` without restoring the old callable shape. Forcing `'default'` fails with `INVALID_EXPORT_OPTION`. If the public API must stay callable, keep a default-only entry and expose the named exports separately rather than silently breaking existing consumers. This change does not require rewriting ESM imports or default-only outputs.

## Uncertainty and Regressions

Continue diagnosing output failures and compatibility gaps. Without a baseline, avoid speculative splitting and performance claims, but repair evidenced behavior/configuration defects. Defer unsupported or unconfirmed plugin/experimental choices and correct or revert regressions in output, CSS, caching, interaction, startup, or HMR.

## SSR Build and Analysis

A server build and a client build have different resolution, externalization, and asset responsibilities. Inspect both outputs with [SSR integration](vite-ssr.md); a working client dependency optimizer does not prove production server imports resolve. Preserve existing framework Compiler semantics while configuring the Vite adapter.

Build analysis through `devtools` has separate experimental, package, and command conditions that changed in Vite 8.3; see [runtime diagnostics](vite-client-runtime.md#diagnostic-mode-and-version-boundaries). Neither analysis output nor a successful config load establishes a performance gain without comparable measurements.

## Exact Adapter Compatibility

Before choosing plugin/adapter versions, inspect their actual `peerDependencies` together, including required transformation runtimes. Do not infer compatibility from a shared major label or choose a plausible-looking latest adapter. If installation is unavailable, use installed/lockfile metadata or official package/release evidence; mark unresolved combinations unconfirmed instead of presenting a guessed version as compatible.

When keeping plugin-react v5 on Vite 8, use 5.2.0 or later: [5.1.4](https://registry.npmjs.org/@vitejs/plugin-react/5.1.4) declares its `vite` peer only through `^7.0.0`, and [5.2.0](https://registry.npmjs.org/@vitejs/plugin-react/5.2.0) adds `^8.0.0`. The changelog on `main` has no 5.2.0 entry; use the changelog at the [`plugin-react@5.2.0` tag](https://github.com/vitejs/vite-plugin-react/blob/plugin-react@5.2.0/packages/plugin-react/CHANGELOG.md) or the published package metadata.

For the Babel React Compiler path, check `@vitejs/plugin-react`, `@rolldown/plugin-babel`, `@babel/core`, and `babel-plugin-react-compiler` as one dependency chain. Preserve the existing explicit Compiler target and mode in `reactCompilerPreset`. Patch versions matter: plugin-react 6.0.0 declares the optional plugin-babel peer as `^0.1.7`, which does not admit 0.2.x; 6.0.1 adds `^0.2.0` and 6.2.0 adds `^0.3.0`. Select a pair supported by the actual selected versions and ensure Babel core is provided. See the [upstream peer conflict](https://github.com/vitejs/vite-plugin-react/issues/1144), [plugin release history](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react/CHANGELOG.md), and [Babel Compiler integration](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react/README.md#babel-react-compiler).

The experimental native path (plugin-react 6.1.0+) replaces Babel with the `compiler` option and the optional `oxc-transform-react` peer. 6.1.2 declares that peer as `^0.152.0`; 6.2.0 widens it to `>=0.152.0 <0.157.0`, and 6.4.0 to `>=0.152.0 <0.165.0`. 6.4.0 also adds `compiler.experimentalSsrTransform`, off by default, for the experimental Compiler SSR transform in server environments. Since 6.1.1, recoverable Compiler diagnostics are not logged by default. 6.1.1 added `compiler.logDiagnostics`, and 6.1.2 deprecates it in favor of `compiler.reportDiagnostics`, although the README still shows `logDiagnostics`. Check the installed patch before naming the option, and keep diagnostics visible during adapter verification. See [native Compiler integration](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react/README.md#rust-react-compiler).

## Verify

For `exports`, exercise the built entry through the real loader and check both the default and an external named export when applicable. For `chunk`, compare the same production interaction, graph, bytes, duplicates, CSS/modulepreload, cache, and trigger. For `plugin`, verify ordering, apply mode, dev/build, and output under the resolved Vite/bundler pair. For `dev-performance`, repeat the same cold start, full reload, and HMR interaction with browser/proxy conditions fixed, then verify plugin behavior and correctness.

For package-based chunk filters, inspect both matching and non-matching module paths on POSIX and Windows. Match complete package names and subpaths, not a naming-family prefix: a rule for `react` and `react-dom` must not accidentally absorb unrelated `react-*` packages. Check overlapping group precedence against the required output boundary.

## Result and Related Guidance

Report the graph, adapter, diagnostics, or measured comparison relevant to the task. Use [migration](vite-7-to-8-migration.md), [deployment](vite-deployment.md), [SSR integration](vite-ssr.md), and framework guidance directly. Preserve established boundaries, options, and metrics unless the task requires changing them.

Fact sources: [Vite 7 build options](https://v7.vite.dev/config/build-options), [Vite 8 build options](https://vite.dev/config/build-options), [Vite performance](https://vite.dev/guide/performance), [Vite 8 migration](https://vite.dev/guide/migration), [Vite 8.1 bundled dev](https://vite.dev/blog/announcing-vite8-1), [Vite 8.4 SSR bundled dev](https://vite.dev/blog/announcing-vite8-4#highly-experimental-bundled-dev-mode-for-ssr), and [`@vitejs/plugin-react` changelog](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react/CHANGELOG.md).
