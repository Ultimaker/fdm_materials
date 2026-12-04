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
            "ultimaker_petcf_black.xml.fdm_material",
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
        # Copy a real standalone profile without <color_swatches> (Pigment Split)
        shutil.copy2(
            REPO_ROOT / "ultimaker_petcf_black.xml.fdm_material",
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
        # Create a legacy Black profile whose canonical <GUID> equals canonical.xml's Black <swatch guid>
        legacy_black = CANONICAL_TOUGH_PLA_XML.replace(
            "<GUID>2c31d5ae-a75c-4be6-83bf-377341fc6d24</GUID>",
            "<GUID>03f24266-0291-43c2-a6da-5211892a2699</GUID>",
        ).replace(
            "  <color_swatches schema_version=\"1\">\n"
            "    <swatch guid=\"03f24266-0291-43c2-a6da-5211892a2699\" color_name=\"Black\" color_code=\"#1a1a1a\"/>\n"
            "    <swatch guid=\"3c875447-6a4b-4b28-9214-8364e3e36c94\" color_name=\"White\" color_code=\"#f5f5f5\"/>\n"
            "    <swatch guid=\"6a45e660-7d72-432b-842d-53f5e0c218d5\" color_name=\"Green\" color_code=\"#2e7d32\"/>\n"
            "    <swatch guid=\"c9f72e71-1d5a-4b2c-9472-5e32b513d82b\" color_name=\"Red\" color_code=\"#c62828\"/>\n"
            "  </color_swatches>\n",
            "",
        )
        (src_dir / "ultimaker_tough_pla_black.xml.fdm_material").write_text(
            legacy_black, encoding="utf-8"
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


class TestCheckPrivateSupersetValidator:
    """Slice 5 (Wave 2): --check-private-superset public/private superset CI gate."""

    def test_passes_when_private_is_strict_non_conflicting_superset(
        self, tmp_path: Path
    ) -> None:
        pub_dir = tmp_path / "public"
        priv_dir = tmp_path / "private"
        pub_dir.mkdir()
        priv_dir.mkdir()

        (pub_dir / "ultimaker_tough_pla.xml.fdm_material").write_text(
            CANONICAL_TOUGH_PLA_XML, encoding="utf-8"
        )
        # Private adds an extra exclusive swatch (e.g. Orange) and an extra private-only profile
        priv_xml = CANONICAL_TOUGH_PLA_XML.replace(
            "  </color_swatches>",
            '    <swatch guid="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee" color_name="Orange" color_code="#ff6600"/>\n  </color_swatches>',
        )
        (priv_dir / "ultimaker_tough_pla.xml.fdm_material").write_text(
            priv_xml, encoding="utf-8"
        )

        res = _run_projector(
            "--input",
            str(pub_dir),
            "--check-private-superset",
            str(priv_dir),
        )
        assert res.returncode == 0, res.stderr

    def test_fails_when_private_is_missing_a_public_swatch(self, tmp_path: Path) -> None:
        pub_dir = tmp_path / "public"
        priv_dir = tmp_path / "private"
        pub_dir.mkdir()
        priv_dir.mkdir()

        (pub_dir / "ultimaker_tough_pla.xml.fdm_material").write_text(
            CANONICAL_TOUGH_PLA_XML, encoding="utf-8"
        )
        # Drop the Red swatch in private
        priv_xml = CANONICAL_TOUGH_PLA_XML.replace(
            '    <swatch guid="c9f72e71-1d5a-4b2c-9472-5e32b513d82b" color_name="Red" color_code="#c62828"/>\n',
            "",
        )
        (priv_dir / "ultimaker_tough_pla.xml.fdm_material").write_text(
            priv_xml, encoding="utf-8"
        )

        res = _run_projector(
            "--input",
            str(pub_dir),
            "--check-private-superset",
            str(priv_dir),
        )
        assert res.returncode == 1
        assert "c9f72e71-1d5a-4b2c-9472-5e32b513d82b" in res.stderr

    def test_fails_on_conflicting_color_name_or_color_code_or_guid(
        self, tmp_path: Path
    ) -> None:
        pub_dir = tmp_path / "public"
        pub_dir.mkdir()
        (pub_dir / "ultimaker_tough_pla.xml.fdm_material").write_text(
            CANONICAL_TOUGH_PLA_XML, encoding="utf-8"
        )

        # Case 1: Same GUID, conflicting color_name
        priv1 = tmp_path / "priv_name_conflict"
        priv1.mkdir()
        (priv1 / "ultimaker_tough_pla.xml.fdm_material").write_text(
            CANONICAL_TOUGH_PLA_XML.replace('color_name="Black"', 'color_name="Jet Black"'),
            encoding="utf-8",
        )
        r1 = _run_projector("--input", str(pub_dir), "--check-private-superset", str(priv1))
        assert r1.returncode == 1
        assert "color_name" in r1.stderr

        # Case 2: Same GUID, conflicting color_code
        priv2 = tmp_path / "priv_code_conflict"
        priv2.mkdir()
        (priv2 / "ultimaker_tough_pla.xml.fdm_material").write_text(
            CANONICAL_TOUGH_PLA_XML.replace('color_code="#1a1a1a"', 'color_code="#000000"'),
            encoding="utf-8",
        )
        r2 = _run_projector("--input", str(pub_dir), "--check-private-superset", str(priv2))
        assert r2.returncode == 1
        assert "color_code" in r2.stderr

        # Case 3: Extra private swatch reusing a public color_name with a different GUID
        priv3 = tmp_path / "priv_dup_name"
        priv3.mkdir()
        (priv3 / "ultimaker_tough_pla.xml.fdm_material").write_text(
            CANONICAL_TOUGH_PLA_XML.replace(
                "  </color_swatches>",
                '    <swatch guid="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee" color_name="Black" color_code="#111111"/>\n  </color_swatches>',
            ),
            encoding="utf-8",
        )
        r3 = _run_projector("--input", str(pub_dir), "--check-private-superset", str(priv3))
        assert r3.returncode == 1
        assert "color_name" in r3.stderr

        # Case 4: Extra private swatch reusing a public color_code with a different GUID
        priv4 = tmp_path / "priv_dup_code"
        priv4.mkdir()
        (priv4 / "ultimaker_tough_pla.xml.fdm_material").write_text(
            CANONICAL_TOUGH_PLA_XML.replace(
                "  </color_swatches>",
                '    <swatch guid="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee" color_name="Obsidian" color_code="#1a1a1a"/>\n  </color_swatches>',
            ),
            encoding="utf-8",
        )
        r4 = _run_projector("--input", str(pub_dir), "--check-private-superset", str(priv4))
        assert r4.returncode == 1
        assert "color_code" in r4.stderr

    def test_fails_when_private_missing_canonical_profile(self, tmp_path: Path) -> None:
        pub_dir = tmp_path / "public"
        priv_dir = tmp_path / "private_empty"
        pub_dir.mkdir()
        priv_dir.mkdir()
        (pub_dir / "ultimaker_tough_pla.xml.fdm_material").write_text(
            CANONICAL_TOUGH_PLA_XML, encoding="utf-8"
        )

        res = _run_projector(
            "--input",
            str(pub_dir),
            "--check-private-superset",
            str(priv_dir),
        )
        assert res.returncode == 1
        assert "2c31d5ae-a75c-4be6-83bf-377341fc6d24" in res.stderr


def _migrated_canonical_profiles() -> list[Path]:
    """Return all repo .xml.fdm_material files carrying top-level <color_swatches>."""
    migrated: list[Path] = []
    for p in sorted(REPO_ROOT.glob("*.xml.fdm_material")):
        root = ET.parse(p).getroot()
        if root.find(f"{{{UM_NS}}}color_swatches") is not None:
            migrated.append(p)
    return migrated


def _canon_xml_element(el: ET.Element | None) -> Any:
    if el is None:
        return None
    return (
        el.tag,
        tuple(sorted(el.attrib.items())),
        (el.text or "").strip(),
        tuple(_canon_xml_element(child) for child in el),
    )


class TestWave2FullRepoMigrationAndRollback:
    """Slice 6 (Wave 2): Full-repo XSD, projection parity, Pigment Splits, and A/B rollback."""

    def test_every_migrated_canonical_xml_validates_against_color_swatches_xsd(self) -> None:
        migrated = _migrated_canonical_profiles()
        assert len(migrated) == 10, (
            f"Expected 10 migrated UltiMaker canonical profiles, found {len(migrated)}: "
            f"{[p.name for p in migrated]}"
        )
        for xml_path in migrated:
            res = _run_xmllint(COLOR_SWATCHES_XSD, xml_path)
            assert res.returncode == 0, f"{xml_path.name} failed color_swatches.v1.xsd: {res.stderr}"

        # Verify Pigment Splits (differing density) remain standalone canonical XMLs
        for split_name, expected_density in (
            ("ultimaker_petcf_black.xml.fdm_material", "1.33"),
            ("ultimaker_petcf_gray.xml.fdm_material", "1.45"),
        ):
            split_path = REPO_ROOT / split_name
            assert split_path.is_file(), f"Pigment Split must be preserved: {split_name}"
            res = _run_xmllint(COLOR_SWATCHES_XSD, split_path)
            assert res.returncode == 0, f"{split_name} failed XSD: {res.stderr}"
            root = ET.parse(split_path).getroot()
            assert root.find(f"{{{UM_NS}}}color_swatches") is None
            assert root.findtext(f"{{{UM_NS}}}properties/{{{UM_NS}}}density") == expected_density

    def test_full_repo_projection_parity_validates_against_legacy_xsd(
        self, tmp_path: Path
    ) -> None:
        migrated = _migrated_canonical_profiles()
        assert len(migrated) == 10

        out_dir = tmp_path / "projected_legacy"
        args: list[str] = []
        expected_swatches: dict[str, dict[str, Any]] = {}
        for xml_path in migrated:
            args.extend(["--input", str(xml_path)])
            root = ET.parse(xml_path).getroot()
            swatches_el = root.find(f"{{{UM_NS}}}color_swatches")
            assert swatches_el is not None
            for sw in swatches_el.findall(f"{{{UM_NS}}}swatch"):
                expected_swatches[sw.attrib["guid"].lower()] = {
                    "color_name": sw.attrib["color_name"],
                    "color_code": sw.attrib["color_code"],
                    "props": _canon_xml_element(root.find(f"{{{UM_NS}}}properties")),
                    "settings": _canon_xml_element(root.find(f"{{{UM_NS}}}settings")),
                }

        res = _run_projector(*args, "--output-dir", str(out_dir))
        assert res.returncode == 0, res.stderr

        projected_files = sorted(out_dir.glob("*.xml.fdm_material"))
        assert len(projected_files) == len(migrated) + len(expected_swatches)

        # Projected output must pass global GUID uniqueness
        uniq_res = _run_projector("--input", str(out_dir), "--check-unique-guids")
        assert uniq_res.returncode == 0, uniq_res.stderr

        projected_by_guid: dict[str, ET.Element] = {}
        for pf in projected_files:
            legacy_res = _run_xmllint(LEGACY_XSD, pf)
            assert legacy_res.returncode == 0, (
                f"Projected {pf.name} failed scripts/fdmmaterial.xsd: {legacy_res.stderr}"
            )
            pr = ET.parse(pf).getroot()
            assert pr.attrib["version"] == "1.3"
            assert pr.find(f"{{{UM_NS}}}color_swatches") is None
            guid = (pr.findtext(f"{{{UM_NS}}}metadata/{{{UM_NS}}}GUID") or "").strip().lower()
            projected_by_guid[guid] = pr

        for sw_guid, exp in expected_swatches.items():
            assert sw_guid in projected_by_guid, f"Missing projected swatch GUID {sw_guid}"
            pr = projected_by_guid[sw_guid]
            assert pr.findtext(f"{{{UM_NS}}}metadata/{{{UM_NS}}}name/{{{UM_NS}}}color") == exp["color_name"]
            assert pr.findtext(f"{{{UM_NS}}}metadata/{{{UM_NS}}}color_code") == exp["color_code"]
            assert pr.find(f"{{{UM_NS}}}metadata/{{{UM_NS}}}abstract_color") is None
            assert _canon_xml_element(pr.find(f"{{{UM_NS}}}properties")) == exp["props"]
            assert _canon_xml_element(pr.find(f"{{{UM_NS}}}settings")) == exp["settings"]

    def test_ab_rootfs_swap_11_3_0_to_12_0_0_to_11_3_0_preserves_nfc_swatches_and_var_lib(
        self, tmp_path: Path
    ) -> None:
        """Simulate ADR-0029 §7 lossless A/B rootfs swap with persistent /var/lib overlay."""
        migrated = _migrated_canonical_profiles()
        pigment_splits = [
            REPO_ROOT / "ultimaker_petcf_black.xml.fdm_material",
            REPO_ROOT / "ultimaker_petcf_gray.xml.fdm_material",
        ]

        rootfs_11_3_0 = tmp_path / "rootfs_11_3_0"
        rootfs_12_0_0 = tmp_path / "rootfs_12_0_0"
        var_lib = tmp_path / "var_lib_griffin_fdm_materials"
        rootfs_12_0_0.mkdir()
        var_lib.mkdir()

        # Slot B (12.0.0): canonical color-agnostic XMLs + Pigment Splits
        for src in [*migrated, *pigment_splits]:
            shutil.copy2(src, rootfs_12_0_0 / src.name)

        # Slot A (11.3.0): Build-Time Legacy Projector output from Slot B
        proj = _run_projector("--input", str(rootfs_12_0_0), "--output-dir", str(rootfs_11_3_0))
        assert proj.returncode == 0, proj.stderr

        # Persistent /var/lib contains a legacy built-in XML (from pre-12.0.0 sync/USB)
        # AND a custom 3rd-party profile.
        legacy_builtin_in_var_lib = var_lib / "ultimaker_tough_pla_black.xml.fdm_material"
        shutil.copy2(
            rootfs_11_3_0 / "ultimaker_tough_pla_black.xml.fdm_material",
            legacy_builtin_in_var_lib,
        )
        legacy_builtin_bytes = legacy_builtin_in_var_lib.read_bytes()

        custom_guid = "99999999-8888-4777-8666-555555555555"
        custom_xml = CANONICAL_TOUGH_PLA_XML.replace(
            "2c31d5ae-a75c-4be6-83bf-377341fc6d24", custom_guid
        ).replace(
            "  <color_swatches schema_version=\"1\">\n"
            "    <swatch guid=\"03f24266-0291-43c2-a6da-5211892a2699\" color_name=\"Black\" color_code=\"#1a1a1a\"/>\n"
            "    <swatch guid=\"3c875447-6a4b-4b28-9214-8364e3e36c94\" color_name=\"White\" color_code=\"#f5f5f5\"/>\n"
            "    <swatch guid=\"6a45e660-7d72-432b-842d-53f5e0c218d5\" color_name=\"Green\" color_code=\"#2e7d32\"/>\n"
            "    <swatch guid=\"c9f72e71-1d5a-4b2c-9472-5e32b513d82b\" color_name=\"Red\" color_code=\"#c62828\"/>\n"
            "  </color_swatches>\n",
            "",
        )
        custom_var_lib_file = var_lib / "custom_third_party.xml.fdm_material"
        custom_var_lib_file.write_text(custom_xml, encoding="utf-8")

        def boot_legacy_11_3_0(rootfs: Path, overlay: Path) -> dict[str, dict[str, str]]:
            """11.3.0 single-index loader: indexes <metadata>/<GUID> only."""
            db: dict[str, dict[str, str]] = {}
            for directory in (rootfs, overlay):
                for xml_file in sorted(directory.glob("*.xml.fdm_material")):
                    r = ET.parse(xml_file).getroot()
                    g = (r.findtext(f"{{{UM_NS}}}metadata/{{{UM_NS}}}GUID") or "").strip().lower()
                    if g not in db:
                        db[g] = {
                            "color": (r.findtext(f"{{{UM_NS}}}metadata/{{{UM_NS}}}name/{{{UM_NS}}}color") or "").strip(),
                            "density": (r.findtext(f"{{{UM_NS}}}properties/{{{UM_NS}}}density") or "").strip(),
                            "source": "legacy_direct",
                        }
            return db

        def boot_modern_12_0_0(
            rootfs: Path, overlay: Path
        ) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]], list[str]]:
            """12.0.0 2-index loader: canonical_by_guid > swatch_alias_index + in-memory /var/lib shadowing."""
            canonical_by_guid: dict[str, dict[str, str]] = {}
            swatch_alias_index: dict[str, dict[str, str]] = {}
            shadowed: list[str] = []

            for xml_file in sorted(rootfs.glob("*.xml.fdm_material")):
                r = ET.parse(xml_file).getroot()
                g = (r.findtext(f"{{{UM_NS}}}metadata/{{{UM_NS}}}GUID") or "").strip().lower()
                density = (r.findtext(f"{{{UM_NS}}}properties/{{{UM_NS}}}density") or "").strip()
                canonical_by_guid[g] = {
                    "color": (r.findtext(f"{{{UM_NS}}}metadata/{{{UM_NS}}}name/{{{UM_NS}}}color") or "").strip(),
                    "density": density,
                    "source": "canonical_by_guid",
                }
                sw_el = r.find(f"{{{UM_NS}}}color_swatches")
                if sw_el is not None:
                    for sw in sw_el.findall(f"{{{UM_NS}}}swatch"):
                        sg = sw.attrib["guid"].strip().lower()
                        swatch_alias_index[sg] = {
                            "canonical_guid": g,
                            "color": sw.attrib["color_name"],
                            "density": density,
                            "source": "swatch_alias_index",
                        }

            # Non-destructive overlay scan: shadow built-in swatches in memory, NEVER delete /var/lib
            for xml_file in sorted(overlay.glob("*.xml.fdm_material")):
                r = ET.parse(xml_file).getroot()
                g = (r.findtext(f"{{{UM_NS}}}metadata/{{{UM_NS}}}GUID") or "").strip().lower()
                if g in canonical_by_guid or g in swatch_alias_index:
                    shadowed.append(xml_file.name)
                    continue
                canonical_by_guid[g] = {
                    "color": (r.findtext(f"{{{UM_NS}}}metadata/{{{UM_NS}}}name/{{{UM_NS}}}color") or "").strip(),
                    "density": (r.findtext(f"{{{UM_NS}}}properties/{{{UM_NS}}}density") or "").strip(),
                    "source": "var_lib_custom",
                }

            return canonical_by_guid, swatch_alias_index, shadowed

        # Collect all 64 real NFC swatch GUIDs across the 10 migrated families
        all_nfc_swatch_guids: dict[str, str] = {}
        for xml_path in migrated:
            r = ET.parse(xml_path).getroot()
            for sw in r.findall(f"{{{UM_NS}}}color_swatches/{{{UM_NS}}}swatch"):
                all_nfc_swatch_guids[sw.attrib["guid"].lower()] = sw.attrib["color_name"]
        assert len(all_nfc_swatch_guids) == 64

        petcf_black_guid = "a6f8d4f1-7205-40cc-b9e5-3bad20bc8011"
        petcf_gray_guid = "98896281-3972-4dc5-8d6d-76ed417b10ea"

        # Phase 1: Boot 11.3.0 (before upgrade)
        db_before = boot_legacy_11_3_0(rootfs_11_3_0, var_lib)
        for sw_guid, color_name in all_nfc_swatch_guids.items():
            assert sw_guid in db_before, f"11.3.0 pre-upgrade missing NFC swatch {sw_guid}"
            assert db_before[sw_guid]["color"] == color_name
        assert db_before[petcf_black_guid]["density"] == "1.33"
        assert db_before[petcf_gray_guid]["density"] == "1.45"
        assert custom_guid in db_before

        # Phase 2: Upgrade to 12.0.0 (A/B swap to Slot B)
        canon_12, alias_12, shadowed = boot_modern_12_0_0(rootfs_12_0_0, var_lib)
        assert "ultimaker_tough_pla_black.xml.fdm_material" in shadowed
        assert legacy_builtin_in_var_lib.is_file(), "12.0.0 MUST NOT delete /var/lib files"
        assert legacy_builtin_in_var_lib.read_bytes() == legacy_builtin_bytes

        for sw_guid, color_name in all_nfc_swatch_guids.items():
            resolved = canon_12.get(sw_guid) or alias_12.get(sw_guid)
            assert resolved is not None, f"12.0.0 missing NFC swatch {sw_guid}"
            assert resolved["color"] == color_name
        # Pigment Splits resolve via canonical_by_guid with their distinct densities
        assert canon_12[petcf_black_guid]["density"] == "1.33"
        assert canon_12[petcf_gray_guid]["density"] == "1.45"
        assert custom_guid in canon_12

        # Phase 3: Rollback to 11.3.0 (A/B swap back to Slot A)
        db_after = boot_legacy_11_3_0(rootfs_11_3_0, var_lib)
        for sw_guid, color_name in all_nfc_swatch_guids.items():
            assert sw_guid in db_after, f"11.3.0 post-rollback missing NFC swatch {sw_guid}"
            assert db_after[sw_guid]["color"] == color_name
        assert db_after[petcf_black_guid]["density"] == "1.33"
        assert db_after[petcf_gray_guid]["density"] == "1.45"
        assert custom_guid in db_after
        assert legacy_builtin_in_var_lib.is_file()
