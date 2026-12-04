#!/usr/bin/env python3
"""Strictly read-only ADR-0029 printer material migration & A/B rollback audit script.

Inspects `--rootfs-dir` (default `/usr/share/fdm_materials`), `--var-lib-dir`
(default `/var/lib/griffin/fdm_materials`), and optional `--legacy-rootfs-dir`
(simulating `12.0.0 -> 11.3.0` A/B rollback) without ever modifying or deleting
any files (ADR-0029 Q3 non-destructive invariant).

Reports:
  - Canonical profiles & indexed `<color_swatches>` swatch GUIDs
  - Shadowed legacy `/var/lib` built-in files (preserved non-destructively)
  - Active Pigment Splits (standalone non-abstract profiles with distinct physics)
  - Custom / 3rd-party `/var/lib` profiles preserved
  - Global GUID collision checks
  - `11.3.0 <-> 12.0.0` A/B rollback readiness (exit 0 if healthy, 1 on failure)

Stdlib-only, deterministic, strictly read-only.
"""

from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Sequence

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import migrate_materials_to_color_swatches as migrator  # noqa: E402
import project_legacy_materials as projector  # noqa: E402

UM_NS = projector.UM_NS
MATERIAL_SUFFIX = projector.MATERIAL_SUFFIX


def _um(tag: str) -> str:
    return f"{{{UM_NS}}}{tag}"


def _scan_dir_profiles(directory: Path) -> tuple[list[migrator.ParsedProfile], list[str]]:
    profiles: list[migrator.ParsedProfile] = []
    errors: list[str] = []
    if not directory.is_dir():
        return profiles, errors
    for xml_file in sorted(directory.glob(f"*{MATERIAL_SUFFIX}"), key=lambda p: p.name):
        try:
            profiles.append(migrator._parse_profile(xml_file))
        except Exception as exc:
            errors.append(f"{directory.name}/{xml_file.name}: {exc}")
    return profiles, errors


def audit_printer_migration(
    rootfs_dir: Path,
    var_lib_dir: Path,
    legacy_rootfs_dir: Path | None = None,
) -> dict[str, Any]:
    parse_errors: list[str] = []
    guid_collisions: list[str] = []
    rollback_errors: list[str] = []

    rootfs_files = sorted(rootfs_dir.glob(f"*{MATERIAL_SUFFIX}"), key=lambda p: p.name)
    rootfs_profiles, rootfs_parse_errs = _scan_dir_profiles(rootfs_dir)
    parse_errors.extend(rootfs_parse_errs)

    if not rootfs_parse_errs:
        guid_collisions.extend(projector.check_unique_guids(rootfs_files))

    # Build 12.0.0 2-index model: canonical_by_guid > swatch_alias_index
    canonical_by_guid: dict[str, migrator.ParsedProfile] = {}
    swatch_alias_index: dict[str, dict[str, str]] = {}

    for prof in rootfs_profiles:
        g = prof.guid.lower()
        canonical_by_guid[g] = prof
        for sw in prof.swatches:
            sg = sw.guid.lower()
            swatch_alias_index[sg] = {
                "canonical_guid": prof.guid,
                "canonical_file": prof.path.name,
                "color_name": sw.color_name,
                "color_code": sw.color_code,
            }

    # Detect active Pigment Splits in rootfs using migrator's family analyzer
    rootfs_plan = migrator.analyze_directory(rootfs_dir)
    active_pigment_splits = [
        {
            "file": ps.profile.path.name,
            "guid": ps.profile.guid,
            "brand": ps.profile.brand,
            "material": ps.profile.material,
            "color": ps.profile.color,
            "diameter": ps.profile.diameter,
            "reference_file": ps.reference_file,
            "diff_sections": list(ps.diff_sections),
        }
        for ps in rootfs_plan.pigment_splits
    ]

    # Strictly read-only scan of persistent /var/lib overlay
    var_lib_exists = var_lib_dir.is_dir()
    var_lib_profiles, var_lib_parse_errs = _scan_dir_profiles(var_lib_dir)
    parse_errors.extend(var_lib_parse_errs)

    shadowed_var_lib_files: list[dict[str, Any]] = []
    custom_var_lib_profiles: list[dict[str, Any]] = []
    custom_seen_guids: dict[str, str] = {}

    for prof in var_lib_profiles:
        g = prof.guid.lower()
        if g in canonical_by_guid:
            shadowed_var_lib_files.append(
                {
                    "file": prof.path.name,
                    "guid": prof.guid,
                    "shadowed_by": "canonical_by_guid",
                    "rootfs_file": canonical_by_guid[g].path.name,
                    "preserved_on_disk": True,
                }
            )
        elif g in swatch_alias_index:
            shadowed_var_lib_files.append(
                {
                    "file": prof.path.name,
                    "guid": prof.guid,
                    "shadowed_by": "swatch_alias_index",
                    "rootfs_file": swatch_alias_index[g]["canonical_file"],
                    "preserved_on_disk": True,
                }
            )
        else:
            if g in custom_seen_guids:
                guid_collisions.append(
                    f"Duplicate custom /var/lib GUID '{g}': {prof.path.name} collides with {custom_seen_guids[g]}"
                )
            else:
                custom_seen_guids[g] = prof.path.name
            custom_var_lib_profiles.append(
                {
                    "file": prof.path.name,
                    "guid": prof.guid,
                    "brand": prof.brand,
                    "material": prof.material,
                    "color": prof.color,
                    "diameter": prof.diameter,
                }
            )

    rollback_simulated = legacy_rootfs_dir is not None
    if legacy_rootfs_dir is not None:
        if not legacy_rootfs_dir.is_dir():
            rollback_errors.append(f"Legacy rootfs directory does not exist: {legacy_rootfs_dir}")
        else:
            legacy_files = sorted(
                legacy_rootfs_dir.glob(f"*{MATERIAL_SUFFIX}"), key=lambda p: p.name
            )
            legacy_profiles, legacy_parse_errs = _scan_dir_profiles(legacy_rootfs_dir)
            parse_errors.extend(legacy_parse_errs)
            if not legacy_parse_errs:
                for err in projector.check_unique_guids(legacy_files):
                    rollback_errors.append(f"legacy rootfs: {err}")

            # 11.3.0 single-index DB: legacy rootfs first, then /var/lib overlay
            legacy_db: dict[str, migrator.ParsedProfile] = {}
            for prof in [*legacy_profiles, *var_lib_profiles]:
                g = prof.guid.lower()
                if g not in legacy_db:
                    legacy_db[g] = prof

            # 1. Every 12.0.0 swatch GUID must resolve in 11.3.0 with matching color_name
            for sw_guid, sw_info in sorted(swatch_alias_index.items()):
                if sw_guid not in legacy_db:
                    rollback_errors.append(
                        f"12.0.0 -> 11.3.0 rollback break: swatch GUID '{sw_guid}' "
                        f"({sw_info['color_name']} from {sw_info['canonical_file']}) missing in legacy rootfs"
                    )
                else:
                    leg_prof = legacy_db[sw_guid]
                    if leg_prof.color != sw_info["color_name"]:
                        rollback_errors.append(
                            f"12.0.0 -> 11.3.0 rollback color mismatch for GUID '{sw_guid}': "
                            f"12.0.0={sw_info['color_name']!r} vs 11.3.0={leg_prof.color!r}"
                        )

            # 2. Every 12.0.0 canonical profile (including Pigment Splits) must resolve in 11.3.0
            for can_guid, can_prof in sorted(canonical_by_guid.items()):
                if can_guid not in legacy_db:
                    rollback_errors.append(
                        f"12.0.0 -> 11.3.0 rollback break: canonical profile '{can_prof.path.name}' "
                        f"(guid='{can_guid}') missing in legacy rootfs"
                    )

            # 3. Forward upgrade check: every 11.3.0 rootfs GUID must resolve in 12.0.0
            for leg_prof in legacy_profiles:
                lg = leg_prof.guid.lower()
                if lg not in canonical_by_guid and lg not in swatch_alias_index:
                    rollback_errors.append(
                        f"11.3.0 -> 12.0.0 upgrade coverage gap: legacy profile '{leg_prof.path.name}' "
                        f"(guid='{lg}') not indexed in 12.0.0 rootfs"
                    )

            # 4. Every custom /var/lib profile must be present in both 11.3.0 and 12.0.0
            for cust in custom_var_lib_profiles:
                cg = cust["guid"].lower()
                if cg not in legacy_db:
                    rollback_errors.append(
                        f"Custom /var/lib profile '{cust['file']}' (guid='{cg}') missing in 11.3.0 rollback"
                    )

    rollback_ready = not rollback_errors and not guid_collisions and not parse_errors
    healthy = rollback_ready

    return {
        "read_only": True,
        "healthy": healthy,
        "rootfs_dir": str(rootfs_dir),
        "var_lib_dir": str(var_lib_dir),
        "var_lib_exists": var_lib_exists,
        "legacy_rootfs_dir": str(legacy_rootfs_dir) if legacy_rootfs_dir is not None else None,
        "rollback_simulated": rollback_simulated,
        "rollback_ready": rollback_ready,
        "canonical_profile_count": len(rootfs_profiles),
        "swatch_carrying_profile_count": sum(1 for p in rootfs_profiles if p.swatches),
        "indexed_swatch_guid_count": len(swatch_alias_index),
        "indexed_swatch_guids": sorted(swatch_alias_index.keys()),
        "shadowed_var_lib_count": len(shadowed_var_lib_files),
        "shadowed_var_lib_files": shadowed_var_lib_files,
        "custom_var_lib_count": len(custom_var_lib_profiles),
        "custom_var_lib_profiles": custom_var_lib_profiles,
        "active_pigment_split_count": len(active_pigment_splits),
        "active_pigment_splits": active_pigment_splits,
        "guid_collisions": guid_collisions,
        "parse_errors": parse_errors,
        "rollback_errors": rollback_errors,
    }


def _format_human_report(report: dict[str, Any]) -> str:
    status = "HEALTHY" if report["healthy"] else "UNHEALTHY"
    lines = [
        f"ADR-0029 Printer Material Migration Audit [{status}] (read-only)",
        f"  Rootfs dir                 : {report['rootfs_dir']}",
        f"  Var-lib dir                : {report['var_lib_dir']} (exists={report['var_lib_exists']})",
        f"  Canonical profiles         : {report['canonical_profile_count']} "
        f"({report['swatch_carrying_profile_count']} with <color_swatches>)",
        f"  Indexed swatch GUIDs       : {report['indexed_swatch_guid_count']}",
        f"  Shadowed /var/lib files    : {report['shadowed_var_lib_count']} (preserved non-destructively)",
        f"  Custom /var/lib profiles   : {report['custom_var_lib_count']} (preserved)",
        f"  Active Pigment Splits      : {report['active_pigment_split_count']}",
        f"  A/B Rollback simulated     : {report['rollback_simulated']}",
        f"  A/B Rollback ready         : {report['rollback_ready']}",
    ]
    for err in report["guid_collisions"]:
        lines.append(f"  [GUID COLLISION] {err}")
    for err in report["parse_errors"]:
        lines.append(f"  [PARSE ERROR] {err}")
    for err in report["rollback_errors"]:
        lines.append(f"  [ROLLBACK ERROR] {err}")
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Strictly read-only ADR-0029 printer material migration & A/B rollback audit CLI"
    )
    parser.add_argument(
        "--rootfs-dir",
        type=Path,
        default=Path("/usr/share/fdm_materials"),
        help="Active rootfs built-in materials directory (default: /usr/share/fdm_materials).",
    )
    parser.add_argument(
        "--var-lib-dir",
        type=Path,
        default=Path("/var/lib/griffin/fdm_materials"),
        help="Persistent /var/lib overlay directory (default: /var/lib/griffin/fdm_materials).",
    )
    parser.add_argument(
        "--legacy-rootfs-dir",
        type=Path,
        default=None,
        help="Optional 11.3.0 legacy rootfs directory to simulate 12.0.0 <-> 11.3.0 A/B rollback.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON report to stdout.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if not args.rootfs_dir.is_dir():
        print(f"error: rootfs directory does not exist: {args.rootfs_dir}", file=sys.stderr)
        return 2

    report = audit_printer_migration(
        rootfs_dir=args.rootfs_dir,
        var_lib_dir=args.var_lib_dir,
        legacy_rootfs_dir=args.legacy_rootfs_dir,
    )

    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(_format_human_report(report))

    return 0 if report["healthy"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
