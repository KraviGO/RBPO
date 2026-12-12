"""Summarize a DAST run directory (reports/dast) into summary.md for the findings register.

Reads the two ZAP traditional-json reports, the requestor warnings from zap.log, the
session checks, the manual checks and the metadata files written by run_dast.sh.
"""
import json
import re
import sys
from pathlib import Path

PASSES = ("anonymous", "authenticated")
RISK = {"0": "Info", "1": "Low", "2": "Medium", "3": "High"}
CONFIDENCE = {"0": "False positive", "1": "Low", "2": "Medium", "3": "High", "4": "Confirmed"}


def read(path: Path, default: str = "—") -> str:
    return path.read_text(encoding="utf-8").strip() if path.exists() else default


def alerts_of(report: Path) -> tuple[str, dict]:
    if not report.exists():
        return "report missing", {}
    data = json.loads(report.read_text(encoding="utf-8"))
    found = {}
    for site in data.get("site", []):
        for alert in site.get("alerts", []):
            key = (alert.get("pluginid", "?"), alert.get("alertRef", alert.get("pluginid", "?")))
            entry = found.setdefault(key, {
                "name": alert.get("name") or alert.get("alert"), "risk": RISK.get(alert.get("riskcode"), "?"),
                "confidence": CONFIDENCE.get(alert.get("confidence"), "?"), "cwe": alert.get("cweid", ""),
                "count": 0, "uris": [],
            })
            instances = alert.get("instances", [])
            entry["count"] += int(alert.get("count", len(instances)) or len(instances))
            for instance in instances:
                uri = f"{instance.get('method', '')} {instance.get('uri', '')}".strip()
                if uri not in entry["uris"]:
                    entry["uris"].append(uri)
    return data.get("@version", "?"), found


def requestor_lines(log: Path) -> list[str]:
    if not log.exists():
        return ["zap.log missing"]
    pattern = re.compile(r"(requestor|unexpected|response code|warn|error)", re.IGNORECASE)
    return [line.strip() for line in log.read_text(encoding="utf-8", errors="replace").splitlines()
            if pattern.search(line)][:40]


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "reports/dast")
    versions, results = {}, {}
    for name in PASSES:
        versions[name], results[name] = alerts_of(out / name / "zap-report.json")

    lines = [
        "# DAST run summary", "",
        "| Field | Value |", "| --- | --- |",
        f"| Checked commit | `{read(out / 'meta/checked_commit.txt')}` |",
        f"| Working tree | {'**dirty**, see meta/dirty.txt' if (out / 'meta/dirty.txt').exists() else 'clean'} |",
        f"| ZAP version (report) | anonymous {versions['anonymous']}, authenticated {versions['authenticated']} |",
        f"| ZAP image | `{read(out / 'meta/zap-image.txt')}` |",
        f"| Plans SHA-256 | {read(out / 'meta/plans.sha256').replace(chr(10), '<br>')} |",
        f"| Stand images (service, image ID, tag) | {read(out / 'meta/images.txt').replace(chr(10), '<br>')} |",
        f"| Test objects | `{read(out / 'target.json').replace(chr(10), ' ')}` |",
        f"| Session check (authenticated pass) | `{read(out / 'authenticated/session-check.json').replace(chr(10), ' ')}` |",
        "",
        "## ZAP alerts by rule", "",
        "| Plugin | Alert | Risk | Confidence | CWE | Anonymous | Authenticated | Example locations |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    order = {"High": 0, "Medium": 1, "Low": 2, "Info": 3}

    def entry_of(key):
        return results["anonymous"].get(key) or results["authenticated"][key]

    keys = sorted(set(results["anonymous"]) | set(results["authenticated"]),
                  key=lambda key: (order.get(entry_of(key)["risk"], 4), key))
    for key in keys:
        entry = entry_of(key)
        uris = results["anonymous"].get(key, {}).get("uris", []) + results["authenticated"].get(key, {}).get("uris", [])
        examples = "<br>".join(list(dict.fromkeys(uris))[:3])
        lines.append(f"| {key[1]} | {entry['name']} | {entry['risk']} | {entry['confidence']} | {entry['cwe']} | "
                     f"{results['anonymous'].get(key, {}).get('count', 0)} | "
                     f"{results['authenticated'].get(key, {}).get('count', 0)} | {examples} |")
    if not keys:
        lines.append("| — | No alerts in either report | | | | 0 | 0 | |")

    for name in PASSES:
        lines += ["", f"## Requestor and warnings, {name} pass", "", "```text",
                  *requestor_lines(out / name / "zap.log"), "```"]

    manual = out / "manual/manual-checks.md"
    lines += ["", "## Manual checks", "", read(manual, "manual checks were not run")]
    failures = out / "meta/failures.txt"
    if failures.exists():
        lines += ["", f"**Run status:** {read(failures)}"]
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Summary written to {out / 'summary.md'}: {len(keys)} distinct alert rules")
    return 0


if __name__ == "__main__":
    sys.exit(main())
