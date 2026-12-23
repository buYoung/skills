# Kotlin UI DSL

## Kotlin UI DSL v2 — building panels

The recommended UI builder for any new dialog, settings page, or tool window content. It sits on top of Swing but is dramatically more concise.

Kotlin UI DSL v1 (`com.intellij.ui.layout.*`) was removed completely in 2026.3; code that still uses it fails to compile or load there. Follow the [migration to version 2](https://plugins.jetbrains.com/docs/intellij/kotlin-ui-dsl.html#migration-to-version-2).

```kotlin
class MySettingsComponent {
  var userName: String = ""
  var enabled: Boolean = true
  var retries: Int = 3

  val panel: DialogPanel = panel {
    row("User name:") {
      textField()
        .bindText(::userName)
        .columns(COLUMNS_LARGE)
        .validationOnInput { if (it.text.isBlank()) error("Required") else null }
    }
    row {
      checkBox("Enable feature").bindSelected(::enabled)
    }
    group("Advanced") {
      row("Retries:") {
        spinner(0..10).bindIntValue(::retries)
      }
      row {
        label("Token stored in keychain").comment("Click <a>here</a> to update.")
      }
    }
  }
}
```

Expose the result as `DialogPanel`, not `JComponent`: the bound properties above receive the edited values only when `DialogPanel.apply()` runs, and `isModified()` and `reset()` are also called on the panel.

A non-exhaustive list of available cells: `label`, `link`, `text`, `comment`, `textField`, `textArea`, `passwordField`, `expandableTextField`, `intTextField`, `spinner`, `checkBox`, `radioButton`, `comboBox`, `dropDownLink`, `slider`, `cell(component)` (any Swing), `button`, `actionButton`, `actionsButton`, `browserLink`, `icon`, `segmentedButton`, plus the `Panel`-level helpers `row`, `panel`, `group`, `groupRowsRange`, `buttonsGroup`, `collapsibleGroup`, and `separator` (called next to rows, not inside one).

Common idioms:

- `bindText` / `bindSelected` / `bindIntValue` / `bindItem` — bind a component to a property reference, a getter/setter pair, or a `MutableProperty`. The property is written on `DialogPanel.apply()`, not on each edit.
- `validationOnInput { … }` / `validationOnApply { … }` — return `null` for OK, or an `ValidationInfo` for errors.
- `enabledIf(predicate)` / `visibleIf(predicate)` — reactive enable/visible toggles.
- `align(Align.FILL)`, `resizableColumn()` — layout shaping.
- Settings-page convention: bind the components with `bind*` to the persisted settings state, not to local fields as in the example above, and delegate `apply` / `reset` / `isModified` of the surrounding `Configurable` to the `DialogPanel`; see `08_ui_settings_configurable.md`.

For complex layouts, mix DSL with raw Swing via `cell(component).align(...)`.
