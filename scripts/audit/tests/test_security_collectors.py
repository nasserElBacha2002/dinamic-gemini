"""Regression coverage for the security audit entry points."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest


AUDIT_SCRIPTS = Path(__file__).resolve().parents[1]


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "repo with spaces"
    scripts = root / "scripts" / "audit"
    scripts.mkdir(parents=True)
    for name in ("run_security_audit.sh", "run_backend_audit.sh", "resolve_python.sh"):
        shutil.copy(AUDIT_SCRIPTS / name, scripts / name)
    subprocess.run(["git", "init", "--quiet", root], check=True)
    return root, scripts


@pytest.mark.parametrize(
    ("docker_code", "collector_code", "sidecar_code"),
    [(0, 0, "0"), (3, 0, "1"), (1, 2, "2"), (125, 125, "125")],
)
def test_gitleaks_from_sh_scans_tracked_working_tree(
    checkout, tmp_path, docker_code, collector_code, sidecar_code
):
    root, scripts = checkout
    (root / ".gitleaks.toml").touch()
    directory = root / "directory with newline\n"
    directory.mkdir()
    tracked = directory / "tracked file\nwith newline.txt"
    tracked.write_text("indexed\n")
    deleted = root / "deleted.txt"
    deleted.touch()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n")
    (root / "link.txt").symlink_to(outside)
    subprocess.run(["git", "-C", root, "add", "--all"], check=True)
    tracked.write_text("working tree\n")
    deleted.unlink()
    (root / "untracked.txt").touch()

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(
        """#!/bin/sh
set -eu
[ "$1 $2 $3 $5" = 'run --rm -v -v' ] || exit 98
scan=${4%:/repo:ro}
report=${6%:/out}/backend-gitleaks.json
[ -f "$scan/.gitleaks.toml" ] || exit 98
[ "$(cat "$scan/directory with newline
/tracked file
with newline.txt")" = 'working tree' ] || exit 98
for omitted in deleted.txt untracked.txt link.txt; do
  [ ! -e "$scan/$omitted" ] && [ ! -L "$scan/$omitted" ] || exit 98
done
for arg do
  if [ "$arg" = '--exit-code=3' ]; then
    has_findings_code=1
  fi
done
[ "${has_findings_code:-0}" = 1 ] || exit 98
if [ "$FAKE_DOCKER_CODE" = 3 ]; then
  printf '[{"RuleID":"fixture"}]\n' >"$report"
fi
exit "$FAKE_DOCKER_CODE"
"""
    )
    docker.chmod(0o755)
    report = root / "audit" / "raw" / "backend-gitleaks.json"
    report.parent.mkdir(parents=True)
    report.write_text("stale")
    result = subprocess.run(
        ["sh", scripts / "run_security_audit.sh"],
        cwd=tmp_path,
        env={
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_DOCKER_CODE": str(docker_code),
            "TMPDIR": str(tmp_path),
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == collector_code, result.stdout + result.stderr
    assert report.with_suffix(".json.exitcode").read_text().strip() == sidecar_code
    assert list(tmp_path.glob("gitleaks-wt.*")) == []
    if docker_code == 0:
        assert report.read_text().strip() == "[]"
    elif docker_code == 3:
        assert report.read_text().strip() == '[{"RuleID":"fixture"}]'
    else:
        assert f"exit {docker_code}" in report.read_text()


@pytest.mark.parametrize(
    ("has_requirements", "pip_code", "sidecar_code"),
    [(True, "0", "0"), (True, "1", "2"), (False, "0", "2")],
)
def test_backend_audit_targets_image_requirements(
    checkout, tmp_path, has_requirements, pip_code, sidecar_code
):
    root, scripts = checkout
    backend = root / "backend"
    backend.mkdir()
    (backend / "pyproject.toml").touch()
    requirements = backend / "requirements.txt"
    if has_requirements:
        requirements.touch()
    python = tmp_path / "audit-python"
    python.write_text(
        """#!/bin/sh
case "$1 $2" in
  '-c import pip_audit') exit 0 ;;
  '-m pip_audit')
    printf '%s\n' "$@" >"$AUDIT_ARGS"
    if [ "$FAKE_PIP_CODE" = 1 ]; then
      echo 'ERROR: dependency resolution failed' >&2
      exit 1
    fi
    echo '{"dependencies": []}'
    ;;
  *) exit 1 ;;
esac
"""
    )
    python.chmod(0o755)
    args_file = tmp_path / "pip-audit-args"

    result = subprocess.run(
        ["sh", scripts / "run_backend_audit.sh"],
        cwd=tmp_path,
        env={
            **os.environ,
            "AUDIT_PYTHON": str(python),
            "AUDIT_ARGS": str(args_file),
            "FAKE_PIP_CODE": pip_code,
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    sidecar = root / "audit" / "raw" / "backend-pip-audit.json.exitcode"
    assert sidecar.read_text().strip() == sidecar_code
    if has_requirements:
        assert args_file.read_text().splitlines() == [
            "-m",
            "pip_audit",
            "-r",
            str(requirements),
            "--strict",
            "--format",
            "json",
        ]
    else:
        assert not args_file.exists()
    if pip_code == "1":
        assert "dependency resolution failed" in sidecar.with_suffix("").read_text()
