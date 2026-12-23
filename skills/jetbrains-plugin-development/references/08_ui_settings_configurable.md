# Configurable Settings Pages

## `Configurable` — Settings page UI

```kotlin
class MySettingsConfigurable : Configurable {
  private val settings get() = MyPluginSettings.getInstance().state
  private var settingsPanel: DialogPanel? = null

  override fun getDisplayName() = "My Plugin"
  override fun createComponent(): JComponent =
    panel {
      row("User name:") {
        textField().bindText({ settings.userId ?: "" }, { settings.userId = it })
      }
      row {
        checkBox("Enable feature").bindSelected({ settings.enabled }, { settings.enabled = it })
      }
    }.also { settingsPanel = it }

  override fun isModified(): Boolean = settingsPanel?.isModified() ?: false
  override fun apply() { settingsPanel?.apply() }
  override fun reset() { settingsPanel?.reset() }
  override fun disposeUIResources() { settingsPanel = null }
}
```

`panel { }` returns a `DialogPanel`. Its `bind*` properties change only when `DialogPanel.apply()`
runs, so delegate all three callbacks to the panel. Comparing or copying the bound properties
instead misses the user's edits, and `reset()` then leaves the components unchanged.
`BoundConfigurable` with `createPanel()` does this delegation for you. `MyPluginSettings` is the
service from `08_ui_settings_persistent_state.md`; `examples/settings_persistence/` has a matching
service, `Configurable`, and descriptor.

```xml
<applicationConfigurable instance="com.example.MySettingsConfigurable"
                         id="com.example.settings"
                         displayName="My Plugin"/>
<!-- or -->
<projectConfigurable    instance="com.example.MyProjectConfigurable"
                        id="com.example.project.settings"
                        displayName="My Plugin"
                        parentId="tools"/>
```

`parentId` nests under an existing settings node (`tools`, `editor`, `language`, `vcs`, …).

`SearchableConfigurable` gives the search bar in the Settings dialog hits in your page.

Implement `Configurable.NoScroll` if your page should not be wrapped in a scroll pane (when
your panel handles its own scrolling).
