# NetMon: notes for Claude Code

NetMon is a self-hosted, read-only SNMP monitor for our Cisco switches (Python, `netmon/`,
tests in `tests/`, run with `python -m pytest -q`). See README.md for features.

## Ground rules (always win over any skill)

- Never touch production switches or servers, and never write to a device. SNMP stays read-only.
- Never read, print, copy or commit credentials (`config.yaml`, `snmp-credentials.dat`, secrets DB, `.env`).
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
| UI/UX look and layout of NetMon pages | `design-taste-frontend` (principles only, see below) |
| A bug, failing test or odd poll result | `systematic-debugging`: find the root cause before fixing |
| Before saying anything is done or fixed | `verification-before-completion`: run the tests and show the output |
| Before opening a PR / after review comments | `requesting-code-review`, `receiving-code-review` |
| Finishing a branch | `finishing-a-development-branch` (open a PR; never merge or delete on your own) |
| Independent parallel investigations | `dispatching-parallel-agents` |
| Isolated work area | `using-git-worktrees` |
| Writing or changing a skill | `writing-skills` |

### Limits for `design-taste-frontend` in this repo

It is written for marketing websites. In NetMon use its rules on hierarchy, spacing, type,
contrast, equal edges, real data instead of placeholders, and reduced motion. Do not:

- add Google Fonts, CDN scripts, stock photos, WebGL shaders or scroll scenes to NetMon;
- run `scripts/photos.mjs` or `scripts/icons.mjs` with network fetches (they download from
  Wikimedia, Simple Icons and jsDelivr);
- copy its `assets/` into `netmon/`. Copy only small, local CSS ideas and check the CSP.

Its Stop hook runs `scripts/gate.mjs` only while a taste-skill build is active
(`.taste-skill/build.json`); otherwise it exits at once. `.taste-skill/` is git-ignored.

## Done means tested

Run `python -m pytest -q` (and the UI check with `webapp-testing` when pages change) and show
the result before calling a task complete.
