# CLI and Workflow

## Default Project Command

When generating the interactive service-app command, use `pnpm release` with [interactive-workflow.md](interactive-workflow.md): version first for a single project; one service app then version for a monorepo; then commit, tag, and push confirmations interleaved with their release-it actions. All questions use Inquirer. The entry command accepts no arguments and requires TTY input/output before release work.

The CLI below supports CI, publishing, pre-release, and diagnostic workflows. Preserve it when it is the requested or existing entry point; a config repair does not require a wrapper. `--ci` and `--only-version` bypass required confirmations; an explicit CLI increment or a recommendation can skip version selection in the stock flow. A false stock confirmation can skip only one step rather than stopping the whole release.

## Basic Usage

```bash
release-it [increment] [options]
```

## CLI Flags

| Flag | Alias | Description |
|------|-------|-------------|
| `--config <file>` | `-c` | Configuration file path. Use `--config false` to skip config file |
| `--dry-run` | `-d` | Simulate without executing write operations |
| `--help` | `-h` | Print help text |
| `--increment <type>` | `-i` | Version increment type (see below) |
| `--version` | `-v` | Print release-it version |
| `--verbose` | `-V` | Log hook output. Use `-VV` for internal command output too |
| `--ci` | | Non-interactive CI mode (auto-detected in CI environments) |
| `--only-version` | | Prompt only for version, automate the rest |
| `--release-version` | | Print version to be released, then exit |
| `--changelog` | | Print changelog, then exit |
| `--preRelease[=id]` | | Create pre-release with optional identifier |
| `--preReleaseId=id` | | Pre-release identifier (alpha, beta, rc, etc.) |
| `--preReleaseBase=n` | | Start pre-release counter at `n` (default: 0) |
| `--snapshot=id` | | Create snapshot release |

### Nested config overrides

```bash
release-it minor \
  --git.requireBranch=main \
  --github.release \
  --npm.tag=beta \
  --no-git.push \
  --no-npm.publish
```

Boolean flags negate with `--no-` prefix.

## Increment Types

Listed in the order the interactive prompt should surface them — most-used choices first (patch, minor), then the pre-release ladder (alpha → beta → rc), then the rarer high-impact bumps. This order matches how teams typically reach for a release: small fix → feature → internal preview → wider testing → release candidate → breaking change.

| Type | Example (from 1.2.3) | Description |
|------|----------------------|-------------|
| `patch` | `1.2.4` | Bug fixes |
| `minor` | `1.3.0` | New features |
| `prepatch` (alpha) | `1.2.4-alpha.0` | Pre-release of next patch — use for early/internal alpha previews. Run with `--preRelease=alpha` to lock the identifier |
| `preminor` (beta) | `1.3.0-beta.0` | Pre-release of next minor — use for broader beta testing. Run with `--preRelease=beta` |
| `prerelease` / `pre` (rc counter) | `1.3.0-rc.0` → `1.3.0-rc.1` | Increment the pre-release counter. Switch to the rc track with `--preRelease=rc` (typically after beta has stabilized) |
| `major` | `2.0.0` | Breaking changes |
| `premajor` | `2.0.0-alpha.0` | Pre-release of next major (less common; used when the next major needs its own alpha/beta/rc cycle) |
| Explicit version | `3.0.0` | Stock 21.3.0 version resolution accepts valid semver >= current; the packaged interactive menu requires > current |

```bash
release-it minor              # Interactive with minor bump
release-it 2.0.0              # Explicit version
release-it                    # Prompt for increment type
```

Version resolution accepting an equal version does not make a repeated release idempotent. For example, npm's bump may require `npm.allowSameVersion`, and existing tags or hosted releases have their own behavior. Define repeat/update semantics for the applying workflow instead of applying the interactive menu's strict-increase rule to every CLI/API call. Source: [21.3.0 Version plugin](https://github.com/release-it/release-it/blob/21.3.0/lib/plugin/version/Version.js).

> **About the (alpha)/(beta)/(rc) labels.** In semver, the increment **type** (`prepatch`/`preminor`/`premajor`) and the pre-release **identifier** (`alpha`/`beta`/`rc`) are independent axes — `prepatch` could be tagged `-alpha.0`, `-beta.0`, or just `-0` depending on `preReleaseId`. The labels above encode a recommended team convention so the prompt reads naturally for users who aren't semver experts:
>
> - `prepatch` → alpha (first internal preview of the next patch)
> - `preminor` → beta (wider testing of the next minor)
> - `prerelease` with `--preRelease=rc` → rc (release candidate)
>
> Lock the convention in by always passing the matching `--preRelease=<id>` flag, or set it once in config (e.g. `"preRelease": "beta"`) when one channel dominates. If your team needs a different mapping (e.g. `prepatch` mapped to beta for hotfix testing), keep the increment types but rename the labels to match — the convention is yours, not release-it's.

## Pre-release Workflow

Pre-releases follow a sequence: alpha → beta → rc → stable. Mapped to the increment-type convention (see Increment Types above):

```bash
# alpha: first internal preview of the next minor (1.2.3 → 1.3.0-alpha.0)
release-it preminor --preRelease=alpha

# Increment within the alpha track (1.3.0-alpha.0 → 1.3.0-alpha.1)
release-it --preRelease

# beta: open it up for wider testing (1.3.0-alpha.1 → 1.3.0-beta.0)
release-it --preRelease=beta

# rc: release candidate (1.3.0-beta.N → 1.3.0-rc.0)
release-it --preRelease=rc

# Final stable release (1.3.0-rc.0 → 1.3.0)
release-it minor
```

For a patch-line pre-release (hotfix preview), swap `preminor` for `prepatch`. For a major-line pre-release, use `premajor`.

The `--preRelease=id` shorthand automatically sets:
- Increment to `pre[major|minor|patch]` (when combined with one of those increment types) or just bumps the pre-release counter
- `npm.tag` to the pre-release id (e.g. `beta`) — so `npm install pkg@beta` resolves to it
- `github.preRelease` to `true` — marks the GitHub release as pre-release

Use `--preReleaseBase=1` to start at `-beta.1` instead of `-beta.0`.

### Changelog for final release after pre-releases

To include all commits since the last stable tag (excluding pre-release tags):

```bash
release-it major --git.tagExclude='*[-]*'
```

## Snapshot Releases

Development snapshots between releases:

```bash
release-it --snapshot=canary
```

Auto-sets: `tagMatch`, `getLatestTagFromAllRefs`, `requireBranch: false`, `requireUpstream: false`, `npm.ignoreVersion: true`.

## Dry Run

Shows commands while skipping writes routed through release-it's shell layer:

```bash
release-it --dry-run
```

Output conventions:
- `$ git log ...` — Read-only command (actually executes)
- `! git commit ...` — Write command (skipped)

From 21.3.0, a dry run with `git.push` enabled also contacts the remote: the Git plugin runs `git push --dry-run` as a [prerequisite check](git-integration.md#push) and stops with `Git push would fail.` if the remote cannot be reached or would refuse the push. To preview without push access, use `release-it --dry-run --no-git.push`; the output then omits the push step.

Lifecycle methods still execute. A custom plugin's direct filesystem calls, child processes, or network requests are not automatically intercepted. Guard those effects using `this.config.isDryRun`, or route suitable commands through `this.exec()` with correct write metadata. A dry run alone does not establish cancellation, recovery, or remote behavior.

### Print-only modes

```bash
release-it --release-version --no-git.push   # Print next version, exit
release-it --changelog --no-git.push         # Print changelog, exit
```

Both modes initialize the plugins before printing, so from 21.3.0 they run the same push check. `--no-git.push` skips it; without that flag they need a remote that accepts the push. Both modes also run `git fetch`, so the remote must be reachable even with the flag.

## Interactive vs CI Mode

| Aspect | Interactive (default) | CI (`--ci`) |
|--------|-----------------------|-------------|
| Version selection | May prompt; supplied/recommended increments can skip it | Uses provided/recommended increment |
| Step confirmation | Asks before each step | Executes automatically |
| Progress | Prompts with details | Spinners |
| Detection | Local terminal | Auto-detected via `ci-info` |

CI environments auto-detected: GitHub Actions, GitLab CI, Jenkins, Travis, CircleCI, etc.

### Only-version mode (explicit alternative; excluded from the default flow)

```bash
release-it --only-version    # Prompt for version only, automate the rest
```

## Skip Entire Sections

```bash
release-it --no-git           # Skip all git steps
release-it --no-npm           # Skip all npm steps
release-it --no-github        # Skip GitHub release
release-it --no-gitlab        # Skip GitLab release
```

## Update Existing Release

Re-run release-it to update an existing release (e.g. add assets, toggle draft):

```bash
release-it \
  --no-increment \
  --no-git \
  --no-npm \
  --github.release \
  --github.update \
  --github.assets=dist/*.zip \
  --no-github.draft
```

## GitHub Actions Example

```yaml
jobs:
  release:
    runs-on: ubuntu-latest
    permissions:
      contents: write
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0
      - uses: actions/setup-node@v7
        with:
          node-version: 'lts/*'
          registry-url: 'https://registry.npmjs.org'
          package-manager-cache: false
      - name: git config
        run: |
          git config user.name "${GITHUB_ACTOR}"
          git config user.email "${GITHUB_ACTOR}@users.noreply.github.com"
      - run: npm ci
      - run: npx release-it --ci
        env:
          NODE_AUTH_TOKEN: ${{ secrets.NPM_TOKEN }}
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
```

`fetch-depth: 0` is needed if using conventional-changelog or any plugin that reads git history. `package-manager-cache: false` turns off setup-node's automatic dependency cache, which the [setup-node README](https://github.com/actions/setup-node#breaking-changes-in-v5) recommends for workflows with elevated privileges such as a release job. `contents: write` lets `GITHUB_TOKEN` push the release commit and tag and create the GitHub Release. With `registry-url`, `setup-node` writes an `.npmrc` containing `_authToken=${NODE_AUTH_TOKEN}`, so the npm token must reach release-it under that name; an environment variable named only `NPM_TOKEN` is not read by that file. Drop `NODE_AUTH_TOKEN` when npm publishing is disabled or uses trusted publishing. npm plans to end direct publishing with bypass-2FA tokens on 2027-02-28, so prefer trusted publishing for a new workflow. For token limits and the OIDC workflow, see [npm-publishing.md](npm-publishing.md#cicd-environments).

## Programmatic API

For the interactive service-app command, use `release(options, { prompt })` with the source-checked `register`/`show` adapter in [interactive-workflow.md](interactive-workflow.md). The minimal API sample below does not implement that contract or force a version question.

```js
import release from 'release-it';

const output = await release({
  git: { requireBranch: 'main' },
  github: { release: true }
});

console.log(output);
// { version, latestVersion, name, changelog }
```

### Errors and Diagnostic Commands

In **21.3.0**, the API's catch logs `err.message || err`, then rethrows the same error. It uses `info` for `err.cause === 'INFO'`, otherwise `error`. This is release-it's internal convention, not a general JavaScript error classification. A wrapper using the default logger should not print the same API error again. Limit suppression to that call's rejection: preflight, post-release reporting, and recovery failures still need their own diagnostics. If a custom logger is injected, establish which layer actually presents the error.

For synchronous read-only Git probes, `execFileSync` writes child stderr to the parent's stderr unless `stdio` is explicitly supplied. Capture it for expected unsuccessful lookups:

```js
execFileSync('git', args, {
  cwd,
  encoding: 'utf8',
  stdio: ['ignore', 'pipe', 'pipe']
});
```

Interpret the command's exit status: `git show-ref --verify --quiet -- <ref>` returning 1 means no matching ref; a spawn failure or a different failure must not be reported as an absent tag. Capture diagnostics rather than discarding them. Commands requiring interactive authentication or hooks may need different stdio; do not apply a probe helper to every task.

Sources: [21.3.0 API](https://github.com/release-it/release-it/blob/21.3.0/lib/index.js), [Node execFileSync](https://nodejs.org/api/child_process.html#child_processexecfilesyncfile-args-options), [Git show-ref](https://git-scm.com/docs/git-show-ref).

## Debug Mode

```bash
NODE_DEBUG=release-it:* release-it
```

Outputs detailed debug logs namespaced by plugin (e.g. `release-it:git`, `release-it:npm`).
