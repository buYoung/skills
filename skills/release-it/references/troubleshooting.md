# Troubleshooting

## Common Errors

### "Working dir not clean"

**Error**: `ERROR Working dir must be clean.`

**Cause**: Uncommitted changes exist in the working directory.

**Solutions**:
1. Commit or stash changes before running release-it
2. If the workflow intentionally permits existing changes, define its staging and recovery policy before disabling the check with `--no-git.requireCleanWorkingDir` or `"git": { "requireCleanWorkingDir": false }`. In 21.3.0 this also prevents registration of local exit/SIGINT rollback handlers.

For wrappers, inspect the actual preflight command. release-it's built-in tracked/index check ignores ordinary untracked files; a wrapper's `status --untracked-files=all` can be stricter. Match checks to writers, staging options, and the shared index instead of treating every untracked file as releasable work. See [Git state and recovery](git-integration.md#working-state-and-staging-scope).

---

### "No upstream configured"

**Error**: `ERROR No upstream configured for current branch.`

**Cause**: Current branch has no tracking remote branch.

**Solutions**:
1. Set upstream: `git push -u origin <branch>`
2. Disable the check: `--no-git.requireUpstream`

When disabled, release-it adds `--set-upstream origin <branch>` to the push command automatically.

---

### "Git push would fail"

**Error**: `ERROR Git push would fail.` followed by Git's own message

**Cause**: From 21.3.0, release-it dry-runs the push during initialization when `git.push` is enabled. No version, commit, or tag has been written yet. Git's message identifies the reason:
- The credentials lack push access, or the push URL cannot be reached. When the fetch URL cannot be reached either, the error is `Unable to fetch from <url>`, except in a dry run
- The remote branch has commits that the local branch does not have
- `src refspec ... does not match any`: `git.pushArgs` names a tag that does not exist yet

**Solutions**:
1. Fix the remote access, or in CI grant [push permission](#permission-denied-in-ci)
2. Integrate the remote commits, then release again
3. For a single-tag push, use the pattern refspec in [git-integration.md](git-integration.md#transfer-only-the-selected-tag-through-the-built-in-push)
4. For output-only commands (`--changelog`, `--release-version`, `--dry-run`), add `--no-git.push`

---

### "Tag already exists"

**Error**: `ERROR fatal: tag vX.X.X already exists`

**Causes**:
- Tag was already created (e.g. by a previous failed release attempt)
- Stale local tags not in sync with remote (common in GitLab CI)

**Solutions**:
1. Delete the existing tag: `git tag -d vX.X.X && git push origin :refs/tags/vX.X.X`
2. Fetch and prune tags before release:
   ```json
   {
     "hooks": {
       "before:init": "git fetch --prune --prune-tags origin"
     }
   }
   ```
3. Use `git.tagMatch` or `git.tagExclude` to avoid conflicts

---

### "No commits since latest tag"

**Error**: `ERROR There are no commits since the latest tag.`

**Cause**: `git.requireCommits` is `true` and no new commits exist.

**Solutions**:
1. Make a commit before releasing
2. Disable: `"git": { "requireCommits": false }` (default)
3. Check `git.tagMatch` — might be matching unexpected tags
4. Check `git.commitsPath` — might be scoped to wrong directory

---

### npm Authentication Errors

**Error**: `ENEEDAUTH` or `E403` or `E401`, or `E_STAGE_REQUIRED`

**Causes**:
- Missing, expired, or revoked npm token (classic tokens no longer work; granular write tokens expire after at most 90 days; npm plans to expire bypass-2FA tokens with direct-publishing access on 2027-02-28)
- `.npmrc` not configured, or the token exported under a name the `.npmrc` does not read
- A stage-only token used for a direct `npm publish` (`E_STAGE_REQUIRED`)
- Scoped package not configured for public access

**Solutions**:

1. Check npm auth:
   ```bash
   npm whoami
   ```

2. Set token in `.npmrc`:
   ```text
   //registry.npmjs.org/:_authToken=${NPM_TOKEN}
   ```

3. For scoped packages, add to `package.json`:
   ```json
   {
     "publishConfig": {
       "access": "public"
     }
   }
   ```

4. For CI, ensure the variable named in `.npmrc` is set. `actions/setup-node` with `registry-url` reads `NODE_AUTH_TOKEN`, not `NPM_TOKEN`. For `E_STAGE_REQUIRED`, set `npm.stage: true`, or publish directly through trusted publishing or a token that still allows it. See [npm-publishing.md](npm-publishing.md#cicd-environments)

5. If registry doesn't support `npm ping`/`npm whoami` (e.g. Nexus):
   ```json
   {
     "npm": {
       "skipChecks": true
     }
   }
   ```

---

### GitHub Token Issues

**Error**: `ERROR Could not authenticate with GitHub.` or `RequestError [HttpError]: Bad credentials`

**Causes**:
- `GITHUB_TOKEN` not set
- Token expired or revoked
- Insufficient permissions

**Solutions**:

1. Verify token:
   ```bash
   echo $GITHUB_TOKEN
   ```

2. Create a new token with `repo` scope:
   - Personal access token (classic): needs `repo` scope
   - Fine-grained token: needs `Contents: Read and write` permission

3. Use a different env var name:
   ```json
   {
     "github": {
       "tokenRef": "GH_RELEASE_TOKEN"
     }
   }
   ```

4. Skip checks (use web mode instead):
   ```json
   {
     "github": {
       "web": true
     }
   }
   ```

---

### Empty Changelog

**Cause**: The changelog command produces no output.

**Possible reasons**:
- No commits between tags
- Wrong tag matching pattern
- Using conventional-changelog plugin but commits don't follow convention

**Solutions**:

1. Check what the changelog command produces:
   ```bash
   release-it --changelog --no-git.push
   ```

2. Verify tag matching:
   ```bash
   git tag --list
   git log --oneline $(git describe --tags --abbrev=0)...HEAD
   ```

3. If using `@release-it/conventional-changelog`, ensure commits follow the `type(scope): message` format

---

### "Required branch" Failure

**Error**: `ERROR Must be on branch "main", got "develop".`

**Solutions**:
1. Switch to the required branch
2. Update config to allow current branch:
   ```json
   {
     "git": {
       "requireBranch": ["main", "develop", "release/*"]
     }
   }
   ```
3. Disable: `"git": { "requireBranch": false }`

---

### CI-Specific Issues

#### No interactive prompts in the default command

For `pnpm release`, inspect the entry script in [interactive-workflow.md](interactive-workflow.md). Check both TTYs first, reject CLI arguments, and pass `ci: false`, `only-version: false`, `release-version: false`, and `changelog: false` as API overrides. Recommended increments and inherited version flags must not replace the Inquirer version selection. Do not solve missing interactive prompts with `--ci`, `--only-version`, pipes, or automatic answers.

#### Intentional CI automation

For an explicitly separate non-interactive workflow, release-it auto-detects CI. If it is not detected, use `--ci` explicitly:

```bash
npx release-it --ci
```

#### Git user not configured

```bash
git config user.name "${GITHUB_ACTOR}"
git config user.email "${GITHUB_ACTOR}@users.noreply.github.com"
```

#### Shallow clone (missing history)

Use `fetch-depth: 0` in GitHub Actions:

```yaml
- uses: actions/checkout@v7
  with:
    fetch-depth: 0
```

Without this, changelog generation and tag-based version detection may fail.

#### Permission denied in CI

Ensure the CI has push access:
- SSH: add deploy key with write access
- HTTPS: use token with repo permissions in the remote URL
- GitHub Actions `GITHUB_TOKEN`: grant `permissions: contents: write` to the job

---

### npm version Failure

**Error**: `npm ERR! Version not changed`

**Cause**: New version equals current version.

**Solutions**:
1. Set `npm.allowSameVersion: true`
2. Or use `npm.versionArgs: ["--allow-same-version"]`

---

### Registry 403/404

**Cause**: Package doesn't exist on registry yet, or auth issue.

**Solutions**:
1. For first publish: `npm publish` manually once, or use `npm.skipChecks: true`
2. For scoped packages: ensure `publishConfig.access: "public"`
3. For private registries: ensure `.npmrc` has the correct auth token

---

## Interactive Stop Problems

- **Single-project first question is not version:** remove the unconditional app picker or start confirmation; structure detection is read-only and does not ask a runtime question.
- **Wrong app/version/changelog:** change cwd before config loading; inspect the selected app manifest, version guard, tag prefix/match, and both changelog history scopes.
- **Declining commit still tags/pushes:** a false stock prompt result skips only the task. Throw the adapter's stop exception before calling the callback.
- **Cancellation destroys the local commit/tag:** inspect release-it's exit rollback handlers. The example prechecks repository-wide tracked/index state and disables those local handlers.
- **Version changes remain after No/Ctrl+C:** bump and staging precede the commit question. Check the selected recovery policy; the example deliberately preserves state. A restoration policy needs the original baseline, known outputs, and completed-action checks, not only HEAD.
- **Cancellation/error is printed twice:** 21.3.0 logs an API error before rethrowing it. Suppress only the wrapper's repeat of that error; keep diagnostics for preflight and recovery.
- **Missing tag prints a Git fatal message:** explicitly capture stderr in synchronous diagnostic commands and distinguish a missing ref from a failed lookup.
- **Enter proceeds through push:** the command uses `default: true` for all Git confirmations. `(Y/n)` accepts Enter; type `n` to decline or Ctrl+C to cancel. This is expected behavior.
- **Push runs without its question:** remove direct push hooks from the default path, keep `git.push: true`, and inject the Inquirer adapter through the second API argument.
- **Prompt interface changed:** inspect the installed version's `register`/`show` calls and run the PTY evaluation before claiming compatibility with a new version.

After a stop, inspect the index/worktree, version file, HEAD, and exact local tag. A failed push can trigger release-it's own remote tag cleanup and leave remote state uncertain; report that uncertainty. See [interactive-workflow.md](interactive-workflow.md).

## Debugging

### Verbose mode

```bash
release-it -V     # Shows hook output
release-it -VV    # Shows internal commands too
```

### Debug mode

Full debug output from all plugins:

```bash
NODE_DEBUG=release-it:* release-it
```

Namespace-specific debug:

```bash
NODE_DEBUG=release-it:git release-it     # Git plugin only
NODE_DEBUG=release-it:npm release-it     # npm plugin only
```

### Dry run for diagnosis

```bash
release-it --dry-run
```

Shows all commands that would execute. Read-only commands (`$`) still run, write commands (`!`) are skipped. From 21.3.0 this includes a `git push --dry-run` against the remote; add `--no-git.push` when push access is unavailable. Useful to verify:
- What version would be bumped to
- What changelog would be generated
- What git commands would run
- Whether npm publish would execute

### Check configuration

Verify what release-it sees as its final merged config:

```bash
release-it --release-version --no-git.push    # Confirm version detection works
release-it --changelog --no-git.push          # Confirm changelog generation works
```
