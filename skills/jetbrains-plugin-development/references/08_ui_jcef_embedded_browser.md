# Embedded Browser with JCEF

Read this when a plugin embeds Chromium-based HTML rendering in Swing UI, such as Markdown
preview, generated HTML preview, diagrams, or web-based custom components.

## When to use

Use standard IntelliJ Platform Swing UI first. Choose JCEF only when the feature genuinely
needs HTML/browser rendering or a web component that Swing cannot reasonably provide.

`JBCefApp` manages JCEF initialization. Check `JBCefApp.isSupported()` before using JCEF and
provide a fallback when unsupported. JCEF can be missing when the IDE runs on a JDK without a
compatible JCEF build.

## Plugin dependency (2026.2+)

Since 2026.2, JCEF comes from the bundled Web Browser (JCEF) plugin, and every plugin that uses
the JCEF API must declare it in `plugin.xml`:

```xml
<depends>com.intellij.modules.jcef</depends>
```

A modular plugin declares `<dependencies><module name="intellij.platform.ui.jcef"/></dependencies>` instead.
Add the matching build dependency in `build.gradle.kts`:

```kotlin
dependencies {
  intellijPlatform {
    bundledPlugin("com.intellij.modules.jcef")
  }
}
```

The `com.intellij.modules.jcef` alias is available since 2025.3.1, so one build that declares this
`<depends>` can support 2025.3.1 and later. Set its `sinceBuild` to the 2025.3.1 build (`253.29346.138` for IntelliJ IDEA), not to `253`,
which also admits 2025.3. Earlier versions do not have the alias, and an unresolved required dependency
keeps the whole plugin from loading. To support them, publish a separate plugin version without the
dependency for those builds.

## Browser and client lifecycle

Use `JBCefBrowser` or `JBCefBrowserBuilder` for browser instances. The default implicit
client is disposed with the browser. A custom `JBCefClient` must be disposed explicitly by
plugin code.

Register handlers through the supported JCEF APIs and dispose them with the browser or
client. Treat browser handlers as lifecycle-sensitive resources, especially in tool windows
and custom file editors.

## JavaScript bridge

Use `JBCefJSQuery` for JavaScript-to-plugin callbacks when the page needs to invoke plugin
logic. Validate inputs, handle failure responses, and avoid exposing broad project actions
to arbitrary page content. Local file links and external links should be routed deliberately.

## Diagnostics checklist

1. Confirm JCEF is necessary and supported in the running IDE.
2. On 2026.2+, confirm that the JCEF dependency is declared in both `plugin.xml` and Gradle. With only the Gradle dependency, compilation and `verifyPlugin` pass, but the plugin fails at runtime with `NoClassDefFoundError`.
3. Provide a non-JCEF fallback or user-facing disabled state.
4. Dispose custom clients, handlers, and browser resources.
5. Avoid loading untrusted HTML with privileged callbacks.
6. Test dynamic plugin unload and tool-window/editor close paths for leaks.

## Official docs

- https://plugins.jetbrains.com/docs/intellij/embedded-browser-jcef.html
