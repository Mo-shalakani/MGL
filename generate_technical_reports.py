#!/usr/bin/env python3
"""
Generate technical reports for a pool by invoking an Apptainer/Singularity
container that runs the R renderer. Intended to be executed on the server
that has Apptainer/Singularity installed.

Usage:
  ./generate_technical_reports.py POOL_ID [--genome grch38] [--sample-id SAMPLE]

Behavior:
- Connects to the MarsGenLab database using DATABASE_URL.
- Selects samples in the pool marked as "technical" (samples.external = TRUE).
- Fetches per-sample VAF from mdx.vpanels and passes it to the renderer.
- For each sample, derives identifiers and invokes:

    apptainer exec -B /mnt/:/mnt/ \
      /mnt/data/7.resources/software/containers/tech-report/tech-report_v1.0.sif \
      /mnt/software/5.git_repos/tech-report/render_report.R \
      --sampleID <SAMP_ID> \
      --gatkgrp <SAMP_ID> \
      --pool <POOL> \
      --panel <PANEL> \
      --vpanel <VPANEL> \
      --vaf_filter <VAF_FILTER> \
      --genome <GENOME> \
      --filename <SAMP_ID>

Configuration via environment variables (server-side):
- DATABASE_URL        (required)  e.g., postgresql://user:pass@host:5432/mdx
- APPTAINER_BIN       default: apptainer (or singularity)
- APPTAINER_BIND      default: /mnt/:/mnt/
- TECH_SIF_PATH       default: /mnt/data/7.resources/software/containers/tech-report/tech-report_v1.0.sif
- TECH_R_SCRIPT       default: /mnt/software/5.git_repos/tech-report/render_report.R
- DRY_RUN             if set, print commands but do not execute

Exit codes:
  0  all invocations succeeded
  1  some invocations failed (details printed)
  64 usage error
  66 missing DB URL
"""
from __future__ import annotations
import os
import argparse
import shlex
import subprocess
import sys
import json as _json
import re

def _e(name, default=None):
    v = os.getenv(name)
    return v if v is not None else (default or "")


def _parse_args(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(
        prog="generate_technical_reports.py",
        description="Generate technical reports for all technical samples in a pool.",
    )
    parser.add_argument("pool_id", help="Pool code, e.g. Pool_20260040")
    parser.add_argument(
        "--genome",
        default="grch38",
        help="Genome build passed to render_report.R (default: grch38)",
    )
    parser.add_argument(
        "--sample-id",
        default="",
        help="Optional sample identifier to process only one technical sample",
    )
    return parser.parse_args(argv)


def main():
    args = _parse_args()
    pool = args.pool_id.strip()
    genome = (args.genome or "").strip() or "grch38"
    sample_filter = (args.sample_id or "").strip()
    if not pool:
        print("POOL_ID is required", file=sys.stderr)
        return 64

    db_url = _e("DATABASE_URL")
    if not db_url:
        print("ERROR: DATABASE_URL must be set", file=sys.stderr)
        return 66

    try:
        from sqlalchemy import create_engine, text
    except Exception as e:
        print("ERROR: SQLAlchemy not available: {}".format(e), file=sys.stderr)
        return 66

    # Driver fallback: prefer psycopg3, else allow default (often psycopg2)
    candidates = []
    if db_url.startswith("postgresql://") and "+" not in db_url.split("://", 1)[1]:
        candidates = [
            "postgresql+psycopg://" + db_url[len("postgresql://"):],
            db_url,
        ]
    else:
        candidates = [db_url]

    engine = None
    last_err = None
    for url in candidates:
        try:
            engine = create_engine(url)
            # quick connect test
            with engine.connect() as _c:
                pass
            break
        except Exception as e:
            last_err = e
            engine = None
            continue
    if engine is None:
        print("ERROR: Failed to connect with SQLAlchemy: {}".format(last_err), file=sys.stderr)
        return 66

    # Resolve pool id for audit association
    pool_id = None
    with engine.begin() as conn:
        row = conn.execute(text("SELECT id FROM mdx.pools WHERE pool_code = :pool"), {"pool": pool}).mappings().first()
        if row:
            pool_id = int(row["id"])

    # Resolve technical samples for this pool with vpanel info
    sql = (
        """
        SELECT s.id, s.molecular_sample_id, s.ngs_sample_name, s.target_bed,
               s.vpanel AS vpanel_text, s.vpanel_id, vp.name AS vp_name, vp.version AS vp_version,
               vp.vaf AS vp_vaf
        FROM mdx.samples s
        LEFT JOIN mdx.vpanels vp ON vp.id = s.vpanel_id
        JOIN mdx.pools p ON p.id = s.pool_id
        WHERE p.pool_code = :pool AND s.external = TRUE
        ORDER BY s.id
        """
    )

    with engine.begin() as conn:
        rows = [dict(r._mapping) for r in conn.execute(text(sql), {"pool": pool}).all()]
        # Fallback VAF maps for samples without vpanel_id.
        # - label map: exact panel token (e.g. RMH200Solidv3) -> vaf
        # - base map: latest per panel_base (RMH200Solid/Haemonc) -> vaf
        vaf_rows = conn.execute(
            text(
                """
                SELECT panel_base, name, version, vaf, updated_at, id
                FROM mdx.vpanels
                WHERE panel_base IN ('RMH200Solid', 'Haemonc')
                ORDER BY panel_base, version DESC NULLS LAST, updated_at DESC, id DESC
                """
            )
        ).mappings().all()
    panel_vaf_label_map = {}
    panel_vaf_base_map = {}
    for vr in vaf_rows:
        base = (vr.get("panel_base") or "").strip()
        if not base:
            continue
        try:
            sval = str(vr.get("vaf")).strip()
            if not sval:
                continue
        except Exception:
            continue
        name = (vr.get("name") or "").strip().replace(" ", "")
        ver = (vr.get("version") or "").strip()
        if name and ver:
            panel_vaf_label_map[f"{name}v{ver}".lower()] = sval
        elif name:
            panel_vaf_label_map[name.lower()] = sval
        if base not in panel_vaf_base_map:
            panel_vaf_base_map[base] = sval

    if not rows:
        print("No technical samples found for {}".format(pool))
        return 0

    apptainer = _e("APPTAINER_BIN", "apptainer")
    bind = _e("APPTAINER_BIND", "/mnt/:/mnt/")
    sif = _e(
        "TECH_SIF_PATH",
        "/mnt/data/7.resources/software/containers/tech-report/tech-report_v1.0.sif",
    )
    # Rscript binary inside the container and the path to the render script
    rbin = _e("TECH_RSCRIPT_BIN", "Rscript")
    rscript = _e("TECH_R_SCRIPT", "/mnt/software/5.git_repos/tech-report/render_report.R")
    dry = bool(_e("DRY_RUN", ""))

    def choose_sid(r):
        return (
            (r.get("molecular_sample_id") or "").strip()
            or (r.get("ngs_sample_name") or "").strip()
            or str(r.get("id"))
        )

    if sample_filter:
        wanted = sample_filter.lower()
        rows = [r for r in rows if choose_sid(r).strip().lower() == wanted]
        if not rows:
            print(
                "No technical sample matched '{}' in {}".format(sample_filter, pool),
                file=sys.stderr,
            )
            return 1

    def vpanel_label(r):
        name = (r.get("vp_name") or "").strip()
        ver = (r.get("vp_version") or "").strip()
        txt = (r.get("vpanel_text") or "").strip()
        label = ""
        if name and ver:
            label = "{}v{}".format(name, ver)
        else:
            # If the free-text vpanel already contains a version suffix, keep it
            if re.search(r"(?i)\bv\d", txt):
                label = txt
            else:
                # If we have a name without spaces and a version, join; otherwise fall back to txt
                if name and ver:
                    label = "{}v{}".format(name, ver)
                else:
                    label = txt
        # Remove spaces to ensure a joined piece of text
        label = re.sub(r"\s+", "", label)
        if not label:
            # Fallback for samples with no explicit vpanel selected.
            label = re.sub(r"\s+", "", (r.get("target_bed") or "").strip())
        return label

    def _target_bed_base(raw):
        v = (raw or "").strip()
        if not v:
            return None
        m = re.match(r"(?i)^(rmh200solid|rmh200|haemonc)\s*(?:v\s*[0-9]+(?:\.[0-9]+)?)?\s*$", v)
        if not m:
            return None
        base = (m.group(1) or "").lower()
        if base in ("rmh200solid", "rmh200"):
            return "RMH200Solid"
        if base == "haemonc":
            return "Haemonc"
        return None

    def _panel_label_key(raw):
        v = re.sub(r"\s+", "", (raw or "").strip())
        if not v:
            return None
        # Normalize RMH aliases so rmh200 == rmh200solid.
        m = re.match(r"(?i)^(rmh200solid|rmh200|haemonc)(?:v([0-9]+(?:\.[0-9]+)?))?$", v)
        if m:
            base = (m.group(1) or "").lower()
            ver = (m.group(2) or "").strip()
            name = "RMH200Solid" if base in ("rmh200solid", "rmh200") else "Haemonc"
            return f"{name}v{ver}".lower() if ver else name.lower()
        return v.lower()

    def _parse_rmh_haemonc_label(raw):
        """Parse RMH200Solid/Haemonc labels into (base, version_token).

        Examples:
        - RMH200Solidv3.0 -> ("RMH200Solid", "3.0")
        - Haemoncv3 -> ("Haemonc", "3")
        - Other panels -> (None, None)
        """
        txt = re.sub(r"\s+", "", (raw or "").strip())
        if not txt:
            return None, None
        m = re.match(r"(?i)^(rmh200solid|rmh200|haemonc)(?:v([0-9]+(?:\.[0-9]+)?))?$", txt)
        if not m:
            return None, None
        raw_base = (m.group(1) or "").lower()
        base = "RMH200Solid" if raw_base in ("rmh200solid", "rmh200") else "Haemonc"
        ver = (m.group(2) or "").strip() or None
        return base, ver

    def _compact_version_token(ver):
        """Convert x.0 style versions to x (e.g. 3.0 -> 3)."""
        if not ver:
            return None
        v = str(ver).strip()
        if re.fullmatch(r"[0-9]+(?:\.0+)", v):
            return v.split(".", 1)[0]
        return v

    def _normalize_panel_vpanel_pair(panel, vpanel):
        """Normalize only same-base RMH/Haemonc panel-vpanel pairs.

        Teaching note:
        - We intentionally scope normalization to same-base pairs so unrelated
          panel/vpanel combinations keep their original tokens.
        - For these pairs we compact trailing '.0' versions (v3.0 -> v3).
        """
        p_base, p_ver = _parse_rmh_haemonc_label(panel)
        v_base, v_ver = _parse_rmh_haemonc_label(vpanel)
        if not p_base or not v_base or p_base != v_base:
            return panel, vpanel
        p_out = f"{p_base}v{_compact_version_token(p_ver)}" if p_ver else p_base
        v_out = f"{v_base}v{_compact_version_token(v_ver)}" if v_ver else v_base
        return p_out, v_out

    def _normalize_tech_report_panel_token(raw):
        """Apply renderer-specific token normalization for known panel aliases.

        Teaching note:
        - Keep this normalization local to the technical reporting script so we
          do not silently change panel/vpanel conventions elsewhere in the app.
        - Operations want Haemonc v3 and v3.1 to resolve to the same renderer
          token: ``Haemoncv3``.
        """
        txt = re.sub(r"\s+", "", (raw or "").strip())
        if not txt:
            return txt
        if re.fullmatch(r"(?i)haemoncv(?:3|3\.1)", txt):
            return "Haemoncv3"
        return txt

    def vaf_filter_value(r):
        # Teaching note: vaf is stored as NUMERIC in PostgreSQL and may come back
        # as Decimal; convert to a plain decimal string for CLI argument passing.
        raw = r.get("vp_vaf")
        if raw is not None:
            s = str(raw).strip()
            if s:
                return s
        for raw_lbl in (r.get("vpanel_text"), r.get("target_bed")):
            key = _panel_label_key(raw_lbl)
            if key and key in panel_vaf_label_map:
                s = str(panel_vaf_label_map[key]).strip()
                if s:
                    return s
        base = _target_bed_base(r.get("target_bed"))
        if base and base in panel_vaf_base_map:
            s = str(panel_vaf_base_map[base]).strip()
            return s or None
        return None

    ok = 0
    fail = 0
    results = []
    for r in rows:
        sid = choose_sid(r)
        panel = (r.get("target_bed") or "").strip()
        vpanel = vpanel_label(r)
        panel, vpanel = _normalize_panel_vpanel_pair(panel, vpanel)
        panel = _normalize_tech_report_panel_token(panel)
        vpanel = _normalize_tech_report_panel_token(vpanel)
        vaf_filter = vaf_filter_value(r)
        if vaf_filter is None:
            fail += 1
            sys.stderr.write(
                "[ERROR] {}: missing vpanel VAF (sample.vpanel_id={})\n".format(
                    sid, r.get("vpanel_id")
                )
            )
            results.append(
                {
                    "sample": sid,
                    "panel": panel,
                    "vpanel": vpanel,
                    "vaf_filter": None,
                    "genome": genome,
                    "genelist_ok": False,
                    "returncode": 1,
                    "stdout": "",
                    "stderr": "MISSING_VAF",
                }
            )
            continue

        cmd = [
            apptainer,
            "exec",
            "-B",
            bind,
            sif,
            rbin,
            rscript,
            "--sampleID",
            sid,
            "--gatkgrp",
            sid,
            "--pool",
            pool,
            "--panel",
            panel,
            "--vpanel",
            vpanel,
            "--vaf_filter",
            vaf_filter,
            "--genome",
            genome,
            "--filename",
            sid,
        ]
        print("Running:", " ".join(shlex.quote(x) for x in cmd))
        if dry:
            ok += 1
            continue
        try:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
            )
            rc = proc.returncode
            if rc == 0:
                ok += 1
            else:
                fail += 1
                sys.stderr.write("[ERROR] {}: rc={}\n".format(sid, rc))
                if proc.stdout:
                    sys.stderr.write(proc.stdout[-1000:] + "\n")
                if proc.stderr:
                    sys.stderr.write(proc.stderr[-1000:] + "\n")
            results.append(
                {
                    "sample": sid,
                    "panel": panel,
                    "vpanel": vpanel,
                    "vaf_filter": vaf_filter,
                    "genome": genome,
                    "genelist_ok": True,
                    "returncode": rc,
                }
            )
            # Keep successful audit rows compact; include logs only on failure.
            if rc != 0 and results:
                results[-1]["stdout"] = (proc.stdout or "")[-1000:]
                results[-1]["stderr"] = (proc.stderr or "")[-1000:]
        except Exception as e:
            fail += 1
            sys.stderr.write("[EXCEPTION] {}: {}\n".format(sid, e))
            results.append(
                {
                    "sample": sid,
                    "panel": panel,
                    "vpanel": vpanel,
                    "vaf_filter": vaf_filter,
                    "genome": genome,
                    "genelist_ok": False,
                    "returncode": 1,
                    "stdout": "",
                    "stderr": "EXCEPTION: {}".format(e),
                }
            )

    print("Summary: ok={} fail={} total={}".format(ok, fail, ok + fail))

    # Write structured audit log with per-sample status so UI can render status table
    try:
        det = {
            "action": "tech_reports",
            "pool_code": pool,
            "genome": genome,
            "sample_filter": sample_filter or None,
            "only_external": True,
            "results": results,
            "summary": {"ok": ok, "fail": fail, "total": ok + fail},
        }
        with engine.begin() as conn:
            if pool_id is not None:
                conn.execute(
                    text(
                        "INSERT INTO mdx.audit_logs (entity_type, entity_id, action, details) "
                        "VALUES ('pool', :pid, 'format_reports', CAST(:det AS jsonb))"
                    ),
                    {"pid": pool_id, "det": _json.dumps(det)},
                )
    except Exception as e:
        # Do not fail the script if audit insert fails; just report and continue
        sys.stderr.write("[WARN] Failed to write audit log: {}\n".format(e))
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
