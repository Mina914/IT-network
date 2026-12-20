"""The Claude Code skills in .claude/skills load, carry their licence, and keep the
security decisions from .claude/skills/README.md."""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / ".claude" / "skills"

EXPECTED = {
    "design-taste-frontend", "brainstorming", "dispatching-parallel-agents", "executing-plans",
    "finishing-a-development-branch", "receiving-code-review", "requesting-code-review",
    "subagent-driven-development", "systematic-debugging", "test-driven-development",
    "using-git-worktrees", "using-superpowers", "verification-before-completion",
    "writing-plans", "writing-skills", "webapp-testing", "test-master", "hallmark",
    # From Mina914/skills-netmon (fork of anthropics/skills)
    "frontend-design", "internal-comms", "xlsx", "pdf", "docx", "pptx", "skill-creator",
    "mcp-builder",
}

# Skills in Mina914/skills-netmon that are left out on purpose (see .claude/skills/README.md).
LEFT_OUT = {
    "brand-guidelines", "theme-factory", "web-artifacts-builder", "canvas-design",
    "algorithmic-art", "slack-gif-creator", "claude-api", "academy-guide",
    "discernment-nudge", "doc-coauthoring",
}


def frontmatter(path):
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", text, re.S)
    assert m, f"{path} has no frontmatter"
    return m.group(1)


def field(fm, key):
    m = re.search(rf"^{key}:\s*(.*)$", fm, re.M)
    return m.group(1).strip() if m else None


def skill_dirs():
    return sorted(p for p in SKILLS.iterdir() if p.is_dir())


def test_expected_skills_installed():
    assert {p.name for p in skill_dirs()} == EXPECTED


@pytest.mark.parametrize("d", skill_dirs(), ids=lambda p: p.name)
def test_skill_is_valid(d):
    fm = frontmatter(d / "SKILL.md")
    assert field(fm, "name") == d.name
    desc = field(fm, "description")
    assert desc, f"{d.name} has no description"
    assert (d / "LICENSE").exists() or (d / "LICENSE.txt").exists()


def test_data_sending_skill_not_installed():
    assert not (SKILLS / "diagnosing-superpowers").exists()
    for f in (f for d in skill_dirs() for f in d.rglob("*")):
        if f.is_file() and f.suffix in {".md", ".sh", ".js", ".cjs", ".mjs", ".py", ""}:
            text = f.read_text(encoding="utf-8", errors="ignore")
            assert "gh issue create" not in text, f
            assert "superpowers:" not in text, f"plugin prefix left in {f}"


def test_only_known_hook():
    hooked = [d.name for d in skill_dirs() if re.search(r"^hooks:", frontmatter(d / "SKILL.md"), re.M)]
    assert hooked == ["design-taste-frontend"]
    assert ".taste-skill/" in (ROOT / ".gitignore").read_text()


def test_claude_md_names_every_skill():
    text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    for name in EXPECTED:
        assert f"`{name}`" in text, name


def test_netmon_does_not_load_external_assets():
    pattern = re.compile(r"fonts\.googleapis|cdn\.jsdelivr|unpkg\.com|cdnjs\.")
    for f in (ROOT / "netmon").rglob("*"):
        if f.is_file() and f.suffix in {".html", ".css", ".js", ".py"}:
            assert not pattern.search(f.read_text(encoding="utf-8", errors="ignore")), f


def test_webapp_testing_helper_runs():
    script = SKILLS / "webapp-testing" / "scripts" / "with_server.py"
    out = subprocess.run([sys.executable, str(script), "--help"], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and "--server" in out.stdout


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_taste_gate_hook_is_quiet_without_a_build(tmp_path):
    gate = SKILLS / "design-taste-frontend" / "scripts" / "gate.mjs"
    out = subprocess.run(["node", str(gate), "--hook", "claude"], input="{}", cwd=tmp_path,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0
    assert '"decision":"block"' not in out.stdout.replace(" ", "")
    assert not (tmp_path / ".taste-skill").exists() or not (tmp_path / ".taste-skill" / "build.json").exists()


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_taste_start_script_runs_offline():
    start = SKILLS / "design-taste-frontend" / "scripts" / "start.mjs"
    out = subprocess.run(["node", str(start), "--help"], capture_output=True, text=True, timeout=60)
    assert out.returncode in (0, 1, 2) and "start" in (out.stdout + out.stderr)


@pytest.mark.skipif(not shutil.which("bash") or os.name == "nt", reason="needs bash")
def test_superpowers_repo_helper_runs():
    script = SKILLS / "subagent-driven-development" / "scripts" / "sdd-repo"
    out = subprocess.run(["bash", str(script)], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and Path(out.stdout.strip()).resolve() == ROOT


def test_hallmark_cannot_send_data_or_change_settings():
    """Hallmark is vendored without the scripts that call Together AI (imagegen) or
    write hooks into ~/.claude/settings.json (install, install-hook)."""
    scripts = SKILLS / "hallmark" / "scripts"
    for gone in ("imagegen.mjs", "install.mjs", "install-hook.mjs"):
        assert not (scripts / gone).exists(), gone
    for f in scripts.rglob("*.mjs"):
        text = f.read_text(encoding="utf-8", errors="ignore")
        assert "api.together.xyz" not in text, f
        assert "settings.json" not in text, f


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_hallmark_linter_runs_offline_on_netmon():
    lint = SKILLS / "hallmark" / "scripts" / "sloplint.mjs"
    out = subprocess.run(["node", str(lint), str(ROOT / "netmon" / "static" / "ui.css"), "--scope", "app", "--json"],
                         capture_output=True, text=True, timeout=120)
    assert out.stdout.lstrip().startswith("{"), out.stderr


def test_netmon_ui_carries_the_hallmark_stamp():
    first = (ROOT / "netmon" / "static" / "ui.css").read_text(encoding="utf-8").splitlines()[0]
    assert first.startswith("/* Hallmark") and "theme: Console" in first


def test_left_out_skills_not_installed():
    installed = {p.name for p in skill_dirs()}
    assert not installed & LEFT_OUT


NEW_PY_SKILLS = ("xlsx", "pdf", "docx", "pptx", "skill-creator", "mcp-builder")


@pytest.mark.parametrize("name", NEW_PY_SKILLS)
def test_anthropic_skill_scripts_compile(name):
    files = list((SKILLS / name).rglob("*.py"))
    assert files, name
    for f in files:
        compile(f.read_text(encoding="utf-8"), str(f), "exec")


def test_skill_tools_that_reach_out_are_flagged_in_claude_md():
    """skill-creator's eval viewer loads Google Fonts and a SheetJS CDN script, and its
    description optimiser and mcp-builder's evaluation call Claude. CLAUDE.md must
    keep them out of NetMon and off by default."""
    text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert "Limits for the anthropics skills" in text
    for word in ("eval viewer", "improve_description.py", "evaluation.py"):
        assert word in text, word
