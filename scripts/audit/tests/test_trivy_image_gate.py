"""Keep the temporary Trivy exceptions scoped and fail closed."""

from copy import deepcopy
from datetime import date
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_trivy_image import review_findings  # noqa: E402


IMAGE = "dinamic-audit-api:ci"
CVE = "CVE-2026-6653"


class ImageGateTest(unittest.TestCase):
    def setUp(self):
        self.policy = {
            "expires_on": "2026-12-30",
            "images": [IMAGE, "dinamic-audit-worker:ci"],
            "debian_major": "13",
            "architecture": "amd64",
            "findings": {"CRITICAL": {}, "HIGH": {"libxml2": [CVE]}},
        }
        self.finding = {
            "PkgName": "libxml2",
            "InstalledVersion": "2.12.7+dfsg+really2.9.14-2.1+deb13u3",
            "VulnerabilityID": CVE,
            "Severity": "HIGH",
            "Status": "affected",
        }
        self.report = {
            "SchemaVersion": 2,
            "ArtifactName": IMAGE,
            "ArtifactType": "container_image",
            "Metadata": {
                "OS": {"Family": "debian", "Name": "13.8"},
                "ImageConfig": {"architecture": "amd64"},
            },
            "Results": [{
                "Class": "os-pkgs",
                "Type": "debian",
                "Target": f"{IMAGE} (debian 13.8)",
                "Vulnerabilities": [self.finding],
            }],
        }

    def outcome(self, today=date(2026, 12, 29)):
        allowed, blocked = review_findings(self.report, self.policy, IMAGE, today)
        return len(allowed), len(blocked)

    def test_accepts_only_the_reviewed_unfixed_finding_before_expiry(self):
        self.assertEqual(self.outcome(), (1, 0))
        self.assertEqual(self.outcome(date(2026, 12, 30)), (0, 1))

    def test_blocks_a_new_cve_package_or_higher_severity(self):
        for key, value in (
            ("VulnerabilityID", "CVE-2026-1234"),
            ("PkgName", "libxml2-other"),
            ("Severity", "CRITICAL"),
        ):
            with self.subTest(key=key):
                self.report["Results"][0]["Vulnerabilities"] = [
                    dict(self.finding, **{key: value})
                ]
                self.assertEqual(self.outcome(), (0, 1))

    def test_blocks_any_fix_or_unrecognized_status(self):
        for change in (
            {"FixedVersion": "2.99.0"},
            {"Status": "fixed"},
            {"Status": "unknown"},
        ):
            with self.subTest(change=change):
                self.report["Results"][0]["Vulnerabilities"] = [
                    dict(self.finding, **change)
                ]
                self.assertEqual(self.outcome(), (0, 1))

    def test_blocks_exceptions_outside_the_approved_image_scope(self):
        self.policy["images"] = ["dinamic-audit-worker:ci"]
        self.assertEqual(self.outcome(), (0, 1))

    def test_blocks_exceptions_outside_debian_13_amd64(self):
        metadata = self.report["Metadata"]
        metadata["OS"]["Name"] = "12.9"
        self.assertEqual(self.outcome(), (0, 1))
        metadata["OS"]["Name"] = "13.8"
        metadata["ImageConfig"]["architecture"] = "arm64"
        self.assertEqual(self.outcome(), (0, 1))

    def test_other_scanners_remain_blocking(self):
        python_result = deepcopy(self.report["Results"][0])
        python_result.update(Class="lang-pkgs", Type="python-pkg", Target="Python")
        self.report["Results"].append(python_result)
        self.assertEqual(self.outcome(), (1, 1))

    def test_rejects_missing_os_result_and_wrong_artifact(self):
        self.report["ArtifactName"] = "another-image"
        with self.assertRaisesRegex(ValueError, "expected a Trivy v2 report"):
            self.outcome()
        self.report["ArtifactName"] = IMAGE
        self.report["Results"][0]["Class"] = "lang-pkgs"
        with self.assertRaisesRegex(ValueError, "no OS package scan"):
            self.outcome()

    def test_rejects_a_scalar_policy_field_that_could_match_substrings(self):
        self.policy["findings"]["HIGH"]["libxml2"] = CVE + "9"
        with self.assertRaisesRegex(ValueError, "exact vulnerability IDs"):
            self.outcome()

    def test_clean_os_report_passes_after_expiry(self):
        del self.report["Results"][0]["Vulnerabilities"]
        self.assertEqual(self.outcome(date(2026, 12, 30)), (0, 0))


if __name__ == "__main__":
    unittest.main()
