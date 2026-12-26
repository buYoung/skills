# RAII and Drop

## Contents

- [RAII Guards and Drop](#raii-guards-and-drop)
- [Drop Order Rules](#drop-order-rules)
- [Common Mistakes](#common-mistakes)
- [Availability by Version](#availability-by-version)
- [Practical Boundaries](#practical-boundaries)

Examples use stable APIs unless marked otherwise; see [compatibility](../../SKILL.md#compatibility). How ownership decides when a value is destroyed is in [ownership and borrowing](ownership-and-borrowing.md#ownership-borrowing-and-resource-lifetimes); lock guards in [synchronization](synchronization.md).

## RAII Guards and Drop

Tie cleanup to a value's lifetime with `Drop` so callers cannot forget it. `Drop::drop` cannot return an error and cannot `.await`; when cleanup can fail or must be asynchronous, provide an explicit consuming method and keep `Drop` as the fallback.

```rust
use std::io::{self, Write};

#[must_use = "a Transaction that is dropped without commit() rolls back"]
pub struct Transaction<W: Write> {
    writer: W,
    committed: bool,
}

impl<W: Write> Transaction<W> {
    pub fn begin(mut writer: W) -> io::Result<Self> {
        writeln!(writer, "BEGIN")?;
        Ok(Self { writer, committed: false })
    }

    pub fn write(&mut self, statement: &str) -> io::Result<()> {
        writeln!(self.writer, "{statement}")
    }

    /// Fallible cleanup goes through an explicit method; errors reach the caller.
    pub fn commit(mut self) -> io::Result<()> {
        writeln!(self.writer, "COMMIT")?;
        self.committed = true;
        Ok(())
    }
}

impl<W: Write> Drop for Transaction<W> {
    fn drop(&mut self) {
        if !self.committed {
            // Drop cannot report failure. Log it or ignore it; never panic here, because a panic
            // during unwinding aborts the process.
            let _ = writeln!(self.writer, "ROLLBACK");
        }
    }
}
```

Drop cannot return an error. Provide an explicit fallible completion operation when callers need a result, and avoid unexpected blocking during destruction. `#[must_use]` on the guard type makes `Transaction::begin(w)?;` without a binding a warning. `mem::forget` and `ManuallyDrop` skip `Drop` without unsafety, so a guard cannot guarantee that cleanup runs; leaking is safe, it is just a bug.

## Drop Order Rules

- Local variables drop in reverse declaration order at the end of their block.
- Struct fields drop in declaration order; tuple elements in order; the active enum variant's fields in declaration order.
- Variables bound in one pattern drop in reverse order of declaration within the pattern.
- Temporaries drop at the end of the enclosing statement, except that edition 2024 drops `if let` scrutinee temporaries before the `else` branch and block tail-expression temporaries before the block's locals.
- `_` does not bind: it does not copy, move, or borrow the value. `let _ = make_guard();` therefore drops the temporary at the end of that statement, but `let _ = guard;` on an existing variable drops nothing, and the guard stays alive until its own scope ends. Use `drop(guard)` to release it early, and `let _guard = make_guard();` to keep a new value alive to the end of the scope.

```rust
struct Guard(&'static str);

impl Drop for Guard {
    fn drop(&mut self) {
        println!("drop {}", self.0);
    }
}

fn main() {
    let _first = Guard("first"); // dropped last
    let _second = Guard("second"); // dropped before `_first`
    let _ = Guard("temporary"); // a temporary: dropped right here
    let _ = _second; // a variable: not moved, so nothing is dropped here
    println!("end of main");
}
// Output: drop temporary, end of main, drop second, drop first
```

Lock guards, spans, and timers depend on these rules. The rustc lint `let_underscore_lock` (deny) rejects both `let _ = mutex.lock()` and `let _ = guard;` for the `std` `Mutex` and `RwLock` guards, and the Clippy lint of the same name (correctness, deny) covers `parking_lot`.

Since 1.101 a separate rustc lint, `let_underscore_drop_guard` (deny), rejects `let _ = expr;` and `_ = expr;` for `mem::DropGuard`, not for every custom `Drop` type. Use `let _guard = DropGuard::new(value, cleanup);` for scope-exit cleanup, `drop(guard)` to run it now, or `DropGuard::dismiss(guard)` to recover the value without running it.

## Common Mistakes

- Panicking in `Drop`; a panic while unwinding aborts the process.

## Availability by Version

| Version | Addition |
|---|---|
| 1.85 | Edition 2024 drop-order rules |
| 1.100 | `mem::DropGuard` |
| 1.101 | `let_underscore_drop_guard` (deny) |

Per-release details live in [the versions index](../versions/index.md).

## Practical Boundaries

Resource guards deserve deliberate scopes; fallible cleanup needs an explicit result-returning operation because Drop cannot return an error.
