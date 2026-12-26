# Rust Versions Since 1.80

## Read When

Use this index for toolchain upgrades, MSRV compatibility, edition changes, removed or renamed APIs, and newly introduced diagnostics. Coverage is Rust 1.80 through 1.101.0.

Version links provide the relevant migration and behavior details. They select from the official notes; the full list for each release is under Compatibility Notes in [RELEASES.md](https://github.com/rust-lang/rust/blob/stable/RELEASES.md). For an upgrade, consider applicable changes between the current and target versions; for an API question, read only the relevant version and practice section.

## Version Index

| Version | File | Official deprecation or migration content | Additions without required action |
|---|---|---|---|
| 1.80.0 | [1.80](1.80.md) | `unexpected_cfgs` requires declaring custom cfgs; `time` before 0.3.35 fails to build; three lints become hard errors; 1.80.1 fixes a float miscompilation | `LazyLock`/`LazyCell`, exclusive range patterns, `size_of` in the prelude |
| 1.81.0 | [1.81](1.81.md) | `PanicInfo` renamed; `wasm32-wasi` deprecated; sorts panic on inconsistent `Ord`; panics abort at `extern "C"` | `#[expect]`, `core::error::Error`, `fs::exists` |
| 1.82.0 | [1.82](1.82.md) | Edition 2024 preparation: `&raw`, `unsafe extern`, `#[unsafe(...)]` attributes; `binary_search` can pick a different equal element; wasm `multivalue` and `reference-types` on by default; `explicit_builtin_cfgs_in_flags` deny | `use<..>`, `Option::is_none_or`, `cargo info`, `aarch64-apple-darwin` Tier 1 |
| 1.83.0 | [1.83](1.83.md) | `crate_type`/`crate_name` inside `cfg_attr` hard error; Fuchsia target aliases removed; `-Csoft-float` deprecated; macOS deployment target in linking | Const eval with `&mut` and statics, new `io::ErrorKind` variants, `Option::get_or_insert_default` |
| 1.84.0 | [1.84](1.84.md) | `wasm32-wasi` removed; MSRV-aware resolver opt-in; new coherence errors; unsupported calling conventions hard error | Strict provenance APIs, `isqrt` |
| 1.85.0 | [1.85](1.85.md) | Edition 2024 migration; `set_var`/`remove_var` unsafe in 2024; `home_dir` Windows fix; `c_char` signedness change on many embedded targets | Async closures, `AsyncFn`, tuple `FromIterator` |
| 1.86.0 | [1.86](1.86.md) | `wasm_c_abi` hard error, so `wasm-bindgen` needs 0.2.89 or later; `cenum_impl_drop_cast` hard error; `missing_abi` warns; `i586-pc-windows-msvc` removal announced; debug null-pointer checks | Trait upcasting, `get_disjoint_mut`, safe `#[target_feature]` |
| 1.87.0 | [1.87](1.87.md) | `i586-pc-windows-msvc` removed; `env::home_dir` undeprecated; safe intrinsics trigger `unused_unsafe`; two trait-object lints become hard errors; format width and precision limited to 16 bits; Windows `advapi32` no longer linked | `Vec::extract_if`, anonymous pipes, `use<..>` in traits |
| 1.88.0 | [1.88](1.88.md) | `--nocapture` deprecated; `#[bench]` hard error; vector types in non-Rust ABIs without the target feature hard error; Cargo cache GC opt-out; `dangerous_implicit_autorefs` warns | `let` chains (edition 2024), `cfg(true)`, naked functions |
| 1.89.0 | [1.89](1.89.md) | `elided_named_lifetimes` superseded; `dangerous_implicit_autorefs` deny; `missing_fragment_specifier` hard error; wasm C ABI change; last Tier 1 `x86_64-apple-darwin` | `_` const arguments, file locks, `Result::flatten` |
| 1.90.0 | [1.90](1.90.md) | `lld` default linker with opt-out; `x86_64-apple-darwin` Tier 2; `MSG_NOSIGNAL`; `home_dir` with empty `HOME` | `cargo publish --workspace` |
| 1.91.0 | [1.91](1.91.md) | `semicolon_in_expressions_from_macros` deny; binding drop order; new pointer lints; `/usr/local/lib` no longer linked automatically on Apple targets; invalid `#[should_panic]`/`#[link]` errors; 1.91.1 fixes | `Path::file_prefix`, `BTreeMap::extract_if`, `build.build-dir` |
| 1.92.0 | [1.92](1.92.md) | Never-type fallback lints deny; `invalid_macro_export_arguments` deny; `panic=abort` unwind tables with opt-out; shorter temporary lifetimes in `pin!` and formatting macros | `RwLockWriteGuard::downgrade`, `new_zeroed` |
| 1.93.0 | [1.93](1.93.md) | Misplaced `#[test]` hard error; `deref_nullptr` deny; bundled musl is 1.2.5 and needs `libc` 0.2.146 or later; `cargo publish` leaves no `.crate`; 1.93.1 fixes an ICE, a Clippy false positive, and `wasm32-wasip2` file descriptor leaks | `MaybeUninit` slice APIs, `Vec::into_raw_parts`, `VecDeque::pop_front_if` |
| 1.94.0 | [1.94](1.94.md) | Closure captures change, which can move drop timing without an error; glob-imported macros that share a std macro's name are ambiguous; 1.94.1 fixes regressions and bundled tar CVEs | `<[T]>::array_windows`, `LazyLock::get`, Cargo config `include` |
| 1.95.0 | [1.95](1.95.md) | Custom target-spec JSON no longer accepted on stable, stated as no action for stable users; `use $crate::{self}` and more ambiguous imports are errors; `Eq::assert_receiver_is_total_eq` deprecated | `cfg_select!`, `if let` guards, `core::range::RangeInclusive`, `Vec::push_mut`, `hint::cold_path` |
| 1.96.0 | [1.96](1.96.md) | `-Csoft-float` removed; `uninhabited_static` deny; duplicate `export_name`/`link_name`/`link_section` resolve to the last one in 1.96.x only; wasm undefined symbols become link errors, with the official restore flag; `core::range` migration deferred to a future edition; registry CVEs | `core::range::{Range, RangeFrom, RangeToInclusive}`, `assert_matches!` |
| 1.97.0 | [1.97](1.97.md) | v0 symbol mangling default, legacy scheme nightly-only; `linker_messages` lint; `pin!` no longer deref-coerces; `std::char` module items marked for deprecation | `CARGO_BUILD_WARNINGS`, bit-isolation integer APIs |
| 1.98.0 | [1.98](1.98.md) | Derived `PartialOrd` can call `Ord::cmp`, which changes results for inconsistent types; `invalid_runtime_symbol_definitions` deny; more glob ambiguities hard error; stricter `repr(transparent)`; 1.98.1 fixes a vtable miscompilation, so update rather than pin 1.98.0 | Algebraic float operations, `format_into` |
| 1.99.0 | [1.99](1.99.md) | Legacy integral modules such as `std::i32` fully deprecated; atomic `fetch_update` deprecated in favor of `try_update`; `no_mangle_generic_items` hard error; Cargo disables incremental compilation in CI; 1.99.1 fixes an x86_64 FFI `bool` miscompilation and two other regressions | C-variadic function definitions, `Layout::for_value_raw`, Cargo `debug` profile |
| 1.100.0 | [1.100](1.100.md) | Never-type fallback is `!` in every edition and `Infallible` aliases `!`; `box` patterns removed; ABI-changing ARM target features rejected; no host tools for i686 Windows; new Cargo build-directory layout; 1.100.1 fixes unrecognized `Iterator` implementations, so use it instead of 1.100.0 | Never type `!`, `Allocator` for `Vec` and `Box`, `DropGuard`, `[lints.cargo]`, `global-min-publish-age` |
| 1.101.0 | [1.101](1.101.md) | `vec::from_elem` deprecated; stricter expression `cfg` and match guards; `let_underscore_drop_guard`, `no_link_attributes` and `unstable_imports` (deny); C ABI zero-sized type changes; Cargo stops leaking `OUT_DIR` to `cargo run` and prefers the Git CLI | `#[optimize]`, `SyncView`, `Vec::try_remove`, `String::into_chars`, Cargo `build.profile`, `install.profile` and `trim-paths` |

## MSRV and Upgrade Policy

- Declare `rust-version` in every published `Cargo.toml`; Cargo refuses older toolchains with a clear error, `cargo add` picks compatible dependency versions, and resolver 3 prefers MSRV-compatible dependencies but can fall back to incompatible versions when no compatible candidate satisfies the requirements.
- Publish an MSRV policy (for example "latest minus two releases") so downstream users can plan. An MSRV increase can accompany a minor release under that policy, but it still prevents older compilers from building the new version; announce the requirement explicitly.
- Set `msrv = "1.NN"` in `clippy.toml` so Clippy suggestions respect the MSRV, and run one CI job on the MSRV toolchain with `--locked`.
- Upgrade the toolchain first. Address new diagnostics and behavior changes while keeping the declared MSRV and edition. Raising `rust-version` is a separate decision: `vec![x; n]` replaces deprecated `vec::from_elem` on older compilers too, but using `Vec::try_remove` unconditionally requires 1.101.

## Verify

`cargo +<target> build --all-targets`, `cargo +<target> clippy --all-targets`, `cargo +<target> test`, plus the benchmarks when a version file lists a behavior change in sorting, linking, or allocation. For a library, also `cargo +<msrv> check --locked`.
