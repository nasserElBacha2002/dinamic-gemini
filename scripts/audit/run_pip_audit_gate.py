"""Run pip-audit on pinned backend requirements with reviewed CVE exceptions."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import date
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_POLICY = ROOT / ".github/actions/security-audit/python-requirements-exceptions.json"


def load_policy(path: Path) -> dict:
    policy = json.loads(path.read_text(encoding="utf-8"))
    for key in ("ticket", "expires_on", "requirements_file", "ignore_vulns"):
        if key not in policy:
            raise ValueError(f"missing policy field: {key}")
    ignore_vulns = policy["ignore_vulns"]
    if not isinstance(ignore_vulns, list):
        raise ValueError("ignore_vulns must be a list")
    for item in ignore_vulns:
        if not isinstance(item, dict):
            raise ValueError("ignore_vulns entries must be objects")
        for key in ("package", "id"):
            if key not in item:
                raise ValueError(f"ignore_vulns entry missing {key}")
        if not str(item["id"]).startswith("CVE-"):
            raise ValueError("ignore_vulns id must be a CVE identifier")
    return policy


def main() -> int:
    policy_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_POLICY
    policy = load_policy(policy_path)
    expiry = date.fromisoformat(policy["expires_on"])
    if date.today() >= expiry:
        print(f"{policy_path}: exception policy expired on {policy['expires_on']}", file=sys.stderr)
        return 1

    requirements = ROOT / policy["requirements_file"]
    if not requirements.is_file():
        print(f"missing requirements file: {requirements}", file=sys.stderr)
        return 1

    cmd = [sys.executable, "-m", "pip_audit", "-r", str(requirements), "--strict"]
    for item in policy["ignore_vulns"]:
        cmd.extend(["--ignore-vuln", item["id"]])

    return subprocess.call(cmd)


if __name__ == "__main__":
    raise SystemExit(main())