#!/usr/bin/env python3
"""Reusable ADR-0029 authoring migration CLI for Color-Agnostic Material Profiles.

Groups per-color `*.xml.fdm_material` files under their canonical
`(brand, material, diameter)` `<abstract_color>true</abstract_color>` profile,
detects genuine Pigment Splits (any difference in `<properties>` or `<settings>`),
folds exact duplicates into top-level `<color_swatches schema_version="1">`, and
verifies 100% legacy projection parity via `project_legacy_materials.py` and
global GUID uniqueness BEFORE deleting any duplicate XML.

Stdlib-only, deterministic, and idempotent.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence
from xml.sax.saxutils import escape

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import project_legacy_materials as projector  # noqa: E402

UM_NS = projector.UM_NS
CURA_NS = projector.CURA_NS
MATERIAL_SUFFIX = projector.MATERIAL_SUFFIX

ET.register_namespace("", UM_NS)
ET.register_namespace("cura", CURA_NS)


def _um(tag: str) -> str:
    return f"{{{UM_NS}}}{tag}"


def _norm_diameter(raw: str) -> str:
    val = float(raw.strip())
    return f"{val:.2f}"


def _canon_xml_element(el: ET.Element | None) -> Any:
    if el is None:
        return None
    return (
        el.tag,
        tuple(sorted(el.attrib.items())),
        (el.text or "").strip(),
        tuple(_canon_xml_element(child) for child in el),
    )


@dataclass(frozen=True)
class ParsedProfile:
    path: Path
    root: ET.Element
    brand: str
    material: str
    color: str
    color_code: str
    guid: str
    diameter: str
    abstract_color: bool
    swatches: tuple[projector.SwatchEntry, ...]
    properties_canon: Any
    settings_canon: Any

    @property
    def family_key(self) -> tuple[str, str, str]:
        return (self.brand, self.material, self.diameter)


@dataclass(frozen=True)
class MigrationPlanEntry:
    canonical: ParsedProfile
    foldable: tuple[ParsedProfile, ...]
    merged_swatches: tuple[projector.SwatchEntry, ...]
    added_swatches: tuple[projector.SwatchEntry, ...]


@dataclass(frozen=True)
class PigmentSplitEntry:
    profile: ParsedProfile
    reference_file: str
    diff_sections: tuple[str, ...]


@dataclass(frozen=True)
class MigrationPlan:
    target_dir: Path
    total_files: int
    migrations: tuple[MigrationPlanEntry, ...]
    pigment_splits: tuple[PigmentSplitEntry, ...]
    errors: tuple[str, ...]


def _parse_profile(path: Path) -> ParsedProfile:
    root = ET.parse(path).getroot()
    metadata = root.find(_um("metadata"))
    if metadata is None:
        raise ValueError(f"{path.name}: missing <metadata>")
    name_el = metadata.find(_um("name"))
    if name_el is None:
        raise ValueError(f"{path.name}: missing <metadata>/<name>")

    brand = (name_el.findtext(_um("brand")) or "").strip()
    material = (name_el.findtext(_um("material")) or "").strip()
    color = (name_el.findtext(_um("color")) or "").strip()
    guid = (metadata.findtext(_um("GUID")) or "").strip()
    color_code = (metadata.findtext(_um("color_code")) or "").strip()
    abstract_text = (metadata.findtext(_um("abstract_color")) or "").strip().lower()
    abstract_color = abstract_text == "true"

    props_el = root.find(_um("properties"))
    diam_raw = (props_el.findtext(_um("diameter")) or "").strip() if props_el is not None else ""
    if not diam_raw:
        raise ValueError(f"{path.name}: missing <properties>/<diameter>")
    diameter = _norm_diameter(diam_raw)

    swatches = tuple(projector._parse_swatches(root))

    return ParsedProfile(
        path=path,
        root=root,
        brand=brand,
        material=material,
        color=color,
        color_code=color_code,
        guid=guid,
        diameter=diameter,
        abstract_color=abstract_color,
        swatches=swatches,
        properties_canon=_canon_xml_element(props_el),
        settings_canon=_canon_xml_element(root.find(_um("settings"))),
    )


def _diff_sections(a: ParsedProfile, b: ParsedProfile) -> tuple[str, ...]:
    diffs: list[str] = []
    if a.properties_canon != b.properties_canon:
        diffs.append("properties")
    if a.settings_canon != b.settings_canon:
        diffs.append("settings")
    return tuple(diffs)


def analyze_directory(target_dir: Path) -> MigrationPlan:
    files = sorted(target_dir.glob(f"*{MATERIAL_SUFFIX}"), key=lambda p: p.name)
    errors: list[str] = []
    profiles: list[ParsedProfile] = []

    for f in files:
        try:
            profiles.append(_parse_profile(f))
        except Exception as exc:
            errors.append(f"{f.name}: {exc}")

    groups: dict[tuple[str, str, str], list[ParsedProfile]] = {}
    for prof in profiles:
        groups.setdefault(prof.family_key, []).append(prof)

    migrations: list[MigrationPlanEntry] = []
    pigment_splits: list[PigmentSplitEntry] = []

    for family_key in sorted(groups.keys()):
        members = sorted(groups[family_key], key=lambda p: p.path.name)
        abstracts = [m for m in members if m.abstract_color]
        concretes = [m for m in members if not m.abstract_color]

        if len(abstracts) > 1:
            names = ", ".join(a.path.name for a in abstracts)
            errors.append(
                f"Multiple <abstract_color>true</abstract_color> profiles for {family_key}: {names}"
            )
            continue

        if len(abstracts) == 1:
            canonical = abstracts[0]
            foldable: list[ParsedProfile] = []
            for cand in concretes:
                diffs = _diff_sections(canonical, cand)
                if diffs:
                    pigment_splits.append(
                        PigmentSplitEntry(
                            profile=cand,
                            reference_file=canonical.path.name,
                            diff_sections=diffs,
                        )
                    )
                else:
                    foldable.append(cand)

            if foldable:
                existing_by_guid = {sw.guid.lower(): sw for sw in canonical.swatches}
                merged = dict(existing_by_guid)
                added: list[projector.SwatchEntry] = []
                for cand in foldable:
                    sw = projector.SwatchEntry(
                        guid=cand.guid,
                        color_name=cand.color,
                        color_code=cand.color_code,
                    )
                    key = sw.guid.lower()
                    if key not in existing_by_guid:
                        added.append(sw)
                    merged[key] = sw
                merged_sorted = tuple(
                    sorted(merged.values(), key=lambda s: (s.color_name.lower(), s.guid.lower()))
                )
                added_sorted = tuple(
                    sorted(added, key=lambda s: (s.color_name.lower(), s.guid.lower()))
                )
                migrations.append(
                    MigrationPlanEntry(
                        canonical=canonical,
                        foldable=tuple(foldable),
                        merged_swatches=merged_sorted,
                        added_swatches=added_sorted,
                    )
                )
        elif len(concretes) > 1:
            # No abstract profile in this family; check if colors differ in properties/settings (standalone Pigment Splits)
            ref = concretes[0]
            any_diff = any(_diff_sections(ref, other) for other in concretes[1:])
            if any_diff:
                for idx, member in enumerate(concretes):
                    peer = concretes[1] if idx == 0 else ref
                    diffs = _diff_sections(peer, member)
                    if diffs:
                        pigment_splits.append(
                            PigmentSplitEntry(
                                profile=member,
                                reference_file=peer.path.name,
                                diff_sections=diffs,
                            )
                        )

    return MigrationPlan(
        target_dir=target_dir,
        total_files=len(files),
        migrations=tuple(migrations),
        pigment_splits=tuple(pigment_splits),
        errors=tuple(errors),
    )


def _render_color_swatches_block(
    swatches: Sequence[projector.SwatchEntry], indent: str = "    "
) -> str:
    lines = [f'{indent}<color_swatches schema_version="1">']
    for sw in swatches:
        guid_attr = escape(sw.guid, {'"': "&quot;"})
        name_attr = escape(sw.color_name, {'"': "&quot;"})
        code_attr = escape(sw.color_code, {'"': "&quot;"})
        lines.append(
            f'{indent}{indent}<swatch guid="{guid_attr}" '
            f'color_name="{name_attr}" color_code="{code_attr}"/>'
        )
    lines.append(f"{indent}</color_swatches>")
    return "\n".join(lines)


def _render_canonical_with_swatches(
    canonical: ParsedProfile, swatches: Sequence[projector.SwatchEntry]
) -> bytes:
    """Insert or replace top-level <color_swatches schema_version="1"> right after </properties>."""
    raw_text = canonical.path.read_text(encoding="utf-8")

    # Detect indentation of <properties> to match existing file style
    indent_match = re.search(r"^([ \t]*)</properties>", raw_text, flags=re.MULTILINE)
    indent = indent_match.group(1) if indent_match else "    "
    swatches_block = _render_color_swatches_block(swatches, indent=indent)

    # Remove any existing top-level <color_swatches ...>...</color_swatches> or self-closing block
    cleaned = re.sub(
        r"\n?[ \t]*<color_swatches\b[^>]*>.*?</color_swatches>",
        "",
        raw_text,
        count=1,
        flags=re.DOTALL,
    )
    cleaned = re.sub(
        r"\n?[ \t]*<color_swatches\b[^>]*/>",
        "",
        cleaned,
        count=1,
    )

    if indent_match is not None:
        updated, count = re.subn(
            r"(</properties>)",
            rf"\1\n{swatches_block}",
            cleaned,
            count=1,
        )
        if count == 1:
            # Sanity-check well-formed XML before returning
            ET.fromstring(updated)
            return updated.encode("utf-8")

    # Fallback: ElementTree serialization placing <color_swatches> right after <properties>
    root_copy = copy.deepcopy(canonical.root)
    old_sw = root_copy.find(_um("color_swatches"))
    if old_sw is not None:
        root_copy.remove(old_sw)
    sw_el = ET.Element(_um("color_swatches"), {"schema_version": "1"})
    for sw in swatches:
        ET.SubElement(
            sw_el,
            _um("swatch"),
            {"guid": sw.guid, "color_name": sw.color_name, "color_code": sw.color_code},
        )
    children = list(root_copy)
    insert_idx = len(children)
    for idx, child in enumerate(children):
        if child.tag == _um("properties"):
            insert_idx = idx + 1
            break
    root_copy.insert(insert_idx, sw_el)
    return projector._serialize_xml(root_copy)


def _verify_staged_migration_parity(
    plan: MigrationPlan,
    rendered_canonicals: dict[str, bytes],
) -> list[str]:
    """Stage post-migration files, verify unique GUIDs and 100% legacy projection parity."""
    errors: list[str] = []
    deleted_names = {f.path.name for m in plan.migrations for f in m.foldable}

    with tempfile.TemporaryDirectory(prefix="fdm_migrate_stage_") as tmp:
        tmp_path = Path(tmp)
        staged_dir = tmp_path / "staged"
        projected_dir = tmp_path / "projected"
        staged_dir.mkdir()

        for src in sorted(plan.target_dir.glob(f"*{MATERIAL_SUFFIX}"), key=lambda p: p.name):
            if src.name in deleted_names:
                continue
            dest = staged_dir / src.name
            if src.name in rendered_canonicals:
                dest.write_bytes(rendered_canonicals[src.name])
            else:
                shutil.copy2(src, dest)

        staged_files = sorted(staged_dir.glob(f"*{MATERIAL_SUFFIX}"), key=lambda p: p.name)
        guid_errors = projector.check_unique_guids(staged_files)
        if guid_errors:
            errors.extend(guid_errors)
            return errors

        canonical_staged = [staged_dir / m.canonical.path.name for m in plan.migrations]
        if not canonical_staged:
            return errors

        try:
            projected_files = projector.project_materials(canonical_staged, projected_dir)
        except Exception as exc:
            errors.append(f"Legacy projection failed: {exc}")
            return errors

        proj_guid_errors = projector.check_unique_guids(projected_files)
        if proj_guid_errors:
            errors.extend(f"projected output: {e}" for e in proj_guid_errors)
            return errors

        projected_by_guid: dict[str, tuple[Path, ET.Element]] = {}
        for pf in projected_files:
            pr = ET.parse(pf).getroot()
            pg = (pr.findtext(f"{_um('metadata')}/{_um('GUID')}") or "").strip().lower()
            projected_by_guid[pg] = (pf, pr)

        for mig in plan.migrations:
            # Verify canonical abstract stub
            stub_entry = projected_by_guid.get(mig.canonical.guid.lower())
            if stub_entry is None:
                errors.append(
                    f"Projection parity failure: missing abstract stub for {mig.canonical.path.name} "
                    f"(guid={mig.canonical.guid})"
                )
            else:
                _, stub_root = stub_entry
                if stub_root.attrib.get("version") != "1.3":
                    errors.append(
                        f"Projection parity failure: stub {mig.canonical.path.name} version != 1.3"
                    )
                if stub_root.find(_um("color_swatches")) is not None:
                    errors.append(
                        f"Projection parity failure: stub {mig.canonical.path.name} still has <color_swatches>"
                    )
                if _canon_xml_element(stub_root.find(_um("properties"))) != mig.canonical.properties_canon:
                    errors.append(
                        f"Projection parity failure: stub {mig.canonical.path.name} <properties> mismatch"
                    )
                if _canon_xml_element(stub_root.find(_um("settings"))) != mig.canonical.settings_canon:
                    errors.append(
                        f"Projection parity failure: stub {mig.canonical.path.name} <settings> mismatch"
                    )

            # Verify every duplicate per-color XML scheduled for deletion
            for cand in mig.foldable:
                entry = projected_by_guid.get(cand.guid.lower())
                if entry is None:
                    errors.append(
                        f"Projection parity failure: missing projected profile for {cand.path.name} "
                        f"(guid={cand.guid})"
                    )
                    continue
                _, pr = entry
                if pr.attrib.get("version") != "1.3":
                    errors.append(f"Projection parity failure: {cand.path.name} projected version != 1.3")
                if pr.find(_um("color_swatches")) is not None:
                    errors.append(
                        f"Projection parity failure: {cand.path.name} projected XML has <color_swatches>"
                    )
                if pr.find(f"{_um('metadata')}/{_um('abstract_color')}") is not None:
                    errors.append(
                        f"Projection parity failure: {cand.path.name} projected XML has <abstract_color>"
                    )
                proj_brand = (pr.findtext(f"{_um('metadata')}/{_um('name')}/{_um('brand')}") or "").strip()
                proj_mat = (pr.findtext(f"{_um('metadata')}/{_um('name')}/{_um('material')}") or "").strip()
                proj_color = (pr.findtext(f"{_um('metadata')}/{_um('name')}/{_um('color')}") or "").strip()
                proj_code = (pr.findtext(f"{_um('metadata')}/{_um('color_code')}") or "").strip()
                if proj_brand != cand.brand:
                    errors.append(
                        f"Projection parity failure: {cand.path.name} brand {proj_brand!r} != {cand.brand!r}"
                    )
                if proj_mat != cand.material:
                    errors.append(
                        f"Projection parity failure: {cand.path.name} material {proj_mat!r} != {cand.material!r}"
                    )
                if proj_color != cand.color:
                    errors.append(
                        f"Projection parity failure: {cand.path.name} color {proj_color!r} != {cand.color!r}"
                    )
                if proj_code.lower() != cand.color_code.lower():
                    errors.append(
                        f"Projection parity failure: {cand.path.name} color_code {proj_code!r} != {cand.color_code!r}"
                    )
                if _canon_xml_element(pr.find(_um("properties"))) != cand.properties_canon:
                    errors.append(
                        f"Projection parity failure: {cand.path.name} <properties> mismatch"
                    )
                if _canon_xml_element(pr.find(_um("settings"))) != cand.settings_canon:
                    errors.append(
                        f"Projection parity failure: {cand.path.name} <settings> mismatch"
                    )

    return errors


def apply_migration(plan: MigrationPlan) -> tuple[bool, bool, list[str]]:
    """Apply migration with mandatory pre-deletion projection parity & unique-GUID gate.

    Returns (applied, verified, errors).
    """
    if plan.errors:
        return False, False, list(plan.errors)

    if not plan.migrations:
        # Idempotent no-op: still verify global GUID uniqueness on disk
        existing_files = sorted(plan.target_dir.glob(f"*{MATERIAL_SUFFIX}"), key=lambda p: p.name)
        guid_errors = projector.check_unique_guids(existing_files)
        return False, not guid_errors, guid_errors

    rendered_canonicals: dict[str, bytes] = {}
    for mig in plan.migrations:
        rendered_canonicals[mig.canonical.path.name] = _render_canonical_with_swatches(
            mig.canonical, mig.merged_swatches
        )

    parity_errors = _verify_staged_migration_parity(plan, rendered_canonicals)
    if parity_errors:
        return False, False, parity_errors

    # Parity and GUID uniqueness passed — commit canonical updates and delete verified duplicates
    for mig in plan.migrations:
        mig.canonical.path.write_bytes(rendered_canonicals[mig.canonical.path.name])
    for mig in plan.migrations:
        for cand in mig.foldable:
            cand.path.unlink()

    final_files = sorted(plan.target_dir.glob(f"*{MATERIAL_SUFFIX}"), key=lambda p: p.name)
    final_guid_errors = projector.check_unique_guids(final_files)
    return True, not final_guid_errors, final_guid_errors


def verify_directory(plan: MigrationPlan) -> tuple[bool, list[str]]:
    """Verify target_dir has zero unmigrated exact duplicates, unique GUIDs, and valid projection."""
    errors: list[str] = []

    for mig in plan.migrations:
        folded = ", ".join(f.path.name for f in mig.foldable)
        errors.append(
            f"Unmigrated exact-duplicate per-color XML(s) for {mig.canonical.path.name}: {folded}"
        )

    all_files = sorted(plan.target_dir.glob(f"*{MATERIAL_SUFFIX}"), key=lambda p: p.name)
    guid_errors = projector.check_unique_guids(all_files)
    errors.extend(guid_errors)

    if not errors and not plan.errors:
        swatch_files: list[Path] = []
        for f in all_files:
            root = ET.parse(f).getroot()
            if root.find(_um("color_swatches")) is not None:
                swatch_files.append(f)
        if swatch_files:
            with tempfile.TemporaryDirectory(prefix="fdm_verify_proj_") as tmp:
                try:
                    projected = projector.project_materials(swatch_files, Path(tmp))
                    proj_errors = projector.check_unique_guids(projected)
                    errors.extend(f"projected output: {e}" for e in proj_errors)
                except Exception as exc:
                    errors.append(f"Legacy projection failed during verify-only: {exc}")

    return (not errors and not plan.errors), errors


def _plan_to_dict(
    plan: MigrationPlan,
    *,
    mode: str,
    applied: bool,
    verified: bool,
    extra_errors: Sequence[str] = (),
) -> dict[str, Any]:
    all_errors = [*plan.errors, *extra_errors]
    return {
        "target_dir": str(plan.target_dir),
        "mode": mode,
        "applied": applied,
        "verified": verified,
        "total_files": plan.total_files,
        "migrations": [
            {
                "canonical_file": m.canonical.path.name,
                "canonical_guid": m.canonical.guid,
                "brand": m.canonical.brand,
                "material": m.canonical.material,
                "diameter": m.canonical.diameter,
                "folded_files": [f.path.name for f in m.foldable],
                "added_swatches": [
                    {
                        "guid": sw.guid,
                        "color_name": sw.color_name,
                        "color_code": sw.color_code,
                    }
                    for sw in m.added_swatches
                ],
                "total_swatches_after": len(m.merged_swatches),
            }
            for m in plan.migrations
        ],
        "pigment_splits": [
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
            for ps in plan.pigment_splits
        ],
        "errors": all_errors,
    }


def _format_human_report(report: dict[str, Any]) -> str:
    lines = [
        f"ADR-0029 Material Migration ({report['mode']}): {report['target_dir']}",
        f"  Total XML files scanned : {report['total_files']}",
        f"  Canonical migrations    : {len(report['migrations'])}",
        f"  Pigment Splits preserved: {len(report['pigment_splits'])}",
        f"  Applied                 : {report['applied']}",
        f"  Verified                : {report['verified']}",
    ]
    for m in report["migrations"]:
        lines.append(
            f"  [MIGRATE] {m['canonical_file']} ({m['brand']} {m['material']} {m['diameter']}mm): "
            f"fold {len(m['folded_files'])} file(s) -> {m['total_swatches_after']} swatch(es)"
        )
    for ps in report["pigment_splits"]:
        diffs = ", ".join(ps["diff_sections"])
        lines.append(
            f"  [PIGMENT SPLIT] {ps['file']} ({ps['brand']} {ps['material']} {ps['color']} "
            f"{ps['diameter']}mm) differs in [{diffs}] vs {ps['reference_file']} — preserved"
        )
    for err in report["errors"]:
        lines.append(f"  [ERROR] {err}")
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="ADR-0029 reusable color_swatches authoring migration CLI"
    )
    parser.add_argument(
        "target_dir",
        type=Path,
        help="Target directory containing *.xml.fdm_material files.",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Analyze and report planned migrations and Pigment Splits without modifying files (default).",
    )
    mode_group.add_argument(
        "--verify-only",
        action="store_true",
        help="Verify directory has no unmigrated exact duplicates and passes GUID + projection checks.",
    )
    mode_group.add_argument(
        "--apply",
        action="store_true",
        help="Fold exact duplicates into <color_swatches>, verify 100%% legacy projection parity, then delete duplicates.",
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

    target_dir: Path = args.target_dir
    if not target_dir.is_dir():
        print(f"error: target directory does not exist: {target_dir}", file=sys.stderr)
        return 2

    if args.apply:
        mode = "apply"
    elif args.verify_only:
        mode = "verify-only"
    else:
        mode = "dry-run"

    plan = analyze_directory(target_dir)
    applied = False
    verified = False
    extra_errors: list[str] = []

    if mode == "apply":
        applied, verified, extra_errors = apply_migration(plan)
        # Avoid duplicating plan.errors in report["errors"]
        if plan.errors and extra_errors == list(plan.errors):
            extra_errors = []
    elif mode == "verify-only":
        verified, extra_errors = verify_directory(plan)
    else:
        verified = not plan.errors

    report = _plan_to_dict(
        plan, mode=mode, applied=applied, verified=verified, extra_errors=extra_errors
    )

    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(_format_human_report(report))

    return 1 if report["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
