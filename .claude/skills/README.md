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
| `frontend-design`, `internal-comms`, `xlsx`, `pdf`, `docx`, `pptx`, `skill-creator`, `mcp-builder` | [Mina914/skills-netmon](https://github.com/Mina914/skills-netmon) `skills/`, an unchanged fork of [anthropics/skills](https://github.com/anthropics/skills) (same `main` commit) | `c82f95b` | Apache 2.0 |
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
- anthropics skills (from Mina914/skills-netmon): copied unchanged. `webapp-testing` was already
  vendored and is byte-identical to the fork's copy. Ten skills of the fork were **left out**
  (see below).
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

### Mina914/skills-netmon (reviewed 2026-12-20)

| Skill | Finding | Decision |
|---|---|---|
| `frontend-design`, `internal-comms` | Markdown only. `frontend-design` pushes a distinct, risky look. | Kept; `CLAUDE.md` keeps the Console theme first. |
| `xlsx`, `pdf`, `docx`, `pptx` | Local Python helpers (openpyxl, pypdf, python-docx and similar if installed). `office/soffice.py` runs LibreOffice and may compile a small local socket shim with `gcc` in the temp folder; `recalc.py` and `thumbnail.py` run LibreOffice. No network calls. Bundled Office XML schemas (`http://schemas…` are namespace names, not fetches). | OK. |
| `skill-creator` | `eval-viewer/viewer.html`, `assets/eval_review.html` and `scripts/generate_report.py` link Google Fonts and `cdn.sheetjs.com`; `generate_review.py` serves the viewer on localhost. `run_eval.py` and `improve_description.py` run `claude -p` (sends the prompt to Anthropic through Claude Code). | Kept; `CLAUDE.md` forbids opening the viewer and limits the `claude -p` scripts. |
| `mcp-builder` | Reference docs plus `scripts/evaluation.py`, which calls the Claude API (`ANTHROPIC_API_KEY`) and connects to the MCP server under test. | Kept; `CLAUDE.md` limits it and requires any server to be read-only on `127.0.0.1`. |
| `brand-guidelines`, `theme-factory` | Apply Anthropic's brand or other themes; would fight the Console theme. | Not installed. |
| `web-artifacts-builder` | React/Tailwind/shadcn bundles for claude.ai artifacts; NetMon is vanilla JS under a strict CSP. | Not installed. |
| `canvas-design`, `algorithmic-art`, `slack-gif-creator` | Art, posters and Slack GIFs; nothing NetMon needs (canvas-design is 5.6 MB of fonts). | Not installed. |
| `claude-api` | NetMon has no LLM features and must not call out. | Not installed. |
| `academy-guide`, `discernment-nudge` | General chat behaviour (Claude Academy links, follow-up questions), not repo work. | Not installed. |
| `doc-coauthoring` | Has no licence file upstream. | Not installed. |

`tests/test_claude_skills.py` checks this setup on every test run.
