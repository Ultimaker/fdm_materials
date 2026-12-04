#!/usr/bin/env python3
"""Deterministic Build-Time Legacy Projector for ADR-0029 Color-Agnostic Material Profiles.

Expands canonical v1.3 `.xml.fdm_material` profiles containing top-level
`<color_swatches schema_version="1">` into strict legacy v1.3 per-color XMLs plus
an abstract stub (with `<color_swatches>` stripped) for `< 12.0.0` firmware,
`< 5.15` Cura Desktop, and `sdk_version_semver < 8.13.0` Marketplace builds.

Supports:
  - Deterministic byte-for-byte XML output (stdlib-only, zero pip dependencies).
  - Optional GPG detached signing (`--gpg-key`, `--gpg-homedir`).
  - Global GUID uniqueness validation (`--check-unique-guids`).
  - Public/private strict non-conflicting superset validation (`--check-private-superset`).
"""

from __future__ import annotations

import argparse
import copy
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

UM_NS = "http://www.ultimaker.com/material"
CURA_NS = "http://www.ultimaker.com/cura"
MATERIAL_SUFFIX = ".xml.fdm_material"

ET.register_namespace("", UM_NS)
ET.register_namespace("cura", CURA_NS)


@dataclass(frozen=True)
class SwatchEntry:
    guid: str
    color_name: str
    color_code: str


def _um(tag: str) -> str:
    return f"{{{UM_NS}}}{tag}"


def _slugify_color(color_name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", color_name.strip().lower()).strip("_")
    if not slug:
        raise ValueError(f"Cannot derive filename slug from color_name={color_name!r}")
    return slug


def _swatch_filename(canonical_filename: str, color_name: str) -> str:
    """Compute deterministic legacy per-color filename preserving _175 / _300 suffixes."""
    if not canonical_filename.endswith(MATERIAL_SUFFIX):
        raise ValueError(f"Expected *{MATERIAL_SUFFIX}, got {canonical_filename!r}")
    stem = canonical_filename[: -len(MATERIAL_SUFFIX)]
    color_slug = _slugify_color(color_name)
    match = re.match(r"^(.*)(_(?:175|285|300))$", stem)
    if match:
        base, diam_suffix = match.group(1), match.group(2)
        return f"{base}_{color_slug}{diam_suffix}{MATERIAL_SUFFIX}"
    return f"{stem}_{color_slug}{MATERIAL_SUFFIX}"


def _serialize_xml(root: ET.Element) -> bytes:
    """Serialize an ElementTree root deterministically as UTF-8 with LF endings."""
    root_copy = copy.deepcopy(root)
    ET.indent(root_copy, space="    ")
    body = ET.tostring(root_copy, encoding="unicode", xml_declaration=False)
    return f'<?xml version="1.0" encoding="UTF-8"?>\n{body}\n'.encode("utf-8")


def _parse_swatches(root: ET.Element) -> list[SwatchEntry]:
    swatches_el = root.find(_um("color_swatches"))
    if swatches_el is None:
        return []
    entries: list[SwatchEntry] = []
    for sw in swatches_el.findall(_um("swatch")):
        guid = (sw.attrib.get("guid") or "").strip()
        color_name = (sw.attrib.get("color_name") or "").strip()
        color_code = (sw.attrib.get("color_code") or "").strip()
        if not guid or not color_name or not color_code:
            raise ValueError(
                f"Malformed <swatch> element missing required attributes: {sw.attrib!r}"
            )
        entries.append(SwatchEntry(guid=guid, color_name=color_name, color_code=color_code))
    return entries


def _build_abstract_stub(root: ET.Element) -> ET.Element:
    stub = copy.deepcopy(root)
    swatches_el = stub.find(_um("color_swatches"))
    if swatches_el is not None:
        stub.remove(swatches_el)
    return stub


def _build_swatch_profile(root: ET.Element, swatch: SwatchEntry) -> ET.Element:
    doc = copy.deepcopy(root)
    swatches_el = doc.find(_um("color_swatches"))
    if swatches_el is not None:
        doc.remove(swatches_el)

    metadata = doc.find(_um("metadata"))
    if metadata is None:
        raise ValueError("Canonical material profile is missing <metadata>")

    name_el = metadata.find(_um("name"))
    if name_el is None:
        raise ValueError("Canonical material profile is missing <metadata>/<name>")

    color_el = name_el.find(_um("color"))
    if color_el is None:
        color_el = ET.SubElement(name_el, _um("color"))
    color_el.text = swatch.color_name

    label_el = name_el.find(_um("label"))
    if label_el is not None:
        name_el.remove(label_el)

    guid_el = metadata.find(_um("GUID"))
    if guid_el is None:
        raise ValueError("Canonical material profile is missing <metadata>/<GUID>")
    guid_el.text = swatch.guid

    color_code_el = metadata.find(_um("color_code"))
    if color_code_el is None:
        color_code_el = ET.SubElement(metadata, _um("color_code"))
    color_code_el.text = swatch.color_code

    abstract_el = metadata.find(_um("abstract_color"))
    if abstract_el is not None:
        metadata.remove(abstract_el)

    return doc


def collect_material_files(inputs: Sequence[Path]) -> list[Path]:
    files: list[Path] = []
    for path in inputs:
        if path.is_dir():
            files.extend(sorted(path.glob(f"*{MATERIAL_SUFFIX}")))
        elif path.is_file():
            files.append(path)
        else:
            raise FileNotFoundError(f"Input path does not exist: {path}")
    return sorted({f.resolve() for f in files})


def check_unique_guids(input_files: Iterable[Path]) -> list[str]:
    """Return a list of collision error messages across all canonical <GUID> and <swatch guid>s."""
    seen: dict[str, str] = {}
    errors: list[str] = []

    for src_path in sorted(input_files, key=lambda p: p.name):
        tree = ET.parse(src_path)
        root = tree.getroot()

        guid_el = root.find(f"{_um('metadata')}/{_um('GUID')}")
        canonical_guid = (guid_el.text or "").strip() if guid_el is not None else ""
        if not canonical_guid:
            errors.append(f"{src_path.name}: missing <metadata>/<GUID>")
        else:
            norm = canonical_guid.lower()
            loc = f"{src_path.name} (<metadata>/<GUID>)"
            if norm in seen:
                errors.append(
                    f"Duplicate GUID '{norm}': {loc} collides with {seen[norm]}"
                )
            else:
                seen[norm] = loc

        for swatch in _parse_swatches(root):
            norm = swatch.guid.lower()
            loc = f"{src_path.name} (<swatch color_name={swatch.color_name!r}>)"
            if norm in seen:
                errors.append(
                    f"Duplicate GUID '{norm}': {loc} collides with {seen[norm]}"
                )
            else:
                seen[norm] = loc

    return errors


def _load_profile_swatches(
    files: Iterable[Path],
) -> tuple[dict[str, tuple[str, list[SwatchEntry]]], dict[str, tuple[str, str]]]:
    """Return (canonical_guid -> (filename, swatches), any_guid -> (owner_canonical_guid, loc))."""
    by_canonical: dict[str, tuple[str, list[SwatchEntry]]] = {}
    all_guids: dict[str, tuple[str, str]] = {}

    for src_path in sorted(files, key=lambda p: p.name):
        root = ET.parse(src_path).getroot()
        guid_el = root.find(f"{_um('metadata')}/{_um('GUID')}")
        canonical_guid = (guid_el.text or "").strip().lower() if guid_el is not None else ""
        if not canonical_guid:
            continue
        swatches = _parse_swatches(root)
        by_canonical[canonical_guid] = (src_path.name, swatches)
        all_guids[canonical_guid] = (canonical_guid, f"{src_path.name} (<metadata>/<GUID>)")
        for sw in swatches:
            all_guids[sw.guid.lower()] = (
                canonical_guid,
                f"{src_path.name} (<swatch color_name={sw.color_name!r}>)",
            )

    return by_canonical, all_guids


def check_private_superset(
    public_files: Iterable[Path],
    private_files: Iterable[Path],
) -> list[str]:
    """Assert private <color_swatches> is a strict non-conflicting superset of public."""
    public_list = list(public_files)
    private_list = list(private_files)
    errors: list[str] = []

    for err in check_unique_guids(private_list):
        errors.append(f"private repo: {err}")

    pub_profiles, _ = _load_profile_swatches(public_list)
    priv_profiles, priv_all_guids = _load_profile_swatches(private_list)

    for pub_guid, (pub_file, pub_swatches) in sorted(pub_profiles.items()):
        # Ensure private does not assign public's canonical GUID to a swatch of another profile
        if pub_guid in priv_all_guids:
            owner_guid, loc = priv_all_guids[pub_guid]
            if owner_guid != pub_guid:
                errors.append(
                    f"Conflicting guid '{pub_guid}': public canonical {pub_file} "
                    f"collides with private {loc}"
                )

        if not pub_swatches:
            continue

        if pub_guid not in priv_profiles:
            errors.append(
                f"Private repo is missing canonical profile {pub_file} (guid='{pub_guid}')"
            )
            continue

        priv_file, priv_swatches = priv_profiles[pub_guid]
        priv_by_guid = {sw.guid.lower(): sw for sw in priv_swatches}
        pub_by_guid = {sw.guid.lower(): sw for sw in pub_swatches}
        pub_by_name = {sw.color_name.lower(): sw for sw in pub_swatches}
        pub_by_code = {sw.color_code.lower(): sw for sw in pub_swatches}

        for pub_sw in pub_swatches:
            sg = pub_sw.guid.lower()
            if sg not in priv_by_guid:
                if sg in priv_all_guids:
                    _, loc = priv_all_guids[sg]
                    errors.append(
                        f"Conflicting guid '{sg}' in {pub_file}: expected under {priv_file}, "
                        f"found in private {loc}"
                    )
                else:
                    errors.append(
                        f"Private {priv_file} is missing public swatch guid='{sg}' "
                        f"(color_name={pub_sw.color_name!r}, color_code={pub_sw.color_code!r})"
                    )
                continue

            priv_sw = priv_by_guid[sg]
            if priv_sw.color_name != pub_sw.color_name:
                errors.append(
                    f"Conflicting color_name for guid='{sg}' in {priv_file}: "
                    f"public={pub_sw.color_name!r} vs private={priv_sw.color_name!r}"
                )
            if priv_sw.color_code.lower() != pub_sw.color_code.lower():
                errors.append(
                    f"Conflicting color_code for guid='{sg}' in {priv_file}: "
                    f"public={pub_sw.color_code!r} vs private={priv_sw.color_code!r}"
                )

        for priv_sw in priv_swatches:
            sg = priv_sw.guid.lower()
            if sg in pub_by_guid:
                continue
            pname = priv_sw.color_name.lower()
            if pname in pub_by_name:
                errors.append(
                    f"Conflicting color_name {priv_sw.color_name!r} in private {priv_file}: "
                    f"guid='{sg}' conflicts with public guid='{pub_by_name[pname].guid}'"
                )
            pcode = priv_sw.color_code.lower()
            if pcode in pub_by_code:
                errors.append(
                    f"Conflicting color_code {priv_sw.color_code!r} in private {priv_file}: "
                    f"guid='{sg}' conflicts with public guid='{pub_by_code[pcode].guid}'"
                )

    return errors


def sign_file_gpg(
    file_path: Path, gpg_key: str, gpg_homedir: Path | None = None
) -> Path:
    gpg = shutil.which("gpg")
    if gpg is None:
        raise RuntimeError("gpg binary not found in PATH for --gpg-key signing")
    sig_path = file_path.with_name(f"{file_path.name}.sig")
    cmd = [gpg, "--batch", "--yes", "--armor", "--detach-sign"]
    if gpg_homedir is not None:
        cmd.extend(["--homedir", str(gpg_homedir)])
    cmd.extend(["--local-user", gpg_key, "--output", str(sig_path), str(file_path)])
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"GPG signing failed for {file_path.name}: {proc.stderr.strip()}")
    return sig_path


def project_materials(
    input_files: Iterable[Path],
    output_dir: Path,
    *,
    gpg_key: str | None = None,
    gpg_homedir: Path | None = None,
) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    for src_path in sorted(input_files, key=lambda p: p.name):
        tree = ET.parse(src_path)
        root = tree.getroot()
        swatches = _parse_swatches(root)

        if not swatches:
            dest = output_dir / src_path.name
            dest.write_bytes(_serialize_xml(root))
            written.append(dest)
            continue

        stub_path = output_dir / src_path.name
        stub_path.write_bytes(_serialize_xml(_build_abstract_stub(root)))
        written.append(stub_path)

        for swatch in swatches:
            swatch_path = output_dir / _swatch_filename(src_path.name, swatch.color_name)
            swatch_path.write_bytes(_serialize_xml(_build_swatch_profile(root, swatch)))
            written.append(swatch_path)

    written.sort(key=lambda p: p.name)
    if gpg_key:
        for xml_file in written:
            sign_file_gpg(xml_file, gpg_key, gpg_homedir)

    return written


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build-Time Legacy Projector & GUID validator for ADR-0029 fdm_materials"
    )
    parser.add_argument(
        "--input",
        "-i",
        action="append",
        required=True,
        type=Path,
        help="Input .xml.fdm_material file or directory (repeatable).",
    )
    parser.add_argument(
        "--output-dir",
        "-o",
        type=Path,
        default=None,
        help="Destination directory for projected legacy v1.3 XMLs.",
    )
    parser.add_argument(
        "--gpg-key",
        default=None,
        help="Optional GPG key ID / email to detach-sign every emitted XML (.sig).",
    )
    parser.add_argument(
        "--gpg-homedir",
        type=Path,
        default=None,
        help="Optional GPG homedir passed to gpg --homedir.",
    )
    parser.add_argument(
        "--check-unique-guids",
        action="store_true",
        help="Assert globally unique GUIDs across all canonical profiles and <swatch guid>s.",
    )
    parser.add_argument(
        "--check-private-superset",
        type=Path,
        default=None,
        metavar="PRIVATE_DIR",
        help=(
            "Assert that PRIVATE_DIR's <color_swatches> is a strict non-conflicting "
            "superset of --input (zero conflicting guid, color_name, or color_code)."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        input_files = collect_material_files(args.input)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.check_unique_guids:
        try:
            errors = check_unique_guids(input_files)
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if errors:
            for err in errors:
                print(f"error: {err}", file=sys.stderr)
            return 1

    if args.check_private_superset is not None:
        try:
            private_files = collect_material_files([args.check_private_superset])
        except FileNotFoundError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        try:
            superset_errors = check_private_superset(input_files, private_files)
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if superset_errors:
            for err in superset_errors:
                print(f"error: {err}", file=sys.stderr)
            return 1

    if args.output_dir is not None:
        try:
            project_materials(
                input_files,
                args.output_dir,
                gpg_key=args.gpg_key,
                gpg_homedir=args.gpg_homedir,
            )
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
