"""End-to-end CLI tests for ADR-0029 authoring migration and printer A/B rollback audit tools."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
MIGRATE_CLI = REPO_ROOT / "tools" / "migrate_materials_to_color_swatches.py"
AUDIT_CLI = REPO_ROOT / "tools" / "audit_printer_material_migration.py"
PROJECTOR_CLI = REPO_ROOT / "tools" / "project_legacy_materials.py"
COLOR_SWATCHES_XSD = REPO_ROOT / "schemas" / "color_swatches.v1.xsd"
UM_NS = "http://www.ultimaker.com/material"


def _run_cli(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _make_material_xml(
    *,
    brand: str = "Ultimaker",
    material: str = "Tough PLA",
    color: str = "Generic",
    label: str | None = None,
    guid: str,
    color_code: str = "#7f8c8d",
    abstract_color: bool = False,
    density: str = "1.24",
    diameter: str = "2.85",
    print_temp: str = "215",
    swatches: list[tuple[str, str, str]] | None = None,
) -> str:
    label_xml = f"            <label>{label}</label>\n" if label else ""
    abstract_xml = "        <abstract_color>true</abstract_color>\n" if abstract_color else ""
    swatches_xml = ""
    if swatches:
        lines = ['    <color_swatches schema_version="1">']
        for sw_guid, sw_name, sw_code in swatches:
            lines.append(
                f'        <swatch guid="{sw_guid}" color_name="{sw_name}" color_code="{sw_code}"/>'
            )
        lines.append("    </color_swatches>\n")
        swatches_xml = "\n".join(lines)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<fdmmaterial xmlns="http://www.ultimaker.com/material" '
        'xmlns:cura="http://www.ultimaker.com/cura" version="1.3">\n'
        "    <metadata>\n"
        "        <name>\n"
        f"            <brand>{brand}</brand>\n"
        f"            <material>{material}</material>\n"
        f"            <color>{color}</color>\n"
        f"{label_xml}"
        "        </name>\n"
        f"        <GUID>{guid}</GUID>\n"
        "        <version>17</version>\n"
        f"        <color_code>{color_code}</color_code>\n"
        f"{abstract_xml}"
        "    </metadata>\n"
        "    <properties>\n"
        f"        <density>{density}</density>\n"
        f"        <diameter>{diameter}</diameter>\n"
        "    </properties>\n"
        f"{swatches_xml}"
        "    <settings>\n"
        f'        <setting key="print temperature">{print_temp}</setting>\n'
        '        <setting key="heated bed temperature">60</setting>\n'
        "    </settings>\n"
        "</fdmmaterial>\n"
    )


def _seed_legacy_family_dir(target_dir: Path) -> dict[str, str]:
    """Create a realistic legacy directory with:
    - 1 canonical abstract profile (Tough PLA 2.85)
    - 2 exact-duplicate per-color XMLs (Black, White) -> foldable
    - 1 Pigment Split per-color XML (Yellow, different print temperature) -> preserved
    - 1 Pigment Split per-color XML (Glow, different density) -> preserved
    - 1 standalone unrelated profile (PVA) -> untouched
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    guids = {
        "abstract": "2c31d5ae-a75c-4be6-83bf-377341fc6d24",
        "black": "03f24266-0291-43c2-a6da-5211892a2699",
        "white": "3c875447-6a4b-4b28-9214-8364e3e36c94",
        "yellow_split": "bfdb0787-032d-4cf5-9975-964132bd641c",
        "glow_split": "6d71f4ad-29ab-4b50-8f65-22d99af294dd",
        "pva": "11111111-2222-4333-8444-555555555555",
    }

    (target_dir / "ultimaker_tough_pla.xml.fdm_material").write_text(
        _make_material_xml(
            guid=guids["abstract"],
            color="Generic",
            label="Any color Tough PLA",
            abstract_color=True,
        ),
        encoding="utf-8",
    )
    (target_dir / "ultimaker_tough_pla_black.xml.fdm_material").write_text(
        _make_material_xml(
            guid=guids["black"],
            color="Black",
            color_code="#1a1a1a",
        ),
        encoding="utf-8",
    )
    (target_dir / "ultimaker_tough_pla_white.xml.fdm_material").write_text(
        _make_material_xml(
            guid=guids["white"],
            color="White",
            color_code="#f5f5f5",
        ),
        encoding="utf-8",
    )
    # Pigment Split via differing <settings>
    (target_dir / "ultimaker_tough_pla_yellow.xml.fdm_material").write_text(
        _make_material_xml(
            guid=guids["yellow_split"],
            color="Yellow",
            color_code="#f8f32b",
            print_temp="225",
        ),
        encoding="utf-8",
    )
    # Pigment Split via differing <properties>
    (target_dir / "ultimaker_tough_pla_glow.xml.fdm_material").write_text(
        _make_material_xml(
            guid=guids["glow_split"],
            color="Glow",
            color_code="#00ff88",
            density="1.38",
        ),
        encoding="utf-8",
    )
    # Standalone profile with no abstract sibling
    (target_dir / "ultimaker_pva.xml.fdm_material").write_text(
        _make_material_xml(
            material="PVA",
            guid=guids["pva"],
            color="Natural",
            color_code="#e6e2d3",
            density="1.23",
        ),
        encoding="utf-8",
    )
    return guids


class TestMigrateMaterialsCliDryRun:
    """Slice 1: --dry-run analysis, grouping, Pigment Split detection, zero disk mutation."""

    def test_dry_run_json_reports_foldable_swatches_and_pigment_splits_without_mutating_disk(
        self, tmp_path: Path
    ) -> None:
        mat_dir = tmp_path / "materials"
        guids = _seed_legacy_family_dir(mat_dir)
        before_snapshot = {
            p.name: p.read_bytes() for p in sorted(mat_dir.glob("*.xml.fdm_material"))
        }

        res = _run_cli(MIGRATE_CLI, str(mat_dir), "--dry-run", "--json")
        assert res.returncode == 0, res.stderr

        report = json.loads(res.stdout)
        assert report["mode"] == "dry-run"
        assert report["applied"] is False

        # Exactly 1 canonical family to migrate with 2 foldable swatches (Black, White)
        assert len(report["migrations"]) == 1
        mig = report["migrations"][0]
        assert mig["canonical_file"] == "ultimaker_tough_pla.xml.fdm_material"
        assert mig["canonical_guid"] == guids["abstract"]
        assert sorted(mig["folded_files"]) == [
            "ultimaker_tough_pla_black.xml.fdm_material",
            "ultimaker_tough_pla_white.xml.fdm_material",
        ]
        folded_guids = {sw["guid"] for sw in mig["added_swatches"]}
        assert folded_guids == {guids["black"], guids["white"]}

        # Both Pigment Splits (settings diff and properties diff) detected and preserved
        splits_by_file = {ps["file"]: ps for ps in report["pigment_splits"]}
        assert set(splits_by_file.keys()) == {
            "ultimaker_tough_pla_yellow.xml.fdm_material",
            "ultimaker_tough_pla_glow.xml.fdm_material",
        }
        assert "settings" in splits_by_file["ultimaker_tough_pla_yellow.xml.fdm_material"]["diff_sections"]
        assert "properties" in splits_by_file["ultimaker_tough_pla_glow.xml.fdm_material"]["diff_sections"]

        # Zero files modified or deleted on disk
        after_snapshot = {
            p.name: p.read_bytes() for p in sorted(mat_dir.glob("*.xml.fdm_material"))
        }
        assert after_snapshot == before_snapshot


class TestMigrateMaterialsCliApplyAndIdempotency:
    """Slice 2: --apply folds duplicates, verifies projection parity + unique GUIDs, preserves Pigment Splits, and is idempotent."""

    def test_apply_folds_duplicates_preserves_pigment_splits_and_is_idempotent(
        self, tmp_path: Path
    ) -> None:
        mat_dir = tmp_path / "materials"
        guids = _seed_legacy_family_dir(mat_dir)

        res = _run_cli(MIGRATE_CLI, str(mat_dir), "--apply", "--json")
        assert res.returncode == 0, res.stderr
        report = json.loads(res.stdout)
        assert report["mode"] == "apply"
        assert report["applied"] is True
        assert report["verified"] is True
        assert report["errors"] == []

        # Exact duplicates deleted; canonical, Pigment Splits, and unrelated profile remain
        remaining = sorted(p.name for p in mat_dir.glob("*.xml.fdm_material"))
        assert remaining == [
            "ultimaker_pva.xml.fdm_material",
            "ultimaker_tough_pla.xml.fdm_material",
            "ultimaker_tough_pla_glow.xml.fdm_material",
            "ultimaker_tough_pla_yellow.xml.fdm_material",
        ]

        # Canonical profile has top-level <color_swatches schema_version="1"> with Black & White
        canon_path = mat_dir / "ultimaker_tough_pla.xml.fdm_material"
        root = ET.parse(canon_path).getroot()
        assert root.attrib["version"] == "1.3"
        assert root.find(f"{{{UM_NS}}}metadata/{{{UM_NS}}}color_swatches") is None
        swatches_el = root.find(f"{{{UM_NS}}}color_swatches")
        assert swatches_el is not None
        assert swatches_el.attrib.get("schema_version") == "1"
        swatches = [
            (sw.attrib["guid"], sw.attrib["color_name"], sw.attrib["color_code"])
            for sw in swatches_el.findall(f"{{{UM_NS}}}swatch")
        ]
        assert swatches == [
            (guids["black"], "Black", "#1a1a1a"),
            (guids["white"], "White", "#f5f5f5"),
        ]

        # Must validate against color_swatches.v1.xsd and --check-unique-guids
        xmllint = shutil.which("xmllint")
        assert xmllint is not None
        xsd_res = subprocess.run(
            [xmllint, "--noout", "--schema", str(COLOR_SWATCHES_XSD), str(canon_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert xsd_res.returncode == 0, xsd_res.stderr

        uniq_res = _run_cli(PROJECTOR_CLI, "--input", str(mat_dir), "--check-unique-guids")
        assert uniq_res.returncode == 0, uniq_res.stderr

        # Idempotency: second --apply is a 0-diff no-op
        snapshot_after_first = {
            p.name: p.read_bytes() for p in sorted(mat_dir.glob("*.xml.fdm_material"))
        }
        res2 = _run_cli(MIGRATE_CLI, str(mat_dir), "--apply", "--json")
        assert res2.returncode == 0, res2.stderr
        report2 = json.loads(res2.stdout)
        assert report2["migrations"] == []
        assert report2["applied"] is False
        assert report2["verified"] is True
        snapshot_after_second = {
            p.name: p.read_bytes() for p in sorted(mat_dir.glob("*.xml.fdm_material"))
        }
        assert snapshot_after_second == snapshot_after_first

    def test_apply_aborts_without_deleting_files_when_guid_collision_exists(
        self, tmp_path: Path
    ) -> None:
        mat_dir = tmp_path / "materials_collision"
        guids = _seed_legacy_family_dir(mat_dir)
        # Introduce a GUID collision between PVA and Black
        (mat_dir / "ultimaker_pva.xml.fdm_material").write_text(
            _make_material_xml(
                material="PVA",
                guid=guids["black"],
                color="Natural",
                color_code="#e6e2d3",
                density="1.23",
            ),
            encoding="utf-8",
        )
        before_snapshot = {
            p.name: p.read_bytes() for p in sorted(mat_dir.glob("*.xml.fdm_material"))
        }

        res = _run_cli(MIGRATE_CLI, str(mat_dir), "--apply", "--json")
        assert res.returncode == 1
        report = json.loads(res.stdout)
        assert report["applied"] is False
        assert any("Duplicate GUID" in err for err in report["errors"])

        # No files were modified or deleted on abort
        after_snapshot = {
            p.name: p.read_bytes() for p in sorted(mat_dir.glob("*.xml.fdm_material"))
        }
        assert after_snapshot == before_snapshot


class TestMigrateMaterialsCliVerifyOnly:
    """Slice 3: --verify-only catches unmigrated duplicates and passes on clean/real repos."""

    def test_verify_only_fails_when_unmigrated_duplicates_exist_and_passes_after_apply(
        self, tmp_path: Path
    ) -> None:
        mat_dir = tmp_path / "materials_verify"
        _seed_legacy_family_dir(mat_dir)

        res_before = _run_cli(MIGRATE_CLI, str(mat_dir), "--verify-only", "--json")
        assert res_before.returncode == 1
        rep_before = json.loads(res_before.stdout)
        assert rep_before["mode"] == "verify-only"
        assert rep_before["verified"] is False
        assert any("unmigrated" in err.lower() for err in rep_before["errors"])

        res_apply = _run_cli(MIGRATE_CLI, str(mat_dir), "--apply", "--json")
        assert res_apply.returncode == 0, res_apply.stderr

        res_after = _run_cli(MIGRATE_CLI, str(mat_dir), "--verify-only", "--json")
        assert res_after.returncode == 0, res_after.stderr
        rep_after = json.loads(res_after.stdout)
        assert rep_after["mode"] == "verify-only"
        assert rep_after["verified"] is True
        assert rep_after["errors"] == []

    def test_verify_only_passes_on_real_fdm_materials_repo_and_reports_petcf_pigment_splits(
        self,
    ) -> None:
        res = _run_cli(MIGRATE_CLI, str(REPO_ROOT), "--verify-only", "--json")
        assert res.returncode == 0, res.stderr
        report = json.loads(res.stdout)
        assert report["verified"] is True
        assert report["migrations"] == []
        assert report["errors"] == []
        split_files = {ps["file"] for ps in report["pigment_splits"]}
        assert "ultimaker_petcf_black.xml.fdm_material" in split_files
        assert "ultimaker_petcf_gray.xml.fdm_material" in split_files


def _seed_printer_dirs(
    tmp_path: Path,
) -> tuple[Path, Path, Path, dict[str, str]]:
    """Create simulated 12.0.0 rootfs, 11.3.0 legacy rootfs, and persistent /var/lib overlay."""
    rootfs_12 = tmp_path / "rootfs_12_0_0"
    rootfs_11 = tmp_path / "rootfs_11_3_0"
    var_lib = tmp_path / "var_lib_griffin_fdm_materials"
    rootfs_12.mkdir()
    var_lib.mkdir()

    guids = {
        "abstract": "2c31d5ae-a75c-4be6-83bf-377341fc6d24",
        "black": "03f24266-0291-43c2-a6da-5211892a2699",
        "white": "3c875447-6a4b-4b28-9214-8364e3e36c94",
        "yellow_split": "bfdb0787-032d-4cf5-9975-964132bd641c",
        "custom": "99999999-8888-4777-8666-555555555555",
    }

    # 12.0.0 rootfs: canonical profile with 2 swatches + 1 Pigment Split
    (rootfs_12 / "ultimaker_tough_pla.xml.fdm_material").write_text(
        _make_material_xml(
            guid=guids["abstract"],
            color="Generic",
            label="Any color Tough PLA",
            abstract_color=True,
            swatches=[
                (guids["black"], "Black", "#1a1a1a"),
                (guids["white"], "White", "#f5f5f5"),
            ],
        ),
        encoding="utf-8",
    )
    (rootfs_12 / "ultimaker_tough_pla_yellow.xml.fdm_material").write_text(
        _make_material_xml(
            guid=guids["yellow_split"],
            color="Yellow",
            color_code="#f8f32b",
            print_temp="225",
        ),
        encoding="utf-8",
    )

    # 11.3.0 legacy rootfs: projected from 12.0.0 rootfs
    proj = _run_cli(PROJECTOR_CLI, "--input", str(rootfs_12), "--output-dir", str(rootfs_11))
    assert proj.returncode == 0, proj.stderr

    # Persistent /var/lib: 1 shadowed legacy built-in XML + 1 custom 3rd-party profile
    shutil.copy2(
        rootfs_11 / "ultimaker_tough_pla_black.xml.fdm_material",
        var_lib / "ultimaker_tough_pla_black.xml.fdm_material",
    )
    (var_lib / "custom_partner_petg.xml.fdm_material").write_text(
        _make_material_xml(
            brand="PartnerCo",
            material="PETG",
            color="Teal",
            guid=guids["custom"],
            color_code="#008080",
            density="1.27",
            print_temp="240",
        ),
        encoding="utf-8",
    )
    return rootfs_12, rootfs_11, var_lib, guids


class TestAuditPrinterMaterialMigrationCli:
    """Slice 4: Strictly read-only printer rootfs + /var/lib inspection and GUID collision detection."""

    def test_audit_reports_canonical_swatches_shadowed_var_lib_pigment_splits_and_custom_profiles(
        self, tmp_path: Path
    ) -> None:
        rootfs_12, _rootfs_11, var_lib, guids = _seed_printer_dirs(tmp_path)
        var_lib_before = {
            p.name: p.read_bytes() for p in sorted(var_lib.glob("*.xml.fdm_material"))
        }

        res = _run_cli(
            AUDIT_CLI,
            "--rootfs-dir",
            str(rootfs_12),
            "--var-lib-dir",
            str(var_lib),
            "--json",
        )
        assert res.returncode == 0, res.stderr
        report = json.loads(res.stdout)
        assert report["healthy"] is True
        assert report["read_only"] is True
        assert report["canonical_profile_count"] == 2
        assert report["indexed_swatch_guid_count"] == 2
        assert set(report["indexed_swatch_guids"]) == {guids["black"], guids["white"]}

        # Shadowed legacy /var/lib file detected and untouched
        shadowed_files = {item["file"] for item in report["shadowed_var_lib_files"]}
        assert shadowed_files == {"ultimaker_tough_pla_black.xml.fdm_material"}

        # Custom 3rd-party profile preserved
        custom_guids = {item["guid"] for item in report["custom_var_lib_profiles"]}
        assert custom_guids == {guids["custom"]}

        # Active Pigment Split detected
        split_files = {item["file"] for item in report["active_pigment_splits"]}
        assert split_files == {"ultimaker_tough_pla_yellow.xml.fdm_material"}

        # Strictly non-destructive (ADR-0029 Q3): /var/lib untouched byte-for-byte
        var_lib_after = {
            p.name: p.read_bytes() for p in sorted(var_lib.glob("*.xml.fdm_material"))
        }
        assert var_lib_after == var_lib_before

        # Human output also works and exits 0
        human_res = _run_cli(
            AUDIT_CLI,
            "--rootfs-dir",
            str(rootfs_12),
            "--var-lib-dir",
            str(var_lib),
        )
        assert human_res.returncode == 0, human_res.stderr
        assert "Healthy" in human_res.stdout or "healthy" in human_res.stdout.lower()

    def test_audit_fails_nonzero_on_rootfs_guid_collision(self, tmp_path: Path) -> None:
        rootfs_12, _rootfs_11, var_lib, guids = _seed_printer_dirs(tmp_path)
        # Add colliding profile in rootfs reusing guids["black"]
        (rootfs_12 / "colliding_profile.xml.fdm_material").write_text(
            _make_material_xml(
                brand="Other",
                material="PLA",
                color="Black",
                guid=guids["black"],
                color_code="#111111",
            ),
            encoding="utf-8",
        )

        res = _run_cli(
            AUDIT_CLI,
            "--rootfs-dir",
            str(rootfs_12),
            "--var-lib-dir",
            str(var_lib),
            "--json",
        )
        assert res.returncode == 1
        report = json.loads(res.stdout)
        assert report["healthy"] is False
        assert any("Duplicate GUID" in err for err in report["guid_collisions"])

    def test_audit_ab_rollback_readiness_passes_on_consistent_11_3_0_and_12_0_0(
        self, tmp_path: Path
    ) -> None:
        rootfs_12, rootfs_11, var_lib, _guids = _seed_printer_dirs(tmp_path)

        res = _run_cli(
            AUDIT_CLI,
            "--rootfs-dir",
            str(rootfs_12),
            "--var-lib-dir",
            str(var_lib),
            "--legacy-rootfs-dir",
            str(rootfs_11),
            "--json",
        )
        assert res.returncode == 0, res.stderr
        report = json.loads(res.stdout)
        assert report["healthy"] is True
        assert report["rollback_simulated"] is True
        assert report["rollback_ready"] is True
        assert report["rollback_errors"] == []

    def test_audit_ab_rollback_fails_when_swatch_missing_in_legacy_rootfs(
        self, tmp_path: Path
    ) -> None:
        rootfs_12, rootfs_11, var_lib, guids = _seed_printer_dirs(tmp_path)
        # Delete White projected XML from 11.3.0 legacy rootfs -> breaks 12.0.0 -> 11.3.0 rollback
        (rootfs_11 / "ultimaker_tough_pla_white.xml.fdm_material").unlink()

        res = _run_cli(
            AUDIT_CLI,
            "--rootfs-dir",
            str(rootfs_12),
            "--var-lib-dir",
            str(var_lib),
            "--legacy-rootfs-dir",
            str(rootfs_11),
            "--json",
        )
        assert res.returncode == 1
        report = json.loads(res.stdout)
        assert report["healthy"] is False
        assert report["rollback_ready"] is False
        assert any(guids["white"] in err for err in report["rollback_errors"])

    def test_audit_ab_rollback_fails_when_legacy_swatch_color_mismatches(
        self, tmp_path: Path
    ) -> None:
        rootfs_12, rootfs_11, var_lib, guids = _seed_printer_dirs(tmp_path)
        white_path = rootfs_11 / "ultimaker_tough_pla_white.xml.fdm_material"
        white_path.write_text(
            white_path.read_text(encoding="utf-8").replace("<color>White</color>", "<color>Silver</color>"),
            encoding="utf-8",
        )

        res = _run_cli(
            AUDIT_CLI,
            "--rootfs-dir",
            str(rootfs_12),
            "--var-lib-dir",
            str(var_lib),
            "--legacy-rootfs-dir",
            str(rootfs_11),
            "--json",
        )
        assert res.returncode == 1
        report = json.loads(res.stdout)
        assert report["healthy"] is False
        assert report["rollback_ready"] is False
        assert any(guids["white"] in err and "color mismatch" in err for err in report["rollback_errors"])

    def test_audit_ab_rollback_passes_on_full_real_fdm_materials_repo_with_missing_var_lib(
        self, tmp_path: Path
    ) -> None:
        legacy_rootfs = tmp_path / "legacy_11_3_0"
        proj = _run_cli(PROJECTOR_CLI, "--input", str(REPO_ROOT), "--output-dir", str(legacy_rootfs))
        assert proj.returncode == 0, proj.stderr

        nonexistent_var_lib = tmp_path / "does_not_exist_yet"
        res = _run_cli(
            AUDIT_CLI,
            "--rootfs-dir",
            str(REPO_ROOT),
            "--var-lib-dir",
            str(nonexistent_var_lib),
            "--legacy-rootfs-dir",
            str(legacy_rootfs),
            "--json",
        )
        assert res.returncode == 0, res.stderr
        report = json.loads(res.stdout)
        assert report["healthy"] is True
        assert report["var_lib_exists"] is False
        assert report["rollback_ready"] is True
        assert report["indexed_swatch_guid_count"] == 64
        split_files = {item["file"] for item in report["active_pigment_splits"]}
        assert "ultimaker_petcf_black.xml.fdm_material" in split_files
        assert "ultimaker_petcf_gray.xml.fdm_material" in split_files




