# NetMon: notes for Claude Code

NetMon is a self-hosted, read-only SNMP monitor for our Cisco switches (Python, `netmon/`,
tests in `tests/`, run with `python -m pytest -q`). See README.md for features.

## Ground rules (always win over any skill)

- Never touch production switches or servers. NetMon's own code never writes to a device: SNMP and
  anything NetMon does over SSH on its own are read-only. The only exception, asked for by the owner
  (2026-12-29), is the web terminal (`/terminal`): a signed-in admin types commands with their own
  switch account. The only commands NetMon may type there are the fixed ones in `static/portconfig.js`: entering
  a port the person opened, and changing its access VLAN or saving when they press the button (owner, 2026-12-29).
  Never add another, never log a switch password or
  what was typed, never store a password except a sign-in its owner chose to save (`savedlogins.py`, DPAPI), and never open it on a production switch yourself.
- Never read, print, copy or commit credentials (`config.yaml`, `snmp-credentials.dat`,
  `ssh-credentials.dat`, secrets DB, `.env`).
- No data leaves the PC: no new outbound calls, CDNs, web fonts, telemetry or analytics in NetMon.
  The web UI is served locally under a strict CSP; keep every asset local.
- No destructive git or file actions (force push, branch delete, history rewrite, bulk delete)
  without the owner's explicit approval. Merges to `master` need the owner's approval per PR.
- Alarm policy: only core ports, uplinks, switch down and rising CRC/errors raise alarms.
  PC ports connecting or disconnecting never do.

## Skills in `.claude/skills/` and when to use them

Use these automatically; no one needs to ask for them. Sources, versions and the security
review are in `.claude/skills/README.md`.

| Work | Skill |
|---|---|
| Starting any task: check which skill applies | `using-superpowers` |
| New feature or change of behaviour: agree the design first | `brainstorming`, then `writing-plans` |
| Carrying out a written plan | `executing-plans` (or `subagent-driven-development` for big plans) |
| Writing code | `test-driven-development`: failing test first, then the code |
| Test strategy, integration, performance and security tests | `test-master` |
| Checking the web UI in a real browser (Playwright, localhost only) | `webapp-testing` |
| Redesigning or auditing NetMon pages, or any new page or screen | `hallmark` (theme Console; see below) |
| UI/UX look and layout ideas | `design-taste-frontend` (principles only, see below) |
| A bug, failing test or odd poll result | `systematic-debugging`: find the root cause before fixing |
| Before saying anything is done or fixed | `verification-before-completion`: run the tests and show the output |
| Before opening a PR / after review comments | `requesting-code-review`, `receiving-code-review` |
| Finishing a branch | `finishing-a-development-branch` (open a PR; never merge or delete on your own) |
| Independent parallel investigations | `dispatching-parallel-agents` |
| Isolated work area | `using-git-worktrees` |
| Writing or changing a skill | `writing-skills`; `skill-creator` to test a skill with evals |
| Look and feel ideas for a new screen (after `hallmark`, within the Console tokens) | `frontend-design` |
| Outage/incident reports, status updates, notes for the team or management | `internal-comms` |
| Exporting or reading reports as Excel, PDF, Word or PowerPoint | `xlsx`, `pdf`, `docx`, `pptx` |
| Building a read-only MCP server over NetMon data | `mcp-builder` |

### Limits for `design-taste-frontend` in this repo

It is written for marketing websites. In NetMon use its rules on hierarchy, spacing, type,
contrast, equal edges, real data instead of placeholders, and reduced motion. Do not:

- add Google Fonts, CDN scripts, stock photos, WebGL shaders or scroll scenes to NetMon;
- run `scripts/photos.mjs` or `scripts/icons.mjs` with network fetches (they download from
  Wikimedia, Simple Icons and jsDelivr);
- copy its `assets/` into `netmon/`. Copy only small, local CSS ideas and check the CSP.

Its Stop hook runs `scripts/gate.mjs` only while a taste-skill build is active
(`.taste-skill/build.json`); otherwise it exits at once. `.taste-skill/` is git-ignored.

### Limits for `hallmark` in this repo

NetMon was redesigned with Hallmark (theme **Console**: graphite in dark, paper in light). The
stamp at the top of `netmon/static/ui.css` records the decisions; new UI keeps to its tokens.
Amber marks a person (the operator, the primary action, the selection), cool blue marks what a
switch reported (IPs, ports, times, readings in the mono face). Do not:

- add the Google Fonts or Fontshare links from its theme files: fonts are bundled in
  `netmon/static/fonts/` (Host Grotesk, Atkinson Hyperlegible Mono, SIL OFL);
- run `theme.mjs photos --save` (downloads from Wikimedia) or use stand-in photographs;
- look for `imagegen.mjs`, `install.mjs` or `install-hook.mjs`: they were left out on purpose.

Run its linter locally on app screens: `node .claude/skills/hallmark/scripts/sloplint.mjs
netmon/static --scope app` (add `--render --url http://127.0.0.1:8080/<page>` with the demo
running; needs puppeteer-core and Chrome). Its output goes to `.hallmark/`, which is git-ignored.

### Limits for the anthropics skills in this repo

`frontend-design`, `internal-comms`, `xlsx`, `pdf`, `docx`, `pptx`, `skill-creator` and
`mcp-builder` come from Mina914/skills-netmon (a fork of anthropics/skills). Do not:

- let `frontend-design` override the Console theme: Hallmark's tokens, fonts and the amber/blue
  rule above still win, and its advice to take aesthetic risk does not apply to NetMon screens;
- open `skill-creator`'s eval viewer (`eval-viewer/viewer.html`, `generate_review.py`,
  `assets/eval_review.html`, `scripts/generate_report.py`) in a browser: it loads Google Fonts and
  SheetJS from a CDN. Its `improve_description.py` and `run_eval.py` run `claude -p`, and
  `mcp-builder`'s `evaluation.py` calls the Claude API with `ANTHROPIC_API_KEY`: run them only when
  the owner asks, never with NetMon data, switch names, IPs or logs in the prompt;
- add `anthropic`, `mcp`, `openpyxl`, `reportlab`, LibreOffice or other packages to NetMon's
  `requirements.txt` just to use a skill. A NetMon export feature is a normal change (brainstorm,
  plan, tests first) and must stay offline;
- give an MCP server built with `mcp-builder` any write tool, SNMP SET or credential access, or bind
  it to anything but `127.0.0.1`.

## Done means tested

Run `python -m pytest -q` (and the UI check with `webapp-testing` when pages change) and show
the result before calling a task complete.
