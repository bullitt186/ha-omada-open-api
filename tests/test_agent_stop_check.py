"""The stop hook of coding agents: what AGENT_STOP_FAST_CHECK=off leaves out."""

import os
from pathlib import Path
import shutil
import subprocess

import pytest

HOOK = Path(__file__).parent.parent / "scripts" / "agent-stop-check.sh"


@pytest.mark.parametrize(("setting", "code"), [(None, 2), ("on", 2), ("off", 0)])
def test_the_fast_check_is_left_out_only_when_told_to(
    tmp_path: Path, setting: str | None, code: int
) -> None:
    """A failing tool blocks the agent, unless its starter runs the checks itself."""
    git, bash = shutil.which("git"), shutil.which("bash")
    assert git
    assert bash
    # Fixed programs and arguments of this test, nothing from outside.
    subprocess.run([git, "init", "-q", str(tmp_path)], check=True)  # noqa: S603
    tools = tmp_path / ".venv" / "bin"
    tools.mkdir(parents=True)
    for name, status in (("python", 0), ("ruff", 1), ("mypy", 0), ("pytest", 0)):
        (tools / name).write_text(f"#!/bin/sh\nexit {status}\n", encoding="utf-8")
        (tools / name).chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "AGENT_STOP_FAST_CHECK"}
    # The secret scan is not the subject here, and gitleaks may be missing or old.
    scan = tmp_path / "scan" / "gitleaks"
    scan.parent.mkdir()
    scan.write_text("#!/bin/sh\ncat >/dev/null\n", encoding="utf-8")
    scan.chmod(0o755)
    env["PATH"] = f"{scan.parent}{os.pathsep}{env['PATH']}"
    env["CLAUDE_PROJECT_DIR"] = str(tmp_path)
    if setting:
        env["AGENT_STOP_FAST_CHECK"] = setting

    done = subprocess.run(  # noqa: S603
        [bash, str(HOOK)],
        input="{}",
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == code, done.stderr
    assert ("ruff check failed" in done.stderr) == (code == 2)
