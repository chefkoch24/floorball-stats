"""Offline handling of scripts/czech_refresh_job.sh (the macOS launchd job).

The network check is pointed at a local file: it exists while "online" and is
removed to simulate a lost connection. The sync itself is a fake command.
"""

import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "czech_refresh_job.sh"

pytestmark = pytest.mark.skipif(shutil.which("zsh") is None, reason="the job runs under zsh (macOS)")


def _fake_sync(tmp_path: Path, body: str) -> Path:
    cmd = tmp_path / "fake_sync.sh"
    cmd.write_text("#!/bin/bash\n" + textwrap.dedent(body))
    cmd.chmod(0o755)
    return cmd


def _run(tmp_path: Path, cmd: Path, *, online: bool = True, net_wait: int = 3) -> subprocess.CompletedProcess:
    marker = tmp_path / "online"
    if online:
        marker.touch()
    env = {
        **os.environ,
        "CZECH_JOB_CHECK_URL": marker.as_uri(),
        "CZECH_JOB_NET_WAIT_SECONDS": str(net_wait),
        "CZECH_JOB_NET_POLL_SECONDS": "1",
        "CZECH_JOB_REFRESH_CMD": str(cmd),
        "FAKE_DIR": str(tmp_path),
    }
    return subprocess.run(["zsh", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)


def _calls(tmp_path: Path) -> int:
    counter = tmp_path / "calls"
    return len(counter.read_text().splitlines()) if counter.exists() else 0


def test_online_runs_the_sync_once(tmp_path):
    cmd = _fake_sync(tmp_path, 'echo x >> "$FAKE_DIR/calls"; echo "Czech synced"\n')
    result = _run(tmp_path, cmd)
    assert result.returncode == 0, result.stdout
    assert _calls(tmp_path) == 1
    assert "done (exit 0)" in result.stdout


def test_offline_gives_up_without_running_the_sync(tmp_path):
    cmd = _fake_sync(tmp_path, 'echo x >> "$FAKE_DIR/calls"\n')
    result = _run(tmp_path, cmd, online=False, net_wait=2)
    assert result.returncode == 75
    assert _calls(tmp_path) == 0
    assert "not reachable after" in result.stdout


def test_waits_until_the_network_is_back(tmp_path):
    cmd = _fake_sync(tmp_path, 'echo x >> "$FAKE_DIR/calls"\n')
    (tmp_path / "online").unlink(missing_ok=True)
    subprocess.Popen(["bash", "-c", f"sleep 2; touch '{tmp_path / 'online'}'"])
    result = _run(tmp_path, cmd, online=False, net_wait=20)
    assert result.returncode == 0, result.stdout
    assert _calls(tmp_path) == 1
    assert "network back after" in result.stdout


def test_retries_when_the_connection_drops_during_the_sync(tmp_path):
    # First call: the network goes away and the men's league fails; it comes back 2 s later.
    cmd = _fake_sync(
        tmp_path,
        """
        echo x >> "$FAKE_DIR/calls"
        if [ "$(wc -l < "$FAKE_DIR/calls")" -eq 1 ]; then
          rm -f "$FAKE_DIR/online"
          (sleep 2; touch "$FAKE_DIR/online") >/dev/null 2>&1 &
          exit 2
        fi
        """,
    )
    result = _run(tmp_path, cmd, net_wait=20)
    assert result.returncode == 0, result.stdout
    assert _calls(tmp_path) == 2
    assert "connection lost during the sync" in result.stdout


def test_retries_when_only_a_warning_shows_the_lost_connection(tmp_path):
    # The women's league and cups print a warning and keep the exit code at 0.
    cmd = _fake_sync(
        tmp_path,
        """
        echo x >> "$FAKE_DIR/calls"
        if [ "$(wc -l < "$FAKE_DIR/calls")" -eq 1 ]; then
          rm -f "$FAKE_DIR/online"
          (sleep 2; touch "$FAKE_DIR/online") >/dev/null 2>&1 &
          echo "[WARN] Czech women's league sync failed."
        fi
        exit 0
        """,
    )
    result = _run(tmp_path, cmd, net_wait=20)
    assert result.returncode == 0, result.stdout
    assert _calls(tmp_path) == 2


def test_does_not_retry_a_failure_while_online(tmp_path):
    cmd = _fake_sync(tmp_path, 'echo x >> "$FAKE_DIR/calls"; exit 2\n')
    result = _run(tmp_path, cmd)
    assert result.returncode == 2
    assert _calls(tmp_path) == 1
    assert "not retrying" in result.stdout
