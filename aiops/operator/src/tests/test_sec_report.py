from __future__ import annotations

import csv
import json
from pathlib import Path

from aiops_flow.main import main
from aiops_flow.sec_report import generate_sec_reports


def test_generate_sec_reports_outputs_csv_and_filtered_markdown(tmp_path: Path) -> None:
    trivy_json = tmp_path / "trivy-report.json"
    trivy_json.write_text(
        json.dumps(
            {
                "Results": [
                    {
                        "Target": "app/backend/go.mod",
                        "Vulnerabilities": [
                            {
                                "VulnerabilityID": "CVE-2026-0002",
                                "PkgName": "golang.org/x/net",
                                "InstalledVersion": "v0.30.0",
                                "FixedVersion": "v0.33.0",
                                "Severity": "HIGH",
                            },
                            {
                                "VulnerabilityID": "CVE-2026-0001",
                                "PkgName": "stdlib",
                                "InstalledVersion": "1.23.0",
                                "FixedVersion": None,
                                "Severity": "CRITICAL",
                            },
                            {
                                "VulnerabilityID": "CVE-2026-0003",
                                "PkgName": "example/low",
                                "InstalledVersion": "v1.0.0",
                                "FixedVersion": "v1.0.1",
                                "Severity": "LOW",
                            },
                        ],
                    },
                    {
                        "Target": "app/frontend/package-lock.json",
                        "Vulnerabilities": None,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    csv_out = tmp_path / "out" / "vulnerabilities.csv"
    md_out = tmp_path / "out" / "vulnerabilities.md"

    summary = generate_sec_reports(trivy_json, csv_out, md_out)
    assert summary.total_count == 3
    assert summary.high_or_critical_count == 2

    with csv_out.open(encoding="utf-8", newline="") as fp:
        rows = list(csv.reader(fp))
    assert rows[0] == ["Target", "Package", "Installed", "Fixed", "Severity", "CVE"]
    assert len(rows) == 4
    # CRITICAL が先頭に並ぶこと、FixedVersion 欠損が "-" になること
    assert rows[1] == ["app/backend/go.mod", "stdlib", "1.23.0", "-", "CRITICAL", "CVE-2026-0001"]
    assert rows[2][5] == "CVE-2026-0002"
    assert rows[3][5] == "CVE-2026-0003"

    md_lines = md_out.read_text(encoding="utf-8").strip().splitlines()
    assert len(md_lines) == 4
    assert "CVE-2026-0001" in md_lines[2]
    assert "CVE-2026-0002" in md_lines[3]
    assert "CVE-2026-0003" not in "\n".join(md_lines)


def test_cli_sec_report_subcommand(tmp_path: Path) -> None:
    trivy_json = tmp_path / "empty.json"
    trivy_json.write_text(json.dumps({"Results": []}), encoding="utf-8")

    csv_out = tmp_path / "v.csv"
    md_out = tmp_path / "v.md"
    code = main(
        [
            "sec-report",
            "--input",
            str(trivy_json),
            "--csv",
            str(csv_out),
            "--markdown",
            str(md_out),
        ]
    )

    assert code == 0
    assert csv_out.is_file()
    assert md_out.is_file()
