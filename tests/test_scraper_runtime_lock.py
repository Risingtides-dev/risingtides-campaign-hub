"""Synthetic lock regressions; these never provision or launch a scrape."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import time
import hashlib
from pathlib import Path

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or shutil.which("zsh") is None,
    reason="local scraper runner tests require macOS zsh and stat",
)


@pytest.mark.parametrize("script", ["pi_scrape_hourly.sh", "provision_scraper_runtime.sh"])
def test_stale_runner_lock_is_preserved_under_concurrent_attempts(tmp_path: Path, script: str):
    runtime = tmp_path / "output" / "local-scraper"
    lock = runtime / "runner.lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text("99999999\n", encoding="utf-8")
    env = os.environ | {
        "SCRAPER_MAIN": str(tmp_path),
        "SCRAPER_WORKTREE": str(tmp_path),
    }
    processes = [
        subprocess.Popen(
            ["zsh", str(SCRIPTS / script)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    results = [process.communicate(timeout=10) for process in processes]
    assert [process.returncode for process in processes] == [75, 75], results
    assert (lock / "pid").read_text(encoding="utf-8") == "99999999\n"


def test_held_lock_mode_refuses_unrelated_caller(tmp_path: Path):
    runtime = tmp_path / "output" / "local-scraper"
    lock = runtime / "runner.lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
    env = os.environ | {
        "SCRAPER_MAIN": str(tmp_path),
        "SCRAPER_WORKTREE": str(tmp_path),
        "SCRAPER_RUNNER_LOCK_OWNER_PID": str(os.getpid()),
        "SCRAPER_EXPECTED_SOURCE_SHA": "a" * 40,
    }
    result = subprocess.run(
        ["zsh", str(SCRIPTS / "provision_scraper_runtime.sh"), "--held-lock"],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 75
    assert "held scraper lock proof missing" in result.stderr
    assert (lock / "pid").read_text(encoding="utf-8") == f"{os.getpid()}\n"


def test_held_lock_reuses_complete_runtime_at_exact_source(tmp_path: Path):
    candidates = [os.environ.get("SCRAPER_TEST_PYTHON"), sys.executable, shutil.which("python3")]
    python = next(
        (
            candidate
            for candidate in candidates
            if candidate
            and subprocess.run(
                [candidate, "-m", "pip", "--version"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            ).returncode == 0
            and subprocess.run(
                [candidate, "-m", "pip", "check"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            ).returncode == 0
        ),
        None,
    )
    if python is None:
        pytest.skip("synthetic held-lock runtime requires a healthy Python with pip")
    worktree = tmp_path / "source"
    (worktree / "scripts").mkdir(parents=True)
    (worktree / "requirements.txt").write_text("", encoding="utf-8")
    (worktree / "scripts" / "check_scraper_runtime.py").write_text(
        "import os, pathlib, sys\n"
        "if os.environ.get('SCRAPER_TEST_MUTATE_REQUIREMENTS') == '1':\n"
        "    (pathlib.Path(__file__).parents[1]/'requirements.txt').write_text('changed\\n')\n"
        "print('synthetic' if '--fingerprint' in sys.argv else '{}')\n",
        encoding="utf-8",
    )
    for args in (
        ["init", "-q"],
        ["add", "."],
        ["-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "fixture"],
    ):
        subprocess.run(["git", *args], cwd=worktree, check=True, capture_output=True)
    source_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=worktree, text=True).strip()

    runtime = tmp_path / "output" / "local-scraper"
    lock = runtime / "runner.lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
    venv = runtime / "prod-venvs" / "synthetic"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python").write_text(
        f"#!/bin/sh\nexec {shlex.quote(python)} \"$@\"\n", encoding="utf-8"
    )
    (venv / "bin" / "python").chmod(0o755)
    (venv / ".complete").touch()
    (venv / ".source-at-provision").write_text(source_sha + "\n", encoding="utf-8")
    freeze = subprocess.check_output([python, "-m", "pip", "freeze", "--all"], text=True)
    (venv / ".scraper-runtime-freeze.txt").write_text(
        "\n".join(sorted(freeze.splitlines())) + "\n", encoding="utf-8"
    )
    (runtime / "prod-venv").symlink_to(venv)
    env = os.environ | {
        "SCRAPER_MAIN": str(tmp_path),
        "SCRAPER_WORKTREE": str(worktree),
        "SCRAPER_BASE_PYTHON": python,
        "SCRAPER_RUNNER_LOCK_OWNER_PID": str(os.getpid()),
        "SCRAPER_EXPECTED_SOURCE_SHA": source_sha,
    }
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import subprocess,sys; sys.exit(subprocess.call(sys.argv[1:]))",
            str(SCRIPTS / "provision_scraper_runtime.sh"),
            "--held-lock",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert (runtime / "prod-venv").resolve() == venv
    assert (lock / "pid").read_text(encoding="utf-8") == f"{os.getpid()}\n"
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=worktree, text=True).strip() == source_sha

    env["SCRAPER_EXPECTED_SOURCE_SHA"] = "0" * 40 if source_sha != "0" * 40 else "f" * 40
    refused = subprocess.run(
        [
            sys.executable,
            "-c",
            "import subprocess,sys; sys.exit(subprocess.call(sys.argv[1:]))",
            str(SCRIPTS / "provision_scraper_runtime.sh"),
            "--held-lock",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert refused.returncode != 0
    assert "production source moved" in refused.stderr
    assert (runtime / "prod-venv").resolve() == venv

    env["SCRAPER_EXPECTED_SOURCE_SHA"] = source_sha
    env["SCRAPER_TEST_MUTATE_REQUIREMENTS"] = "1"
    refused_mutation = subprocess.run(
        [
            sys.executable,
            "-c",
            "import subprocess,sys; sys.exit(subprocess.call(sys.argv[1:]))",
            str(SCRIPTS / "provision_scraper_runtime.sh"),
            "--held-lock",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert refused_mutation.returncode != 0
    assert "production source moved before runtime activation" in refused_mutation.stderr
    assert (runtime / "prod-venv").resolve() == venv
    env.pop("SCRAPER_TEST_MUTATE_REQUIREMENTS")
    (worktree / "requirements.txt").write_text("", encoding="utf-8")

    (venv / ".scraper-runtime-freeze.txt").write_text("requests>=2\n", encoding="utf-8")
    refused_freeze = subprocess.run(
        [
            sys.executable,
            "-c",
            "import subprocess,sys; sys.exit(subprocess.call(sys.argv[1:]))",
            str(SCRIPTS / "provision_scraper_runtime.sh"),
            "--held-lock",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert refused_freeze.returncode != 0
    assert "prior scraper freeze differs from installed distributions" in refused_freeze.stderr
    assert (runtime / "prod-venv").resolve() == venv

    (venv / ".scraper-runtime-freeze.txt").write_text(
        freeze.replace("pip==", "pip==999999999999", 1), encoding="utf-8"
    )
    refused_changed_exact_freeze = subprocess.run(
        [
            sys.executable,
            "-c",
            "import subprocess,sys; sys.exit(subprocess.call(sys.argv[1:]))",
            str(SCRIPTS / "provision_scraper_runtime.sh"),
            "--held-lock",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert refused_changed_exact_freeze.returncode != 0
    assert "prior scraper freeze differs from installed distributions" in refused_changed_exact_freeze.stderr
    assert (runtime / "prod-venv").resolve() == venv


def test_advanced_source_attests_reused_runtime_for_later_python_drift(tmp_path: Path):
    python = os.environ.get("SCRAPER_TEST_PYTHON")
    if not python or subprocess.run(
        [python, "-m", "pip", "check"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    ).returncode != 0:
        pytest.skip("needs a healthy Python with pip for the synthetic runtime")

    source = tmp_path / "source"
    (source / "scripts").mkdir(parents=True)
    (source / "requirements.txt").write_text("", encoding="utf-8")
    (source / "scripts" / "check_scraper_runtime.py").write_text(
        "import os,sys\nprint(os.environ.get('SCRAPER_TEST_FINGERPRINT','old') if '--fingerprint' in sys.argv else '{}')\n",
        encoding="utf-8",
    )
    for args in (
        ["init", "-q", "--initial-branch=main"],
        ["add", "."],
        ["-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "old source"],
    ):
        subprocess.run(["git", *args], cwd=source, check=True, capture_output=True)
    old_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip()
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=source, check=True)
    subprocess.run(["git", "push", "-q", "-u", "origin", "main"], cwd=source, check=True)

    runtime = tmp_path / "output" / "local-scraper"
    old = runtime / "prod-venvs" / "old"
    (old / "bin").mkdir(parents=True)
    (old / "bin" / "python").write_text(
        f"#!/bin/sh\nexec {shlex.quote(python)} \"$@\"\n", encoding="utf-8"
    )
    (old / "bin" / "python").chmod(0o755)
    (old / ".complete").touch()
    (old / ".source-at-provision").write_text(old_sha + "\n", encoding="utf-8")
    freeze = "\n".join(
        sorted(subprocess.check_output([python, "-m", "pip", "freeze", "--all"], text=True).splitlines())
    ) + "\n"
    (old / ".scraper-runtime-freeze.txt").write_text(freeze, encoding="utf-8")
    (runtime / "prod-venv").symlink_to(old)

    (source / "README.md").write_text("new source, same requirements\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=source, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "new source"],
        cwd=source,
        check=True,
    )
    new_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip()
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=source, check=True)
    subprocess.run(["git", "reset", "-q", "--hard", old_sha], cwd=source, check=True)

    env = os.environ | {
        "SCRAPER_MAIN": str(tmp_path),
        "SCRAPER_WORKTREE": str(source),
        "SCRAPER_BASE_PYTHON": python,
    }
    attestation = runtime / "source-attestations" / f"{new_sha}.old"
    (old / ".scraper-runtime-freeze.txt").write_text("requests>=2\n", encoding="utf-8")
    invalid = subprocess.run(
        ["zsh", str(SCRIPTS / "provision_scraper_runtime.sh")],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert invalid.returncode != 0
    assert not attestation.exists()
    assert (runtime / "prod-venv").resolve() == old
    (old / ".scraper-runtime-freeze.txt").write_text(freeze, encoding="utf-8")
    missing_target = subprocess.run(
        ["zsh", str(SCRIPTS / "provision_scraper_runtime.sh")],
        env=env | {"SCRAPER_IMPERSONATE_TARGET": "missing-synthetic-target"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert missing_target.returncode != 0
    assert "impersonation target unavailable" in missing_target.stderr
    assert not attestation.exists()
    assert (runtime / "prod-venv").resolve() == old
    normal = subprocess.run(
        ["zsh", str(SCRIPTS / "provision_scraper_runtime.sh")],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert normal.returncode == 0, normal.stderr
    assert (runtime / "prod-venv").resolve() == old
    assert (old / ".source-at-provision").read_text().strip() == old_sha
    expected_hash = hashlib.sha256(freeze.encode()).hexdigest()
    assert attestation.read_text().strip() == expected_hash

    new = runtime / "prod-venvs" / "new"
    shutil.copytree(old, new)
    lock = runtime / "runner.lock"
    lock.mkdir()
    (lock / "pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
    env.update(
        SCRAPER_RUNNER_LOCK_OWNER_PID=str(os.getpid()),
        SCRAPER_EXPECTED_SOURCE_SHA=new_sha,
        SCRAPER_TEST_FINGERPRINT="new",
    )
    command = [
        sys.executable,
        "-c",
        "import subprocess,sys; sys.exit(subprocess.call(sys.argv[1:]))",
        str(SCRIPTS / "provision_scraper_runtime.sh"),
        "--held-lock",
    ]
    attestation.write_text("0" * 64 + "\n", encoding="utf-8")
    refused = subprocess.run(command, env=env, capture_output=True, text=True, timeout=30, check=False)
    assert refused.returncode != 0
    assert (runtime / "prod-venv").resolve() == old
    attestation.write_text(expected_hash + "\n", encoding="utf-8")
    recovered = subprocess.run(command, env=env, capture_output=True, text=True, timeout=30, check=False)
    assert recovered.returncode == 0, recovered.stderr
    assert (runtime / "prod-venv").resolve() == new


@pytest.mark.parametrize(
    ("mode", "expected_rc", "expected_stage", "scrapes"),
    [
        ("success", 0, "completed", 1),
        ("fail", 42, "runtime-reprovision", 0),
        ("timeout", 124, "runtime-reprovision-timeout", 0),
        ("mutate", 1, "runtime-source-changed", 0),
        ("orphan", 124, "runtime-reprovision-timeout", 0),
    ],
)
def test_wrapper_reconciles_missing_fingerprint_once_without_real_scrape(
    tmp_path: Path, mode: str, expected_rc: int, expected_stage: str, scrapes: int
):
    source = tmp_path / "source"
    scripts = source / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(SCRIPTS / "pi_scrape_hourly.sh", scripts / "pi_scrape_hourly.sh")
    (source / "requirements.txt").write_text("", encoding="utf-8")
    (scripts / "check_scraper_runtime.py").write_text(
        "import sys\nprint('synthetic' if '--fingerprint' in sys.argv else '{}')\n",
        encoding="utf-8",
    )
    (scripts / "pi_active_campaigns_scrape.py").write_text(
        "import os\nfrom pathlib import Path\n"
        "p=Path(os.environ['SCRAPER_TEST_SCRAPE_MARKER'])\n"
        "p.write_text(str(int(p.read_text()) + 1 if p.exists() else 1))\n",
        encoding="utf-8",
    )
    (scripts / "provision_scraper_runtime.sh").write_text(
        "#!/usr/bin/env python3\n"
        "import os, pathlib, shutil, subprocess, sys, time\n"
        "assert sys.argv[1:] == ['--held-lock']\n"
        "r=pathlib.Path(os.environ['SCRAPER_MAIN'])/'output/local-scraper'\n"
        "assert (r/'runner.lock/pid').read_text().strip() == os.environ['SCRAPER_RUNNER_LOCK_OWNER_PID']\n"
        "mode=os.environ['SCRAPER_TEST_PROVISION_MODE']\n"
        "if mode == 'fail': sys.exit(42)\n"
        "if mode == 'timeout': time.sleep(30); sys.exit(1)\n"
        "if mode == 'mutate': (pathlib.Path(os.environ['SCRAPER_WORKTREE'])/'requirements.txt').write_text('changed\\n'); sys.exit(0)\n"
        "if mode == 'orphan':\n"
        "  child_code=\"import os, pathlib, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); pathlib.Path(os.environ['SCRAPER_TEST_CHILD_PID']).write_text(str(os.getpid())); time.sleep(30)\"\n"
        "  child=subprocess.Popen([sys.executable,'-c',child_code])\n"
        "  pid=pathlib.Path(os.environ['SCRAPER_TEST_CHILD_PID'])\n"
        "  while not pid.exists(): time.sleep(0.01)\n"
        "  time.sleep(30)\n"
        "v=r/'prod-venvs/synthetic'\n"
        "(v/'bin').mkdir(parents=True)\n"
        "shutil.copy2(r/'prod-venvs/prior/bin/python', v/'bin/python')\n"
        "(v/'.source-at-provision').write_text(os.environ['SCRAPER_EXPECTED_SOURCE_SHA']+'\\n')\n"
        "(v/'.scraper-runtime-freeze.txt').write_text('pip==0\\n')\n"
        "(v/'.complete').touch()\n"
        "link=r/'.candidate-link'; link.symlink_to(v); os.replace(link, r/'prod-venv')\n",
        encoding="utf-8",
    )
    (scripts / "provision_scraper_runtime.sh").chmod(0o755)
    for args in (
        ["init", "-q", "--initial-branch=main"],
        ["add", "."],
        ["-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "fixture"],
    ):
        subprocess.run(["git", *args], cwd=source, check=True, capture_output=True)
    source_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip()
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=source, check=True)
    subprocess.run(["git", "push", "-q", "-u", "origin", "main"], cwd=source, check=True)

    runtime = tmp_path / "output" / "local-scraper"
    prior = runtime / "prod-venvs" / "prior"
    (prior / "bin").mkdir(parents=True)
    (prior / ".complete").touch()
    (prior / ".source-at-provision").write_text(source_sha + "\n", encoding="utf-8")
    (prior / "bin" / "python").write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = -m ] && [ \"$2\" = pip ]; then\n"
        "  if [ \"$3\" = check ]; then exit 0; fi\n"
        "  if [ \"$3\" = freeze ]; then printf 'pip==0\\n'; exit 0; fi\n"
        "fi\n"
        f"exec {shlex.quote(sys.executable)} \"$@\"\n",
        encoding="utf-8",
    )
    (prior / "bin" / "python").chmod(0o755)
    (runtime / "prod-venv").symlink_to(prior)
    marker = tmp_path / "synthetic-scrape-count"
    child_pid_path = tmp_path / "orphan-child-pid"
    env = os.environ | {
        "SCRAPER_MAIN": str(tmp_path),
        "SCRAPER_WORKTREE": str(source),
        "SCRAPER_BASE_PYTHON": sys.executable,
        "SCRAPER_REPROVISION_TIMEOUT_SECONDS": "1",
        "SCRAPER_TEST_PROVISION_MODE": mode,
        "SCRAPER_TEST_SCRAPE_MARKER": str(marker),
        "SCRAPER_TEST_CHILD_PID": str(child_pid_path),
    }
    result = subprocess.run(
        ["zsh", str(scripts / "pi_scrape_hourly.sh")],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == expected_rc, result.stderr
    assert f'"stage": "{expected_stage}"' in (runtime / "SCRAPER_STATUS.json").read_text()
    assert (int(marker.read_text()) if marker.exists() else 0) == scrapes
    assert (runtime / "prod-venv").resolve() == (runtime / "prod-venvs" / ("synthetic" if mode == "success" else "prior"))
    assert not (runtime / "runner.lock").exists()
    if mode == "orphan":
        child_pid = child_pid_path.read_text()
        for _ in range(30):
            state = subprocess.run(
                ["ps", "-p", child_pid, "-o", "stat="],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.strip()
            if not state or state.startswith("Z"):
                break
            time.sleep(0.1)
        assert not state or state.startswith("Z"), f"orphan child survived: {child_pid}"


def _lock_fixture(tmp_path: Path, pid: str, boot: str | None = None, status: str | None = None):
    runtime = tmp_path / "output" / "local-scraper"
    lock = runtime / "runner.lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text(pid + "\n", encoding="utf-8")
    if boot is not None:
        (lock / "boot").write_text(boot + "\n", encoding="utf-8")
    if status is not None:
        (runtime / "SCRAPER_STATUS.json").write_text(status, encoding="utf-8")
    hook_log = tmp_path / "hook.log"
    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\necho \"$1\" >> {shlex.quote(str(hook_log))}\n", encoding="utf-8")
    hook.chmod(0o755)
    env = os.environ | {
        "SCRAPER_MAIN": str(tmp_path),
        "SCRAPER_WORKTREE": str(tmp_path),
        "SCRAPER_RECOVERY_HOOK": str(hook),
    }
    return runtime, lock, hook_log, env


def _current_boot() -> str:
    return subprocess.check_output(["sysctl", "-n", "kern.bootsessionuuid"], text=True).strip()


@pytest.mark.parametrize(
    ("pid", "boot", "prior", "expected_stage", "expected_ok", "handed_off"),
    [
        ("99999999", None, None, "lock-stale", "false", True),
        ("not-a-pid", None, None, "lock-ambiguous", "false", True),
        ("SELF", "CURRENT", '{"ok": null, "stage": "scraping", "rc": 0, "at": "live"}', "lock-busy", "null", False),
        # A live pid recorded under an earlier boot is a reused pid, never a running scrape.
        ("SELF", "earlier-boot-id", None, "lock-stale", "false", True),
        (
            "99999999",
            None,
            '{"ok": false, "stage": "fetch-children-unknown", "rc": 125, "at": "x"}',
            "lock-stale-after-children-unknown",
            "false",
            True,
        ),
    ],
)
def test_refused_lock_writes_distinct_status_and_hands_off(
    tmp_path: Path, pid, boot, prior, expected_stage, expected_ok, handed_off
):
    pid = str(os.getpid()) if pid == "SELF" else pid
    boot = _current_boot() if boot == "CURRENT" else boot
    runtime, lock, hook_log, env = _lock_fixture(tmp_path, pid, boot, prior)
    result = subprocess.run(
        ["zsh", str(SCRIPTS / "pi_scrape_hourly.sh")],
        env=env, capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 75, result.stderr
    status = (runtime / "SCRAPER_STATUS.json").read_text(encoding="utf-8")
    if expected_stage == "lock-busy":
        assert status == prior  # the live run's status line is left alone
    else:
        assert f'"stage": "{expected_stage}"' in status
        assert f'"ok": {expected_ok}' in status
    assert f"stage={expected_stage}" in result.stderr
    assert (hook_log.read_text().split() if hook_log.exists() else []) == (
        [expected_stage] if handed_off else []
    )
    # The wrapper never removes or rewrites a lock it does not own.
    assert (lock / "pid").read_text(encoding="utf-8") == pid + "\n"


def test_new_lock_records_owner_boot_and_reason(tmp_path: Path):
    runtime = tmp_path / "output" / "local-scraper"
    seen = tmp_path / "seen"
    env = os.environ | {
        "SCRAPER_MAIN": str(tmp_path),
        "SCRAPER_WORKTREE": str(tmp_path / "missing-worktree"),
        "SCRAPER_BASE_PYTHON": "/bin/sh",
    }
    # Stop right after the lock is taken (missing worktree) and inspect it via the trap-free copy.
    script = (SCRIPTS / "pi_scrape_hourly.sh").read_text(encoding="utf-8").replace(
        'write_status null "starting" 0',
        f'cp -R "$RUNNER_LOCK" {shlex.quote(str(seen))}\nwrite_status null "starting" 0',
        1,
    )
    copy = tmp_path / "wrapper.sh"
    copy.write_text(script, encoding="utf-8")
    result = subprocess.run(["zsh", str(copy)], env=env, capture_output=True, text=True, timeout=15, check=False)
    assert result.returncode == 1
    assert '"stage": "worktree-missing"' in (runtime / "SCRAPER_STATUS.json").read_text()
    assert (seen / "pid").read_text().strip().isdigit()
    assert (seen / "boot").read_text().strip() == _current_boot()
    assert (seen / "reason").read_text().startswith("running since ")
    assert not (runtime / "runner.lock").exists()


def test_drift_hands_off_and_releases_lock(tmp_path: Path):
    source = tmp_path / "source"
    scripts = source / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(SCRIPTS / "pi_scrape_hourly.sh", scripts / "pi_scrape_hourly.sh")
    for name in ("check_scraper_runtime.py", "provision_scraper_runtime.sh"):
        (scripts / name).write_text("", encoding="utf-8")
    (source / "requirements.txt").write_text("", encoding="utf-8")
    for args in (
        ["init", "-q", "--initial-branch=main"],
        ["add", "."],
        ["-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "fixture"],
    ):
        subprocess.run(["git", *args], cwd=source, check=True, capture_output=True)
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=source, check=True)
    subprocess.run(["git", "push", "-q", "-u", "origin", "main"], cwd=source, check=True)
    installed = tmp_path / "output" / "local-scraper" / "run_prod_scrape.sh"
    installed.parent.mkdir(parents=True)
    installed.write_text((SCRIPTS / "pi_scrape_hourly.sh").read_text() + "\n# local edit\n")
    hook_log = tmp_path / "hook.log"
    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\necho \"$1\" >> {shlex.quote(str(hook_log))}\n", encoding="utf-8")
    hook.chmod(0o755)
    env = os.environ | {
        "SCRAPER_MAIN": str(tmp_path),
        "SCRAPER_WORKTREE": str(source),
        "SCRAPER_BASE_PYTHON": sys.executable,
        "SCRAPER_RECOVERY_HOOK": str(hook),
    }
    result = subprocess.run(["zsh", str(installed)], env=env, capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 1, result.stderr
    assert '"stage": "runner-drift"' in (installed.parent / "SCRAPER_STATUS.json").read_text()
    assert hook_log.read_text().split() == ["runner-drift"]
    assert not (installed.parent / "runner.lock").exists()


def _rollback_fixture(tmp_path: Path):
    source = tmp_path / "source"
    scripts = source / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(SCRIPTS / "pi_scrape_hourly.sh", scripts / "pi_scrape_hourly.sh")
    (source / "requirements.txt").write_text("", encoding="utf-8")
    (scripts / "check_scraper_runtime.py").write_text(
        "import sys\nprint('synthetic' if '--fingerprint' in sys.argv else '{}')\n", encoding="utf-8"
    )
    (scripts / "provision_scraper_runtime.sh").write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
    (scripts / "pi_active_campaigns_scrape.py").write_text(
        "import os, pathlib, sys\n"
        "forced = os.environ.get('SCRAPER_TEST_FORCE_RC')\n"
        "sys.exit(int(forced) if forced else int((pathlib.Path(__file__).parents[1] / 'scrape_rc').read_text()))\n",
        encoding="utf-8",
    )
    (source / "scrape_rc").write_text("0\n", encoding="utf-8")
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    for args in (
        ["init", "-q", "--initial-branch=main"],
        ["remote", "add", "origin", str(origin)],
    ):
        subprocess.run(["git", *args], cwd=source, check=True, capture_output=True)

    def commit(scrape_rc: int, extra: dict[str, str] | None = None) -> str:
        # A developer pushes on top of main, wherever the production worktree is pinned.
        subprocess.run(["git", "reset", "-q", "--hard", "origin/main"], cwd=source, capture_output=True)
        (source / "scrape_rc").write_text(f"{scrape_rc}\n", encoding="utf-8")
        for name, text in (extra or {}).items():
            (source / name).write_text(text, encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=source, check=True)
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=t@example.test", "commit", "-qm", f"rc {scrape_rc}"],
            cwd=source, check=True,
        )
        subprocess.run(["git", "push", "-q", "-u", "origin", "main"], cwd=source, check=True, capture_output=True)
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip()

    runtime = tmp_path / "output" / "local-scraper"
    venv = runtime / "prod-venvs" / "synthetic"
    (venv / "bin").mkdir(parents=True)
    (venv / ".complete").touch()
    (venv / ".scraper-runtime-freeze.txt").write_text("pip==0\n", encoding="utf-8")
    (venv / "bin" / "python").write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = -m ] && [ \"$2\" = pip ]; then\n"
        "  if [ \"$3\" = check ]; then exit 0; fi\n"
        "  if [ \"$3\" = freeze ]; then printf 'pip==0\\n'; exit 0; fi\n"
        "fi\n"
        f"exec {shlex.quote(sys.executable)} \"$@\"\n",
        encoding="utf-8",
    )
    (venv / "bin" / "python").chmod(0o755)
    (runtime / "prod-venv").symlink_to(venv)
    env = os.environ | {
        "SCRAPER_MAIN": str(tmp_path),
        "SCRAPER_WORKTREE": str(source),
        "SCRAPER_BASE_PYTHON": sys.executable,
    }

    def run(**extra_env: str):
        result = subprocess.run(
            ["zsh", str(scripts / "pi_scrape_hourly.sh")], env=env | extra_env, capture_output=True, text=True, timeout=30
        )
        status = (runtime / "SCRAPER_STATUS.json").read_text(encoding="utf-8")
        return result, status

    return commit, run, runtime


def test_failed_main_rolls_back_to_last_good_until_main_moves(tmp_path: Path):
    commit, run, runtime = _rollback_fixture(tmp_path)
    good = commit(0)
    result, status = run()
    assert result.returncode == 0, result.stderr
    assert f'"sha": "{good}", "pinned": false' in status
    assert (runtime / "last-good-sha").read_text().strip() == good

    bad = commit(1)
    result, status = run()
    assert result.returncode == 1
    assert '"stage": "scrape-exit"' in status and f'"sha": "{bad}"' in status

    # Next run: main is held back to the last good revision, and says so.
    for _ in range(2):
        result, status = run()
        assert result.returncode == 0, result.stderr
        assert f'"sha": "{good}", "pinned": true' in status
        assert f"ROLLBACK: main {bad[:12]} failed at run time; running last good {good[:12]}" in result.stderr
        assert (runtime / "pinned-sha").read_text().split() == [bad, good]

    fixed = commit(0)
    result, status = run()
    assert result.returncode == 0, result.stderr
    assert f'"sha": "{fixed}", "pinned": false' in status
    assert "rollback ended: main moved" in result.stderr
    assert not (runtime / "pinned-sha").exists()
    assert (runtime / "last-good-sha").read_text().strip() == fixed


def test_rollback_ends_when_last_good_fails_too(tmp_path: Path):
    commit, run, runtime = _rollback_fixture(tmp_path)
    good = commit(0)
    assert run()[0].returncode == 0
    commit(1)
    assert run()[0].returncode == 1
    # The environment now breaks every revision: the pinned good revision fails as well.
    result, status = run(SCRAPER_TEST_FORCE_RC="1")
    assert result.returncode == 1
    assert f'"sha": "{good}", "pinned": true' in status and '"stage": "scrape-exit"' in status
    result, status = run()
    assert "rollback ended: last good" in result.stderr
    assert '"pinned": false' in status
    assert not (runtime / "pinned-sha").exists()


def test_no_rollback_when_runtime_files_differ(tmp_path: Path):
    commit, run, runtime = _rollback_fixture(tmp_path)
    commit(0)
    assert run()[0].returncode == 0
    bad = commit(1, {"requirements.txt": "# changed\n"})
    assert run()[0].returncode == 1
    result, status = run()
    assert result.returncode == 1
    assert f'"sha": "{bad}", "pinned": false' in status
    assert not (runtime / "pinned-sha").exists()
