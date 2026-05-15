"""
Convert a "new" samplesheet CSV to the legacy/"old" format that the app imports today.

Goals
- Map new headers to old fields used by the current SQL import.
- Preserve helpful admin fields; include them as columns (they'll be captured into samples.metadata).
- Optionally set pool_id for each row, so the CSV is self-contained for API import.
- Save to the samplesheets folder (SAMPLESHEETS_ROOT) or a provided output path.

Usage
  python scripts/convert_samplesheet_new_to_old.py \
    --in Pool_20260040.hpc.csv \
    --out samplesheets/Pool_20260040.old.hpc.csv \
    --pool-id Pool_20260040

Notes
- If --out is not provided, writes to SAMPLESHEETS_ROOT (env) with suffix .old.hpc.csv.
- Header normalization is case-insensitive and whitespace-tolerant.
- samp_name: prefers new Samp_Name; falls back to Samp_ID when blank.
- gatk_grp: built from G_SPID, G_MRN, G_tag when present (pipe-separated).
"""
from __future__ import annotations

import argparse
import csv
import os
from pathlib import Path
import re
from typing import Dict, List


def _norm(s: str) -> str:
    s0 = (s or "").strip()
    return s0


def _norm_mrn(s: str | None) -> str:
    """Normalize MRN-style identifiers by removing embedded whitespace.

    Teaching note:
    - The Epic export can contain accidental spaces inside MRN fields.
    - We only apply this stricter cleanup to the MRN components used when
      composing Samp_ID/GATK group identifiers, so unrelated free-text fields
      keep their original spacing.
    """
    return re.sub(r"\s+", "", (s or "").strip())


def _norm_key(k: str) -> str:
    k0 = (k or "").strip().lower()
    for ch in [" ", "-", ".", "\t"]:
        k0 = k0.replace(ch, "_")
    return k0


def _join_id(a: str | None, b: str | None, c: str | None, clean_first: bool = True) -> str:
    a0 = (a or "").strip()
    if clean_first:
        a0 = a0.replace("-", "")
    b0 = (b or "").strip()
    c0 = (c or "").strip()
    parts = [p for p in [a0, b0, c0] if p != ""]
    return "-".join(parts)


def convert_rows(
    new_rows: List[Dict[str, str]],
    pool_id: str | None = None,
    default_tag: str | None = None,
) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []

    for r in new_rows:
        # Source fields (normalized keys)
        g_spid = r.get("g_spid")
        g_mrn = _norm_mrn(r.get("g_mrn"))
        g_tag = r.get("g_tag")
        gatk_grp = _join_id(g_spid, g_mrn, g_tag, clean_first=True)

        # Compose sample id/name from Samp_ID,S_MRN,S_tag with cleaning
        samp_id_comp = _join_id(r.get("samp_id"), _norm_mrn(r.get("s_mrn")), r.get("s_tag"), clean_first=True)

        # Output row with exact requested headers
        # Determine tag; if blank, optionally fill with default_tag (e.g., selected pipeline type)
        tag_val = _norm(r.get("tag"))
        if (tag_val == "") and default_tag:
            tag_val = default_tag

        row: Dict[str, str] = {
            "proj_id": pool_id or "",
            "samp_id": samp_id_comp,
            "samp_name": samp_id_comp,
            "run_id": _norm(r.get("run_id") or r.get("run__id") or r.get("run")),
            "pool_id": pool_id or "",
            "index_id": _norm(r.get("index_id")),
            "index": _norm(r.get("index")),
            "index2": _norm(r.get("index2")),
            "lane": _norm(r.get("lane")),
            "seq_plat": _norm(r.get("seq_plat") or r.get("seq_platform")),
            "seq_type": _norm(r.get("seq_type")),
            "target_bed": _norm(r.get("target_bed")),
            "gatk_grp": gatk_grp,
            "vpanel": _norm(r.get("vpanel")),
            "umi": _norm(r.get("umi")),
            "tag": tag_val,
            "tumour_type": _norm(r.get("tumour_type")),
            "trial_name": _norm(r.get("trial_name")),
            "tumour_content": _norm(r.get("tumour_content")),
            "reservation": _norm(r.get("reservation")),
            "collaborator": _norm(r.get("collaborator")),
            "gender": _norm(r.get("gender")),
            "specimensourcedescription": _norm(
                r.get("specimensourcedescription")
                or r.get("specimen_source_description")
                or r.get("specimensource_description")
            ),
        }
        out.append(row)

    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Convert new samplesheet CSV to old format")
    ap.add_argument("--in", dest="inp", required=True, help="Path to new-format CSV")
    ap.add_argument("--out", dest="out", default=None, help="Output CSV path; defaults to SAMPLESHEETS_ROOT/<name>.old.hpc.csv")
    ap.add_argument("--pool-id", dest="pool_id", default=None, help="Pool_ID to embed as pool_id column in output")
    args = ap.parse_args()

    in_path = Path(args.inp)
    if not in_path.exists():
        raise SystemExit(f"Input not found: {in_path}")

    # Read new CSV with header normalization and keep original ordering for reading
    rows: List[Dict[str, str]] = []
    with in_path.open("r", newline="", encoding="utf-8-sig") as fh:
        rdr = csv.DictReader(fh)
        for rec in rdr:
            normed = { _norm_key(k): (v if v is not None else "") for k, v in (rec or {}).items() }
            rows.append(normed)

    out_rows = convert_rows(rows, pool_id=args.pool_id)

    # Decide output path
    out_path = args.out
    if not out_path:
        root = os.getenv("SAMPLESHEETS_ROOT") or str(Path("samplesheets").resolve())
        base = in_path.name
        # swap .hpc.csv -> .old.hpc.csv, otherwise just append .old.hpc.csv
        if base.lower().endswith(".hpc.csv"):
            out_name = base[:-8] + ".old.hpc.csv"
        else:
            out_name = base + ".old.hpc.csv"
        out_path = str(Path(root) / out_name)

    outp = Path(out_path)
    outp.parent.mkdir(parents=True, exist_ok=True)

    # Column order (matching importer expectations + admin fields)
    fieldnames = [
        "proj_id","samp_id","samp_name","run_id","pool_id","index_id","index","index2",
        "seq_plat","seq_type","target_bed","gatk_grp","vpanel","umi","tag","tumour_type",
        "trial_name","tumour_content","reservation","collaborator","gender","specimensourcedescription","lane",
    ]

    # Ensure fieldnames cover all keys (some may be missing); DictWriter will handle missing keys
    with outp.open("w", newline="", encoding="utf-8") as fh:
        wr = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        wr.writeheader()
        for r in out_rows:
            wr.writerow(r)

    print(f"Wrote old-format CSV: {outp}")


if __name__ == "__main__":
    main()
