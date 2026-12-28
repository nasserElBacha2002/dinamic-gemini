"""Keep temporary pip-audit exceptions scoped and fail closed."""

import json
from datetime import date
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_pip_audit_gate import load_policy  # noqa: E402


POLICY_PATH = (
    Path(__file__).resolve().parents[3]
    / ".github/actions/security-audit/python-requirements-exceptions.json"
)


class PipRequirementsGatePolicyTest(unittest.TestCase):
    def test_policy_file_loads_and_is_not_expired(self):
        policy = load_policy(POLICY_PATH)
        self.assertEqual(policy["ticket"], "DIN-534")
        self.assertGreater(date.fromisoformat(policy["expires_on"]), date(2026, 12, 28))
        self.assertEqual(policy["requirements_file"], "backend/requirements.txt")
        ids = [item["id"] for item in policy["ignore_vulns"]]
        self.assertIn("CVE-2026-137940", ids)
        self.assertTrue(all(v.startswith("CVE-") for v in ids))

    def test_rejects_scalar_ignore_entry(self):
        with self.assertRaisesRegex(ValueError, "ignore_vulns must be a list"):
            load_policy_dict(
                {
                    "ticket": "DIN-534",
                    "expires_on": "2026-12-30",
                    "requirements_file": "backend/requirements.txt",
                    "ignore_vulns": "CVE-2026-137940",
                }
            )

    def test_rejects_non_cve_id(self):
        with self.assertRaisesRegex(ValueError, "CVE identifier"):
            load_policy_dict(
                {
                    "ticket": "DIN-534",
                    "expires_on": "2026-12-30",
                    "requirements_file": "backend/requirements.txt",
                    "ignore_vulns": [{"package": "pillow", "id": "GHSA-xxxx"}],
                }
            )


def load_policy_dict(payload: dict) -> dict:
    tmp = Path(__file__).parent / "_tmp_pip_policy.json"
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    try:
        return load_policy(tmp)
    finally:
        tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()