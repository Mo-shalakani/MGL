#!/usr/bin/env python3
"""
Simple CLI to manage vpanels (activate/deactivate, list, set VAF).

Teaching note:
- Reuses the app's DB session + config to avoid duplicate connection logic.
- Demonstrates a tiny, dependency-free CLI via argparse.
"""
from __future__ import annotations

import argparse
import sys
from typing import Optional

from sqlalchemy import text

sys.path.append(".")  # allow running from repo root
from app.db import SessionLocal  # noqa: E402


def cmd_list(active: Optional[bool]) -> int:
    with SessionLocal() as db:
        where = []
        params = {}
        if active is not None:
            where.append("active = :active")
            params["active"] = active
        wsql = (" WHERE " + " AND ".join(where)) if where else ""
        rows = db.execute(
            text(
                f"""
                SELECT v.id, v.code, COALESCE(v.name, v.code) AS name, v.vaf, v.active,
                       COALESCE(cardinality(v.genes),0) AS gene_count,
                       v.allowed_panels
                FROM mdx.vpanels v
                {wsql}
                ORDER BY v.active DESC, v.code
                """
            ),
            params,
        ).mappings().all()
        for r in rows:
            status = "active" if r["active"] else "inactive"
            ap = ",".join(r.get("allowed_panels") or [])
            print(f"{r['code']:20}  vaf={r['vaf']:.3f}  genes={r['gene_count']:3}  ap=[{ap}]  {status}")
    return 0


def cmd_set_active(code: str, value: bool) -> int:
    with SessionLocal() as db:
        res = db.execute(text("UPDATE mdx.vpanels SET active=:a WHERE code=:c"), {"a": value, "c": code})
        if res.rowcount == 0:
            print("No such vpanel code", code, file=sys.stderr)
            return 1
        db.commit()
        print(("Activated" if value else "Deactivated"), code)
    return 0


def cmd_set_vaf(code: str, vaf: float) -> int:
    if not (0.0 <= vaf <= 1.0):
        print("VAF must be between 0 and 1", file=sys.stderr)
        return 2
    with SessionLocal() as db:
        res = db.execute(text("UPDATE mdx.vpanels SET vaf=:v WHERE code=:c"), {"v": vaf, "c": code})
        if res.rowcount == 0:
            print("No such vpanel code", code, file=sys.stderr)
            return 1
        db.commit()
        print("Updated VAF for", code, "to", vaf)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Manage variant panels (vpanels)")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="List vpanels")
    p_list.add_argument("--active", choices=["true", "false"], help="Filter by active state", default=None)

    p_act = sub.add_parser("activate", help="Activate a vpanel by code")
    p_act.add_argument("code")

    p_deact = sub.add_parser("deactivate", help="Deactivate a vpanel by code")
    p_deact.add_argument("code")

    p_vaf = sub.add_parser("set-vaf", help="Update VAF for a vpanel")
    p_vaf.add_argument("code")
    p_vaf.add_argument("vaf", type=float)

    args = p.parse_args(argv)

    if args.cmd == "list":
        af = None
        if args.active is not None:
            af = True if args.active == "true" else False
        return cmd_list(af)
    if args.cmd == "activate":
        return cmd_set_active(args.code, True)
    if args.cmd == "deactivate":
        return cmd_set_active(args.code, False)
    if args.cmd == "set-vaf":
        return cmd_set_vaf(args.code, args.vaf)
    p.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
