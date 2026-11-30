"""Block high/critical image findings outside the reviewed Debian exceptions."""

import argparse
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sys


BLOCKING_SEVERITIES = {"HIGH", "CRITICAL"}
UNFIXED_STATUSES = {"affected", "fix_deferred", "will_not_fix"}


def review_findings(report, policy, image, today):
    if (
        report["SchemaVersion"] != 2
        or report["ArtifactType"] != "container_image"
        or report["ArtifactName"] != image
    ):
        raise ValueError(f"expected a Trivy v2 report for image {image}")

    results = report["Results"]
    if not isinstance(results, list) or not results:
        raise ValueError("image report has no scanner results")

    metadata = report["Metadata"]
    os = metadata["OS"]
    if not any(r["Class"] == "os-pkgs" and r["Type"] == os["Family"] for r in results):
        raise ValueError("image report has no OS package scan for the detected distribution")

    expiry = date.fromisoformat(policy["expires_on"])
    images = policy["images"]
    if not isinstance(images, list):
        raise ValueError("exception policy must list exact image names")
    eligible_image = (
        today < expiry
        and image in images
        and os["Family"] == "debian"
        and os["Name"].split(".", 1)[0] == policy["debian_major"]
        and metadata["ImageConfig"]["architecture"] == policy["architecture"]
    )

    exemptions = policy["findings"]
    allowed, blocked = [], []
    for result in results:
        vulnerabilities = result.get("Vulnerabilities", [])
        if not isinstance(vulnerabilities, list):
            raise ValueError("invalid vulnerabilities list")
        for finding in vulnerabilities:
            severity = finding["Severity"]
            if severity not in BLOCKING_SEVERITIES:
                if severity not in {"UNKNOWN", "LOW", "MEDIUM"}:
                    raise ValueError(f"invalid vulnerability severity: {severity!r}")
                continue

            package = finding["PkgName"]
            vulnerability = finding["VulnerabilityID"]
            approved_ids = exemptions[severity].get(package, [])
            if not isinstance(approved_ids, list):
                raise ValueError("exception policy must list exact vulnerability IDs")
            fixed_version = finding.get("FixedVersion", "")
            details = (
                f"{severity} {result['Target']}: {package}@{finding['InstalledVersion']}"
                f" {vulnerability} (fixed version: {fixed_version or 'unavailable'})"
            )
            if (
                eligible_image
                and result["Class"] == "os-pkgs"
                and result["Type"] == "debian"
                and fixed_version == ""
                and finding.get("Status") in UNFIXED_STATUSES
                and vulnerability in approved_ids
            ):
                allowed.append(details)
            else:
                blocked.append(details)
    return allowed, blocked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image")
    parser.add_argument("report", type=Path)
    parser.add_argument("policy", type=Path)
    args = parser.parse_args()

    try:
        report = json.loads(args.report.read_text(encoding="utf-8"))
        policy = json.loads(args.policy.read_text(encoding="utf-8"))
        allowed, blocked = review_findings(
            report, policy, args.image, datetime.now(timezone.utc).date()
        )
        expiry = policy["expires_on"]
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        print(f"Trivy image gate could not evaluate the scan: {error}", file=sys.stderr)
        return 2

    print(
        f"{args.image}: {len(allowed)} reviewed finding(s) allowed until {expiry} UTC; "
        f"{len(blocked)} blocking finding(s)."
    )
    for details in blocked:
        print(details, file=sys.stderr)
    return int(bool(blocked))


if __name__ == "__main__":
    sys.exit(main())
