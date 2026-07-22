from __future__ import annotations

from pathlib import Path
import xml.etree.ElementTree as ET


def strip_xml_namespace(tag: str) -> str:
    """Return an XML tag name without its namespace.

    Teaching note:
    - Illumina XML files may include namespaces depending on instrument/software
      version. Stripping the namespace lets callers search by the meaningful
      local tag name without caring about the exact XML dialect.
    """
    return tag.split("}", 1)[-1] if "}" in tag else tag


def parse_reagent_kit_from_run_parameters(path: Path) -> str | None:
    """Read the reagent consumable name from an Illumina RunParameters.xml file."""
    try:
        root = ET.parse(str(path)).getroot()
    except Exception:
        return None

    for consumable_info in root.iter():
        if strip_xml_namespace(consumable_info.tag) != "ConsumableInfo":
            continue

        consumable_type = None
        consumable_name = None
        for child in list(consumable_info):
            child_tag = strip_xml_namespace(child.tag)
            text = (child.text or "").strip()
            if child_tag == "Type" and text:
                consumable_type = text
            elif child_tag == "Name" and text:
                consumable_name = text

        if consumable_type == "Reagent" and consumable_name:
            return consumable_name

    return None


def parse_reagent_kit_for_run(run_root: Path, run_name: str) -> str | None:
    """Convenience wrapper for /data/runs/<run_name>/RunParameters.xml."""
    return parse_reagent_kit_from_run_parameters(run_root / run_name / "RunParameters.xml")
