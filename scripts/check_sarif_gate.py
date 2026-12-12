"""Fail-closed local SARIF inspection gate for CodeQL findings."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BlockingFinding:
    """Normalized high-severity or error SARIF finding."""

    sarif_file: str
    rule_id: str
    level: str
    security_severity: float | None
    location: str
    line: int | None
    message: str


def discover_sarif_files(paths: list[Path]) -> list[Path]:
    """Resolve explicit .sarif files and recursively discover *.sarif inside directories."""
    found: set[Path] = set()
    for target in paths:
        if target.is_file() and target.suffix == ".sarif":
            found.add(target.resolve())
        elif target.is_dir():
            for match in target.rglob("*.sarif"):
                if match.is_file():
                    found.add(match.resolve())
    return sorted(found)


@dataclass(frozen=True)
class _RuleCatalog:
    by_id: dict[str, dict[str, object]]
    driver_rules: list[dict[str, object]]
    extension_rules: list[list[dict[str, object]]]


def _index_rules(run_obj: dict[str, object]) -> _RuleCatalog:
    tool_raw = run_obj.get("tool")
    if not isinstance(tool_raw, dict):
        return _RuleCatalog(by_id={}, driver_rules=[], extension_rules=[])

    indexed: dict[str, dict[str, object]] = {}
    driver_rules: list[dict[str, object]] = []
    driver = tool_raw.get("driver")
    if isinstance(driver, dict):
        raw_driver_rules = driver.get("rules")
        if isinstance(raw_driver_rules, list):
            for rule in raw_driver_rules:
                if isinstance(rule, dict):
                    driver_rules.append(rule)
                    rule_id = rule.get("id")
                    if isinstance(rule_id, str) and rule_id:
                        indexed[rule_id] = rule

    extension_rules: list[list[dict[str, object]]] = []
    extensions = tool_raw.get("extensions")
    if isinstance(extensions, list):
        for ext in extensions:
            ext_list: list[dict[str, object]] = []
            if isinstance(ext, dict):
                raw_ext_rules = ext.get("rules")
                if isinstance(raw_ext_rules, list):
                    for rule in raw_ext_rules:
                        if isinstance(rule, dict):
                            ext_list.append(rule)
                            rule_id = rule.get("id")
                            if isinstance(rule_id, str) and rule_id:
                                indexed[rule_id] = rule
            extension_rules.append(ext_list)
    return _RuleCatalog(by_id=indexed, driver_rules=driver_rules, extension_rules=extension_rules)


def _resolve_rule_meta(
    result: dict[str, object],
    catalog: _RuleCatalog,
) -> tuple[str, dict[str, object]]:
    raw_rule_id = result.get("ruleId")
    rule_ref = result.get("rule")
    if (not isinstance(raw_rule_id, str) or not raw_rule_id) and isinstance(rule_ref, dict):
        ref_id = rule_ref.get("id")
        if isinstance(ref_id, str) and ref_id:
            raw_rule_id = ref_id

    if isinstance(raw_rule_id, str) and raw_rule_id and raw_rule_id in catalog.by_id:
        return raw_rule_id, catalog.by_id[raw_rule_id]

    rule_meta: dict[str, object] = {}
    ref_index = rule_ref.get("index") if isinstance(rule_ref, dict) else None
    raw_rule_index = result.get("ruleIndex")
    if isinstance(ref_index, int) and not isinstance(ref_index, bool):
        tool_comp = rule_ref.get("toolComponent") if isinstance(rule_ref, dict) else None
        comp_index = tool_comp.get("index") if isinstance(tool_comp, dict) else None
        if isinstance(comp_index, int) and not isinstance(comp_index, bool):
            if 0 <= comp_index < len(catalog.extension_rules):
                ext_list = catalog.extension_rules[comp_index]
                if 0 <= ref_index < len(ext_list):
                    rule_meta = ext_list[ref_index]
            elif comp_index == -1 and 0 <= ref_index < len(catalog.driver_rules):
                rule_meta = catalog.driver_rules[ref_index]
        elif 0 <= ref_index < len(catalog.driver_rules):
            rule_meta = catalog.driver_rules[ref_index]
    elif (
        isinstance(raw_rule_index, int)
        and not isinstance(raw_rule_index, bool)
        and 0 <= raw_rule_index < len(catalog.driver_rules)
    ):
        rule_meta = catalog.driver_rules[raw_rule_index]

    resolved_id = (
        raw_rule_id
        if isinstance(raw_rule_id, str) and raw_rule_id
        else (
            str(rule_meta["id"])
            if isinstance(rule_meta.get("id"), str) and rule_meta["id"]
            else "<unknown>"
        )
    )
    return resolved_id, rule_meta


def _is_suppressed(result: dict[str, object]) -> bool:
    suppressions = result.get("suppressions")
    if not isinstance(suppressions, list) or not suppressions:
        return False
    return any(
        isinstance(entry, dict) and str(entry.get("status", "accepted")).lower() != "rejected"
        for entry in suppressions
    )


def _parse_security_severity(source: object) -> float | None:
    if not isinstance(source, dict):
        return None
    props = source.get("properties")
    if not isinstance(props, dict):
        return None
    raw_val = props.get("security-severity")
    if raw_val is None:
        return None
    try:
        return float(str(raw_val).strip())
    except (TypeError, ValueError):
        return None


def _extract_location(result: dict[str, object]) -> tuple[str, int | None]:
    locations = result.get("locations")
    if not isinstance(locations, list) or not locations:
        return "<unknown>", None
    first = locations[0]
    if not isinstance(first, dict):
        return "<unknown>", None
    phys = first.get("physicalLocation")
    if not isinstance(phys, dict):
        return "<unknown>", None
    artifact = phys.get("artifactLocation")
    uri = "<unknown>"
    if isinstance(artifact, dict) and isinstance(artifact.get("uri"), str):
        uri = str(artifact["uri"])
    region = phys.get("region")
    line: int | None = None
    if isinstance(region, dict) and isinstance(region.get("startLine"), int):
        line = int(region["startLine"])
    return uri, line


def scan_sarif_file(sarif_path: Path, *, min_severity: float) -> list[BlockingFinding]:
    """Return blocking findings (level=='error' or security-severity >= min_severity)."""
    raw = json.loads(sarif_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid SARIF document (expected JSON object): {sarif_path}")
    runs = raw.get("runs")
    if not isinstance(runs, list):
        raise ValueError(f"Invalid SARIF document (expected 'runs' list): {sarif_path}")

    findings: list[BlockingFinding] = []
    for run_obj in runs:
        if not isinstance(run_obj, dict):
            continue
        catalog = _index_rules(run_obj)
        results = run_obj.get("results")
        if not isinstance(results, list):
            continue
        for result in results:
            if not isinstance(result, dict):
                continue
            if _is_suppressed(result):
                continue

            rule_id, rule_meta = _resolve_rule_meta(result, catalog)

            level_raw = result.get("level")
            if not isinstance(level_raw, str) or not level_raw:
                default_cfg = rule_meta.get("defaultConfiguration")
                if isinstance(default_cfg, dict) and isinstance(default_cfg.get("level"), str):
                    level_raw = str(default_cfg["level"])
                else:
                    level_raw = "warning"
            level = level_raw.lower()

            severity = _parse_security_severity(result)
            if severity is None:
                severity = _parse_security_severity(rule_meta)

            is_blocking = level == "error" or (severity is not None and severity >= min_severity)
            if not is_blocking:
                continue

            uri, line = _extract_location(result)
            msg_obj = result.get("message")
            message = ""
            if isinstance(msg_obj, dict) and isinstance(msg_obj.get("text"), str):
                message = str(msg_obj["text"]).strip()

            findings.append(
                BlockingFinding(
                    sarif_file=sarif_path.name,
                    rule_id=rule_id,
                    level=level,
                    security_severity=severity,
                    location=uri,
                    line=line,
                    message=message,
                )
            )
    return findings


def evaluate_sarif_paths(
    paths: list[Path],
    *,
    min_severity: float = 7.0,
) -> tuple[list[Path], list[BlockingFinding]]:
    """Scan all discovered SARIF files and return (files_scanned, blocking_findings)."""
    sarif_files = discover_sarif_files(paths)
    if not sarif_files:
        raise FileNotFoundError(
            f"No .sarif files found under {[str(p) for p in paths]}"
        )
    all_findings: list[BlockingFinding] = []
    for sarif_file in sarif_files:
        all_findings.extend(scan_sarif_file(sarif_file, min_severity=min_severity))
    return sarif_files, all_findings


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for local SARIF gate."""
    parser = argparse.ArgumentParser(description="Fail closed on CodeQL error/high SARIF results.")
    parser.add_argument("paths", nargs="+", type=Path, help="SARIF file(s) or directory")
    parser.add_argument(
        "--min-severity",
        type=float,
        default=7.0,
        help="Minimum security-severity threshold that triggers failure (default: 7.0)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Inspect SARIF output files and fail closed on any error or high-severity finding."""
    args = parse_args(argv)
    try:
        scanned, findings = evaluate_sarif_paths(args.paths, min_severity=args.min_severity)
    except (FileNotFoundError, ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"SARIF gate error: {exc}", file=sys.stderr)
        return 1

    print(f"Scanned {len(scanned)} SARIF file(s): {[p.name for p in scanned]}")
    if findings:
        print(
            f"SARIF gate failed: {len(findings)} blocking finding(s) detected:",
            file=sys.stderr,
        )
        for item in findings:
            loc = f"{item.location}:{item.line}" if item.line is not None else item.location
            sev = f"{item.security_severity:.1f}" if item.security_severity is not None else "n/a"
            print(
                f"  - [{item.sarif_file}] {loc} rule={item.rule_id} "
                f"level={item.level} security-severity={sev} :: {item.message}",
                file=sys.stderr,
            )
        return 1

    print("SARIF gate passed: 0 error or high-severity findings.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
