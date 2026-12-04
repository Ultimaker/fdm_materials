"""Conformance and unit tests for ADR-0029 color_swatches schema,
golden compatibility vectors, and the Build-Time Legacy Projector CLI.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
COLOR_SWATCHES_XSD = REPO_ROOT / "schemas" / "color_swatches.v1.xsd"
LEGACY_XSD = REPO_ROOT / "scripts" / "fdmmaterial.xsd"
VECTORS_PATH = REPO_ROOT / "tests" / "material_compatibility_vectors.json"
PROJECTOR_CLI = REPO_ROOT / "tools" / "project_legacy_materials.py"


def _run_xmllint(xsd_path: Path, xml_path: Path) -> subprocess.CompletedProcess[str]:
    assert xsd_path.is_file(), f"XSD schema does not exist: {xsd_path}"
    xmllint = shutil.which("xmllint")
    assert xmllint is not None, "xmllint must be installed to validate XSD schemas"
    return subprocess.run(
        [xmllint, "--noout", "--schema", str(xsd_path), str(xml_path)],
        capture_output=True,
        text=True,
        check=False,
    )


CANONICAL_TOUGH_PLA_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<fdmmaterial xmlns="http://www.ultimaker.com/material"
             xmlns:cura="http://www.ultimaker.com/cura"
             version="1.3">
  <metadata>
    <name>
      <brand>Ultimaker</brand>
      <material>Tough PLA</material>
      <color>Generic</color>
      <label>Any color Tough PLA</label>
    </name>
    <GUID>2c31d5ae-a75c-4be6-83bf-377341fc6d24</GUID>
    <version>45</version>
    <color_code>#7f8c8d</color_code>
    <description>Technical PLA material.</description>
    <cura:pva_compatible>True</cura:pva_compatible>
    <abstract_color>true</abstract_color>
  </metadata>
  <properties>
    <density>1.24</density>
    <diameter>2.85</diameter>
    <weight>750</weight>
  </properties>
  <color_swatches schema_version="1">
    <swatch guid="03f24266-0291-43c2-a6da-5211892a2699" color_name="Black" color_code="#1a1a1a"/>
    <swatch guid="3c875447-6a4b-4b28-9214-8364e3e36c94" color_name="White" color_code="#f5f5f5"/>
    <swatch guid="6a45e660-7d72-432b-842d-53f5e0c218d5" color_name="Green" color_code="#2e7d32"/>
    <swatch guid="c9f72e71-1d5a-4b2c-9472-5e32b513d82b" color_name="Red" color_code="#c62828"/>
  </color_swatches>
  <settings>
    <setting key="print temperature">215</setting>
    <setting key="heated bed temperature">60</setting>
    <machine>
      <machine_identifier manufacturer="Ultimaker B.V." product="Ultimaker S5"/>
      <hotend id="AA 0.4">
        <setting key="print temperature">215</setting>
      </hotend>
    </machine>
  </settings>
</fdmmaterial>
"""


class TestColorSwatchesXsd:
    """Slice 1: schemas/color_swatches.v1.xsd validation contracts."""

    def test_validates_canonical_profile_with_top_level_color_swatches(
        self, tmp_path: Path
    ) -> None:
        xml_file = tmp_path / "ultimaker_tough_pla.xml.fdm_material"
        xml_file.write_text(CANONICAL_TOUGH_PLA_XML, encoding="utf-8")

        result = _run_xmllint(COLOR_SWATCHES_XSD, xml_file)
        assert result.returncode == 0, result.stderr

    def test_validates_existing_legacy_profiles_without_color_swatches(self) -> None:
        for name in (
            "ultimaker_tough_pla.xml.fdm_material",
            "ultimaker_tough_pla_black.xml.fdm_material",
            "ultimaker_tough_pla_175.xml.fdm_material",
        ):
            result = _run_xmllint(COLOR_SWATCHES_XSD, REPO_ROOT / name)
            assert result.returncode == 0, f"{name}: {result.stderr}"

    def test_rejects_color_swatches_nested_inside_metadata(
        self, tmp_path: Path
    ) -> None:
        bad_xml = """\
<?xml version="1.0" encoding="UTF-8"?>
<fdmmaterial xmlns="http://www.ultimaker.com/material" version="1.3">
  <metadata>
    <name>
      <brand>Ultimaker</brand>
      <material>Tough PLA</material>
      <color>Generic</color>
    </name>
    <GUID>2c31d5ae-a75c-4be6-83bf-377341fc6d24</GUID>
    <version>45</version>
    <color_code>#7f8c8d</color_code>
    <color_swatches schema_version="1">
      <swatch guid="03f24266-0291-43c2-a6da-5211892a2699" color_name="Black" color_code="#1a1a1a"/>
    </color_swatches>
  </metadata>
  <properties>
    <diameter>2.85</diameter>
  </properties>
  <settings/>
</fdmmaterial>
"""
        xml_file = tmp_path / "bad_nested.xml.fdm_material"
        xml_file.write_text(bad_xml, encoding="utf-8")

        result = _run_xmllint(COLOR_SWATCHES_XSD, xml_file)
        assert result.returncode == 3, (
            f"Expected xmllint validation error (rc=3) for nested <color_swatches>, "
            f"got rc={result.returncode}: {result.stderr}"
        )

    @pytest.mark.parametrize(
        "label,mutation",
        [
            ("non_1_3_version", lambda s: s.replace('version="1.3"', 'version="1.4"')),
            ("wrong_schema_version", lambda s: s.replace('schema_version="1"', 'schema_version="2"')),
            ("missing_schema_version", lambda s: s.replace(' schema_version="1"', "")),
            ("invalid_swatch_guid", lambda s: s.replace("03f24266-0291-43c2-a6da-5211892a2699", "not-a-uuid")),
            ("invalid_swatch_color_code", lambda s: s.replace('color_code="#1a1a1a"', 'color_code="black"')),
            ("missing_color_name", lambda s: s.replace(' color_name="Black"', "")),
            (
                "duplicate_swatch_guid",
                lambda s: s.replace(
                    "3c875447-6a4b-4b28-9214-8364e3e36c94",
                    "03f24266-0291-43c2-a6da-5211892a2699",
                ),
            ),
            (
                "settings_inside_swatch",
                lambda s: s.replace(
                    '<swatch guid="03f24266-0291-43c2-a6da-5211892a2699" color_name="Black" color_code="#1a1a1a"/>',
                    '<swatch guid="03f24266-0291-43c2-a6da-5211892a2699" color_name="Black" color_code="#1a1a1a">'
                    '<setting key="print temperature">220</setting></swatch>',
                ),
            ),
            (
                "empty_color_swatches",
                lambda s: s.replace(
                    '<color_swatches schema_version="1">\n'
                    '    <swatch guid="03f24266-0291-43c2-a6da-5211892a2699" color_name="Black" color_code="#1a1a1a"/>\n'
                    '    <swatch guid="3c875447-6a4b-4b28-9214-8364e3e36c94" color_name="White" color_code="#f5f5f5"/>\n'
                    '    <swatch guid="6a45e660-7d72-432b-842d-53f5e0c218d5" color_name="Green" color_code="#2e7d32"/>\n'
                    '    <swatch guid="c9f72e71-1d5a-4b2c-9472-5e32b513d82b" color_name="Red" color_code="#c62828"/>\n'
                    '  </color_swatches>',
                    '<color_swatches schema_version="1"/>',
                ),
            ),
        ],
    )
    def test_rejects_invalid_canonical_mutations(
        self, tmp_path: Path, label: str, mutation
    ) -> None:
        mutated = mutation(CANONICAL_TOUGH_PLA_XML)
        assert mutated != CANONICAL_TOUGH_PLA_XML, f"mutation {label} had no effect"
        xml_file = tmp_path / f"{label}.xml.fdm_material"
        xml_file.write_text(mutated, encoding="utf-8")

        result = _run_xmllint(COLOR_SWATCHES_XSD, xml_file)
        assert result.returncode == 3, (
            f"Expected xmllint validation error (rc=3) for invalid mutation '{label}', "
            f"got rc={result.returncode}: {result.stderr}"
        )


def _extract_job_diameter(job: dict[str, Any], material_db: dict[str, dict[str, Any]]) -> float | None:
    """Reference ADR-0029 §6.3 diameter extraction precedence."""
    slicemeta = job.get("slicemetadata") or {}
    # Normalize optional leading slash keys if provided as an archive map
    if isinstance(slicemeta, dict) and "required_traits" not in slicemeta:
        for k, v in slicemeta.items():
            if k.lstrip("/") == "Cura/slicemetadata.json":
                slicemeta = v
                break
    rt = (slicemeta or {}).get("required_traits") or {}
    extruders = (rt.get("must_satisfy") or {}).get("extruders") or {}
    ext0 = extruders.get("0") or {}
    if "filament_diameter_mm" in ext0 and ext0["filament_diameter_mm"] is not None:
        return float(ext0["filament_diameter_mm"])

    gcode_diam = job.get("gcode_header_diameter_mm")
    if gcode_diam is not None:
        return float(gcode_diam)

    embedded = job.get("embedded_material_diameter_mm")
    if embedded is not None:
        return float(embedded)

    guid = job.get("material_guid")
    if guid and guid in material_db:
        return float(material_db[guid]["diameter_mm"])
    return None


def _evaluate_diameter_gate(
    inp: dict[str, Any], tolerance_mm: float
) -> tuple[bool, str | None, str | None]:
    """Reference ADR-0029 §6.3 Diameter Safety Gate evaluator."""
    slot = inp["slot"]
    supported = [float(d) for d in slot["supported_filament_diameters_mm"]]
    slot_diam = float(slot["filament_diameter_mm"])
    job = inp["job"]
    material_db = inp.get("material_db") or {}

    job_diam = _extract_job_diameter(job, material_db)
    if job_diam is None:
        if supported == [2.85]:
            job_diam = 2.85
        else:
            return False, "BLOCKING", "DIAMETER_UNRESOLVABLE_NON_285_SLOT"

    if abs(job_diam - slot_diam) > tolerance_mm + 1e-9:
        return False, "BLOCKING", "TRAIT_EXTRUDER_DIAMETER_MISMATCH"

    variant_diam = job.get("variant_diameter_mm")
    if variant_diam is not None and abs(float(variant_diam) - slot_diam) > tolerance_mm + 1e-9:
        return False, "BLOCKING", "VARIANT_DIAMETER_MISMATCH"

    return True, None, None


class TestMaterialCompatibilityVectors:
    """Slice 2: tests/material_compatibility_vectors.json contract & self-consistency."""

    REQUIRED_GROUPS = (
        "diameter_safety_gate_vectors",
        "swatch_alias_index_vectors",
        "pigment_split_vectors",
        "color_constraint_vectors",
        "self_compatible_immutable_ufp_vectors",
        "threemf_roundtrip_vectors",
    )

    def _load_vectors(self) -> dict[str, Any]:
        assert VECTORS_PATH.is_file(), f"Missing golden vectors file: {VECTORS_PATH}"
        return json.loads(VECTORS_PATH.read_text(encoding="utf-8"))

    def test_top_level_structure_and_unique_ids(self) -> None:
        doc = self._load_vectors()
        assert doc["schema_version"] == 1
        assert doc["diameter_tolerance_mm"] == pytest.approx(0.05)
        assert isinstance(doc["description"], str) and len(doc["description"]) > 20

        seen_ids: set[str] = set()
        for group in self.REQUIRED_GROUPS:
            vectors = doc.get(group)
            assert isinstance(vectors, list) and len(vectors) >= 2, (
                f"Group {group} must contain at least 2 vectors"
            )
            for vec in vectors:
                vid = vec["id"]
                assert vid not in seen_ids, f"Duplicate vector id: {vid}"
                seen_ids.add(vid)
                assert "description" in vec and "input" in vec and "expected" in vec

    def test_diameter_safety_gate_vectors_cover_boundaries_and_legacy_fallback(self) -> None:
        doc = self._load_vectors()
        tol = float(doc["diameter_tolerance_mm"])
        vectors = doc["diameter_safety_gate_vectors"]

        has_175_vs_285_block = False
        has_300_mm = False
        has_boundary_pass = False
        has_boundary_fail = False
        has_unresolvable_non_285_block = False
        has_unresolvable_strict_285_allow = False

        for vec in vectors:
            inp = vec["input"]
            exp = vec["expected"]
            compatible, severity, reason = _evaluate_diameter_gate(inp, tol)
            assert compatible == exp["compatible"], f"{vec['id']}: compatible mismatch"
            assert severity == exp.get("severity"), f"{vec['id']}: severity mismatch"
            assert reason == exp.get("reason_code"), f"{vec['id']}: reason_code mismatch"

            slot_d = inp["slot"]["filament_diameter_mm"]
            job_d = _extract_job_diameter(inp["job"], inp.get("material_db") or {})
            if slot_d == 1.75 and job_d == 2.85 and not compatible:
                has_175_vs_285_block = True
            if slot_d == 3.0 or job_d == 3.0:
                has_300_mm = True
            if job_d is not None and 0 < abs(job_d - slot_d) <= 0.05 + 1e-9 and compatible:
                has_boundary_pass = True
            if job_d is not None and 0.05 < abs(job_d - slot_d) <= 0.10 and not compatible:
                has_boundary_fail = True
            if job_d is None and reason == "DIAMETER_UNRESOLVABLE_NON_285_SLOT":
                has_unresolvable_non_285_block = True
            if job_d is None and compatible and inp["slot"]["supported_filament_diameters_mm"] == [2.85]:
                has_unresolvable_strict_285_allow = True

        assert has_175_vs_285_block
        assert has_300_mm
        assert has_boundary_pass
        assert has_boundary_fail
        assert has_unresolvable_non_285_block
        assert has_unresolvable_strict_285_allow

    def test_swatch_alias_index_and_pigment_split_precedence(self) -> None:
        doc = self._load_vectors()

        for vec in doc["swatch_alias_index_vectors"]:
            inp = vec["input"]
            exp = vec["expected"]
            canonical_by_guid = {p["guid"]: p for p in inp["canonical_profiles"]}
            swatch_alias: dict[str, dict[str, Any]] = {}
            for p in inp["canonical_profiles"]:
                for sw in p.get("swatches", []):
                    swatch_alias[sw["guid"]] = {
                        "canonical_guid": p["guid"],
                        "brand": p["brand"],
                        "material": p["material"],
                        "diameter_mm": p["diameter_mm"],
                        "swatch_guid": sw["guid"],
                        "color_name": sw["color_name"],
                        "color_code": sw["color_code"],
                    }
            q = inp["query_guid"]
            if q in canonical_by_guid:
                assert exp["resolved"] is True
                assert exp["source"] == "canonical_by_guid"
                assert exp["canonical_guid"] == q
            elif q in swatch_alias:
                assert exp["resolved"] is True
                assert exp["source"] == "swatch_alias_index"
                assert exp["canonical_guid"] == swatch_alias[q]["canonical_guid"]
                assert exp["color_name"] == swatch_alias[q]["color_name"]
                assert exp["color_code"] == swatch_alias[q]["color_code"]
            else:
                assert exp["resolved"] is False

        # Pigment split: canonical_by_guid MUST override swatch_alias_index
        split_override_checked = False
        for vec in doc["pigment_split_vectors"]:
            inp = vec["input"]
            exp = vec["expected"]
            canonical_by_guid = {p["guid"]: p for p in inp["canonical_profiles"]}
            swatch_alias = {
                sw["guid"]: p["guid"]
                for p in inp["canonical_profiles"]
                for sw in p.get("swatches", [])
            }
            q = inp["query_guid"]
            if q in canonical_by_guid and q in swatch_alias:
                split_override_checked = True
            winner = "canonical_by_guid" if q in canonical_by_guid else "swatch_alias_index"
            assert exp["winning_index"] == winner, f"{vec['id']}: wrong precedence"
            resolved_guid = q if q in canonical_by_guid else swatch_alias[q]
            assert exp["resolved_canonical_guid"] == resolved_guid

        assert split_override_checked, "Must include a vector where GUID exists in both indexes"

    def test_color_constraint_ufp_and_threemf_vectors_present_and_well_formed(self) -> None:
        doc = self._load_vectors()

        modes = {v["input"]["color_constraint"]["mode"] for v in doc["color_constraint_vectors"] if v["input"].get("color_constraint")}
        assert {"any", "specific"}.issubset(modes)
        assert any(
            v["expected"].get("severity") == "ADVISORY"
            and v["expected"].get("reason_code") == "COLOR_CONSTRAINT_MISMATCH"
            for v in doc["color_constraint_vectors"]
        )

        fw_targets = {v["input"]["target_firmware"] for v in doc["self_compatible_immutable_ufp_vectors"]}
        assert any(fw.startswith("12.") for fw in fw_targets)
        assert any(fw.startswith("11.") for fw in fw_targets)

        directions = {v["input"]["direction"] for v in doc["threemf_roundtrip_vectors"]}
        assert "old_to_new" in directions
        assert "new_to_old_to_new" in directions


UM_NS = "http://www.ultimaker.com/material"
CURA_NS = "http://www.ultimaker.com/cura"


def _run_projector(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    assert PROJECTOR_CLI.is_file(), f"Missing projector CLI: {PROJECTOR_CLI}"
    return subprocess.run(
        [sys.executable, str(PROJECTOR_CLI), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


class TestLegacyProjectorCli:
    """Slice 3: tools/project_legacy_materials.py expansion, validity, determinism, GPG hook."""

    def test_projects_canonical_swatches_into_valid_v13_legacy_xmls_and_stub(
        self, tmp_path: Path
    ) -> None:
        src_dir = tmp_path / "src"
        out_dir = tmp_path / "out"
        src_dir.mkdir()
        (src_dir / "ultimaker_tough_pla.xml.fdm_material").write_text(
            CANONICAL_TOUGH_PLA_XML, encoding="utf-8"
        )

        res = _run_projector("--input", str(src_dir), "--output-dir", str(out_dir))
        assert res.returncode == 0, res.stderr

        emitted = sorted(p.name for p in out_dir.glob("*.xml.fdm_material"))
        assert emitted == [
            "ultimaker_tough_pla.xml.fdm_material",
            "ultimaker_tough_pla_black.xml.fdm_material",
            "ultimaker_tough_pla_green.xml.fdm_material",
            "ultimaker_tough_pla_red.xml.fdm_material",
            "ultimaker_tough_pla_white.xml.fdm_material",
        ]

        # Every emitted file MUST validate against strict legacy fdmmaterial.xsd AND color_swatches.v1.xsd
        for xml_file in sorted(out_dir.glob("*.xml.fdm_material")):
            legacy_res = _run_xmllint(LEGACY_XSD, xml_file)
            assert legacy_res.returncode == 0, f"{xml_file.name} failed legacy XSD: {legacy_res.stderr}"
            canon_res = _run_xmllint(COLOR_SWATCHES_XSD, xml_file)
            assert canon_res.returncode == 0, f"{xml_file.name} failed color_swatches XSD: {canon_res.stderr}"

        # Inspect abstract stub
        stub_root = ET.parse(out_dir / "ultimaker_tough_pla.xml.fdm_material").getroot()
        assert stub_root.attrib["version"] == "1.3"
        assert stub_root.find(f"{{{UM_NS}}}color_swatches") is None
        assert stub_root.findtext(f"{{{UM_NS}}}metadata/{{{UM_NS}}}GUID") == "2c31d5ae-a75c-4be6-83bf-377341fc6d24"
        assert stub_root.findtext(f"{{{UM_NS}}}metadata/{{{UM_NS}}}abstract_color") == "true"

        # Inspect projected Black per-color XML
        black_root = ET.parse(out_dir / "ultimaker_tough_pla_black.xml.fdm_material").getroot()
        assert black_root.attrib["version"] == "1.3"
        assert black_root.find(f"{{{UM_NS}}}color_swatches") is None
        assert black_root.find(f"{{{UM_NS}}}metadata/{{{UM_NS}}}abstract_color") is None
        assert black_root.find(f"{{{UM_NS}}}metadata/{{{UM_NS}}}name/{{{UM_NS}}}label") is None
        assert black_root.findtext(f"{{{UM_NS}}}metadata/{{{UM_NS}}}name/{{{UM_NS}}}color") == "Black"
        assert black_root.findtext(f"{{{UM_NS}}}metadata/{{{UM_NS}}}GUID") == "03f24266-0291-43c2-a6da-5211892a2699"
        assert black_root.findtext(f"{{{UM_NS}}}metadata/{{{UM_NS}}}color_code") == "#1a1a1a"
        assert black_root.findtext(f"{{{UM_NS}}}metadata/{{{CURA_NS}}}pva_compatible") == "True"
        assert black_root.findtext(f"{{{UM_NS}}}properties/{{{UM_NS}}}diameter") == "2.85"
        hotend = black_root.find(f"{{{UM_NS}}}settings/{{{UM_NS}}}machine/{{{UM_NS}}}hotend")
        assert hotend is not None and hotend.attrib["id"] == "AA 0.4"

    def test_projects_175_stem_and_passes_through_non_swatch_profiles(
        self, tmp_path: Path
    ) -> None:
        src_dir = tmp_path / "src"
        out_dir = tmp_path / "out"
        src_dir.mkdir()

        xml_175 = CANONICAL_TOUGH_PLA_XML.replace(
            "<diameter>2.85</diameter>", "<diameter>1.75</diameter>"
        ).replace(
            "2c31d5ae-a75c-4be6-83bf-377341fc6d24",
            "de031137-a8ca-4a72-bd1b-17bb964033ad",
        )
        (src_dir / "ultimaker_tough_pla_175.xml.fdm_material").write_text(
            xml_175, encoding="utf-8"
        )
        # Copy a real legacy profile without <color_swatches>
        shutil.copy2(
            REPO_ROOT / "ultimaker_tough_pla_black.xml.fdm_material",
            src_dir / "pigment_split_custom.xml.fdm_material",
        )

        res = _run_projector("--input", str(src_dir), "--output-dir", str(out_dir))
        assert res.returncode == 0, res.stderr

        emitted = sorted(p.name for p in out_dir.glob("*.xml.fdm_material"))
        assert "ultimaker_tough_pla_175.xml.fdm_material" in emitted
        assert "ultimaker_tough_pla_black_175.xml.fdm_material" in emitted
        assert "pigment_split_custom.xml.fdm_material" in emitted

    def test_projection_is_byte_for_byte_deterministic(self, tmp_path: Path) -> None:
        src_dir = tmp_path / "src"
        out1 = tmp_path / "out1"
        out2 = tmp_path / "out2"
        src_dir.mkdir()
        (src_dir / "ultimaker_tough_pla.xml.fdm_material").write_text(
            CANONICAL_TOUGH_PLA_XML, encoding="utf-8"
        )

        r1 = _run_projector("--input", str(src_dir), "--output-dir", str(out1))
        r2 = _run_projector("--input", str(src_dir), "--output-dir", str(out2))
        assert r1.returncode == 0 and r2.returncode == 0

        files1 = sorted(p.name for p in out1.iterdir())
        files2 = sorted(p.name for p in out2.iterdir())
        assert files1 == files2
        for name in files1:
            assert (out1 / name).read_bytes() == (out2 / name).read_bytes(), (
                f"Non-deterministic output for {name}"
            )

    def test_optional_gpg_signing_hook_creates_verifiable_detached_signatures(
        self, tmp_path: Path
    ) -> None:
        gpg = shutil.which("gpg")
        if gpg is None:
            pytest.skip("gpg binary not available in test environment")

        gnupg_home = tmp_path / "gnupg"
        gnupg_home.mkdir(mode=0o700)
        gpg_env = {**os.environ, "GNUPGHOME": str(gnupg_home)}

        gen = subprocess.run(
            [
                gpg,
                "--batch",
                "--passphrase",
                "",
                "--quick-generate-key",
                "UltiMaker Test Signer <test@ultimaker.com>",
                "default",
                "default",
                "never",
            ],
            capture_output=True,
            text=True,
            env=gpg_env,
            check=False,
        )
        assert gen.returncode == 0, f"gpg keygen failed: {gen.stderr}"

        src_dir = tmp_path / "src"
        out_dir = tmp_path / "out"
        src_dir.mkdir()
        (src_dir / "ultimaker_tough_pla.xml.fdm_material").write_text(
            CANONICAL_TOUGH_PLA_XML, encoding="utf-8"
        )

        res = _run_projector(
            "--input",
            str(src_dir),
            "--output-dir",
            str(out_dir),
            "--gpg-key",
            "test@ultimaker.com",
            "--gpg-homedir",
            str(gnupg_home),
        )
        assert res.returncode == 0, res.stderr

        xml_files = sorted(out_dir.glob("*.xml.fdm_material"))
        assert len(xml_files) == 5
        for xml_file in xml_files:
            sig_file = xml_file.with_name(f"{xml_file.name}.sig")
            assert sig_file.is_file(), f"Missing .sig file for {xml_file.name}"
            verify = subprocess.run(
                [gpg, "--homedir", str(gnupg_home), "--verify", str(sig_file), str(xml_file)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert verify.returncode == 0, f"GPG verify failed for {xml_file.name}: {verify.stderr}"


class TestCheckUniqueGuidsValidator:
    """Slice 4: --check-unique-guids global GUID uniqueness validator."""

    def test_passes_on_unique_canonical_and_legacy_profiles(self, tmp_path: Path) -> None:
        src_dir = tmp_path / "src"
        src_dir.mkdir()
        (src_dir / "ultimaker_tough_pla.xml.fdm_material").write_text(
            CANONICAL_TOUGH_PLA_XML, encoding="utf-8"
        )
        other_xml = CANONICAL_TOUGH_PLA_XML.replace(
            "2c31d5ae-a75c-4be6-83bf-377341fc6d24", "11111111-1111-4111-8111-111111111111"
        ).replace(
            "03f24266-0291-43c2-a6da-5211892a2699", "22222222-2222-4222-8222-222222222222"
        ).replace(
            "3c875447-6a4b-4b28-9214-8364e3e36c94", "33333333-3333-4333-8333-333333333333"
        ).replace(
            "6a45e660-7d72-432b-842d-53f5e0c218d5", "44444444-4444-4444-8444-444444444444"
        ).replace(
            "c9f72e71-1d5a-4b2c-9472-5e32b513d82b", "55555555-5555-4555-8555-555555555555"
        )
        (src_dir / "ultimaker_tough_pla_175.xml.fdm_material").write_text(
            other_xml, encoding="utf-8"
        )

        res = _run_projector("--input", str(src_dir), "--check-unique-guids")
        assert res.returncode == 0, res.stderr

    def test_detects_duplicate_canonical_guid_across_files(self, tmp_path: Path) -> None:
        src_dir = tmp_path / "src"
        src_dir.mkdir()
        (src_dir / "a.xml.fdm_material").write_text(CANONICAL_TOUGH_PLA_XML, encoding="utf-8")
        # Same canonical GUID, distinct swatch GUIDs
        dup = CANONICAL_TOUGH_PLA_XML.replace(
            "03f24266-0291-43c2-a6da-5211892a2699", "22222222-2222-4222-8222-222222222222"
        ).replace(
            "3c875447-6a4b-4b28-9214-8364e3e36c94", "33333333-3333-4333-8333-333333333333"
        ).replace(
            "6a45e660-7d72-432b-842d-53f5e0c218d5", "44444444-4444-4444-8444-444444444444"
        ).replace(
            "c9f72e71-1d5a-4b2c-9472-5e32b513d82b", "55555555-5555-4555-8555-555555555555"
        )
        (src_dir / "b.xml.fdm_material").write_text(dup, encoding="utf-8")

        res = _run_projector("--input", str(src_dir), "--check-unique-guids")
        assert res.returncode == 1
        assert "2c31d5ae-a75c-4be6-83bf-377341fc6d24" in res.stderr

    def test_detects_swatch_guid_colliding_with_canonical_guid(self, tmp_path: Path) -> None:
        src_dir = tmp_path / "src"
        out_dir = tmp_path / "out"
        src_dir.mkdir()
        (src_dir / "canonical.xml.fdm_material").write_text(
            CANONICAL_TOUGH_PLA_XML, encoding="utf-8"
        )
        # Copy real legacy Black whose canonical <GUID> equals canonical.xml's Black <swatch guid>
        shutil.copy2(
            REPO_ROOT / "ultimaker_tough_pla_black.xml.fdm_material",
            src_dir / "ultimaker_tough_pla_black.xml.fdm_material",
        )

        res = _run_projector(
            "--input",
            str(src_dir),
            "--output-dir",
            str(out_dir),
            "--check-unique-guids",
        )
        assert res.returncode == 1
        assert "03f24266-0291-43c2-a6da-5211892a2699" in res.stderr
        assert not out_dir.exists(), "Must fail fast before writing output files on GUID collision"

    def test_detects_duplicate_swatch_guid_and_self_collision_case_insensitive(
        self, tmp_path: Path
    ) -> None:
        src_dir = tmp_path / "src"
        src_dir.mkdir()
        # Self-collision: swatch GUID matches profile's own canonical GUID (uppercase)
        bad = CANONICAL_TOUGH_PLA_XML.replace(
            "03f24266-0291-43c2-a6da-5211892a2699",
            "2C31D5AE-A75C-4BE6-83BF-377341FC6D24",
        )
        (src_dir / "self_collide.xml.fdm_material").write_text(bad, encoding="utf-8")

        res = _run_projector("--input", str(src_dir), "--check-unique-guids")
        assert res.returncode == 1
        assert "2c31d5ae-a75c-4be6-83bf-377341fc6d24" in res.stderr.lower()

    def test_real_fdm_materials_repo_has_globally_unique_guids(self) -> None:
        res = _run_projector("--input", str(REPO_ROOT), "--check-unique-guids")
        assert res.returncode == 0, res.stderr
