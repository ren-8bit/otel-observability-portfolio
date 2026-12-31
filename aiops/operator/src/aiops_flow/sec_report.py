from __future__ import annotations

import csv
import json
from pathlib import Path

from aiops_flow.models import SecReportSummary, VulnerabilityRecord

_SEVERITY_ORDER: dict[str, int] = {
    "CRITICAL": 0,
    "HIGH": 1,
    "MEDIUM": 2,
    "LOW": 3,
    "UNKNOWN": 4,
}


def _escape_md_cell(value: str) -> str:
    return value.replace("|", r"\|").replace("\r", " ").replace("\n", " ").strip()


def _sort_key(record: VulnerabilityRecord) -> tuple[int, str, str, str]:
    rank = _SEVERITY_ORDER.get(record.severity.upper(), 99)
    return (rank, record.target, record.package, record.cve_id)


def parse_trivy_report(report_path: Path) -> list[VulnerabilityRecord]:
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    results = payload.get("Results") if isinstance(payload, dict) else None
    if not isinstance(results, list):
        return []

    records: list[VulnerabilityRecord] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        target = str(item.get("Target") or "")
        vulns = item.get("Vulnerabilities")
        if not isinstance(vulns, list):
            continue
        for vuln in vulns:
            if not isinstance(vuln, dict):
                continue
            fixed_raw = vuln.get("FixedVersion")
            fixed = str(fixed_raw).strip() if fixed_raw else "-"
            records.append(
                VulnerabilityRecord(
                    target=target,
                    package=str(vuln.get("PkgName") or ""),
                    installed_version=str(vuln.get("InstalledVersion") or ""),
                    fixed_version=fixed or "-",
                    severity=str(vuln.get("Severity") or "UNKNOWN").upper(),
                    cve_id=str(vuln.get("VulnerabilityID") or ""),
                )
            )

    records.sort(key=_sort_key)
    return records


def write_vulnerabilities_csv(
    records: list[VulnerabilityRecord],
    csv_path: Path,
) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8", newline="") as fp:
        writer = csv.writer(fp)
        writer.writerow(["Target", "Package", "Installed", "Fixed", "Severity", "CVE"])
        for rec in records:
            writer.writerow(
                [
                    rec.target,
                    rec.package,
                    rec.installed_version,
                    rec.fixed_version,
                    rec.severity,
                    rec.cve_id,
                ]
            )


def write_vulnerabilities_markdown(
    records: list[VulnerabilityRecord],
    markdown_path: Path,
    severities: tuple[str, ...] = ("CRITICAL", "HIGH"),
) -> int:
    allowed = {s.upper() for s in severities}
    filtered = [rec for rec in records if rec.severity.upper() in allowed]

    lines = [
        "| Target | Package | Installed | Fixed | Severity | CVE |",
        "|---|---|---|---|---|---|",
    ]
    for rec in filtered:
        lines.append(
            "| "
            + " | ".join(
                [
                    _escape_md_cell(rec.target),
                    _escape_md_cell(rec.package),
                    _escape_md_cell(rec.installed_version),
                    _escape_md_cell(rec.fixed_version),
                    _escape_md_cell(rec.severity),
                    _escape_md_cell(rec.cve_id),
                ]
            )
            + " |"
        )

    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(filtered)


def generate_sec_reports(
    input_path: Path,
    csv_path: Path,
    markdown_path: Path,
    markdown_severities: tuple[str, ...] = ("CRITICAL", "HIGH"),
) -> SecReportSummary:
    records = parse_trivy_report(input_path)
    write_vulnerabilities_csv(records, csv_path)
    high_or_critical = write_vulnerabilities_markdown(
        records,
        markdown_path,
        severities=markdown_severities,
    )
    return SecReportSummary(
        total_count=len(records),
        high_or_critical_count=high_or_critical,
        csv_path=csv_path,
        markdown_path=markdown_path,
    )
