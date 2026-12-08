# Claude Code skills for NetMon

Copied (vendored) at a fixed, reviewed commit so they cannot change under us. To update one,
copy the new version in and repeat the security review below. How Claude uses them: `CLAUDE.md`.

## Sources and licences

| Skill folder(s) | Source | Commit | Licence |
|---|---|---|---|
| `design-taste-frontend` | [Leonxlnx/taste-skill](https://github.com/Leonxlnx/taste-skill) `skills/taste-skill` (v2.5.1) | `952435f` | MIT, © 2026 Leonxlnx |
| `brainstorming`, `dispatching-parallel-agents`, `executing-plans`, `finishing-a-development-branch`, `receiving-code-review`, `requesting-code-review`, `subagent-driven-development`, `systematic-debugging`, `test-driven-development`, `using-git-worktrees`, `using-superpowers`, `verification-before-completion`, `writing-plans`, `writing-skills` | [obra/superpowers](https://github.com/obra/superpowers) `skills/` (v7.0.2) | `22f0b46` | MIT, © 2025 Jesse Vincent |
| `webapp-testing` | [anthropics/skills](https://github.com/anthropics/skills/tree/main/skills/webapp-testing) | `6e83444` | Apache 2.0 |
| `hallmark` | [nutlope/hallmark](https://github.com/nutlope/hallmark) `skills/hallmark` (v2.0.0) | `04977e1` | MIT, © 2026 Hallmark contributors |
| `test-master` | [Jeffallan/claude-skills](https://github.com/Jeffallan/claude-skills) `plugin/skills/test-master` | `91a7ed2` | MIT, © 2025 |

Each folder keeps its upstream `LICENSE`.

## Changes from upstream

- superpowers: references like `superpowers:writing-plans` were changed to `writing-plans`,
  because project skills have no plugin prefix.
- superpowers: `diagnosing-superpowers` was **left out** (see below), and the plugin's
  SessionStart hook was not installed. `CLAUDE.md` tells Claude when to use each skill instead.
- hallmark: `scripts/imagegen.mjs` (and its test fixture), `scripts/install.mjs`,
  `scripts/install-hook.mjs` and `agents/openai.yaml` were **left out** (see below). Its reference
  files still mention them; `CLAUDE.md` says they are absent on purpose.
- Nothing else was edited.

## Security review (2026-12-03)

Every file was checked for network calls, process execution, environment and credential
access, file deletion, hooks, and hidden instructions to the model.

| Skill | Finding | Decision |
|---|---|---|
| `diagnosing-superpowers` | Reads Claude session transcripts from disk and can file them as a GitHub issue on obra/superpowers (`gh issue create`). That sends local data outside. | Not installed. |
| `design-taste-frontend` | Has a **Stop hook** that runs `node scripts/gate.mjs --hook claude`. It exits at once unless `.taste-skill/build.json` exists. | Kept; `.taste-skill/` git-ignored. |
| `design-taste-frontend` | `scripts/photos.mjs` and `scripts/icons.mjs` download from Wikimedia Commons, Simple Icons and jsDelivr when run; generated pages link Google Fonts. Only search terms are sent, no local data. | Kept; `CLAUDE.md` forbids these fetches and any CDN/font links in NetMon. |
| `design-taste-frontend` | Checkers start headless Chrome on `127.0.0.1` with a temporary profile and delete only that profile and their own output files. | OK. |
| `design-taste-frontend` | 40 MB, most of it bundled photographs and SVG icons. | Kept so the skill works offline. |
| `brainstorming` | Optional local "visual companion" web server; binds `127.0.0.1` by default with a random access token. | OK. |
| `finishing-a-development-branch`, `using-git-worktrees` | Show `git merge`, `git push`, `git branch -D`, `git worktree remove` as options, and tell the agent to ask first and never `--force`. | OK; `CLAUDE.md` also requires the owner's approval. |
| `subagent-driven-development`, `executing-plans` | Small bash helpers that only run `git` read commands and write notes in a work folder. | OK. |
| `webapp-testing` | `scripts/with_server.py` starts the given local server command, waits for its port, runs the test, then stops it. | OK. |
| `test-master` | Markdown only, no scripts. | OK. |
| `hallmark` (reviewed 2026-12-08) | `scripts/imagegen.mjs` sends image prompts to Together AI (`api.together.xyz`) with `TOGETHER_API_KEY`. | Not installed. |
| `hallmark` | `scripts/install.mjs` copies the skill into `~/.claude`, `~/.codex`, `~/.cursor` and deletes old copies; `scripts/install-hook.mjs` writes a PostToolUse hook into `~/.claude/settings.json` or `.claude/settings.json`. | Not installed; no hook added. |
| `hallmark` | `scripts/theme.mjs photos --save` downloads from `upload.wikimedia.org` (only that host). Theme files link Google Fonts and Fontshare. | Kept; `CLAUDE.md` forbids these fetches and links in NetMon. Fonts are bundled. |
| `hallmark` | `sloplint.mjs`, `sloplint-render.mjs`, `capture.mjs`, `picture.mjs` read the given files, start a local headless Chrome through puppeteer (if installed) on `127.0.0.1` or the given URL, and write screenshots and reports under `.hallmark/`. `refcheck.mjs` deletes only its own temp folders. No network calls of their own. | OK; `.hallmark/` git-ignored. |
| `hallmark` | `scripts/lint-hook.mjs` only reads the edited file and runs the linter; nothing installs it. 6 MB of theme preview pictures. | OK. |
| All | No credential or `~/.ssh`/`~/.aws` access, no obfuscated code, no "hide this from the user" instructions found. | — |

`tests/test_claude_skills.py` checks this setup on every test run.
