"""Limpieza única de ofertas (dic. 2026): claves con alias de empresa,
repetidas y tarjetas que no son ofertas.

Igual que los otros: prueba en seco → plan en respaldos/plan_dupes_<fecha>.json;
aplicar ESE plan con --apply (antes: tools/backup_db.py).
    backend/.venv/Scripts/python.exe tools/clean_offer_duplicates.py
    backend/.venv/Scripts/python.exe tools/clean_offer_duplicates.py --apply respaldos/plan_dupes_<fecha>.json

Qué hace (sin IA, no borra nada):
  1. Recalcula dedupe_key con offer_text.company_key ("Schlumberger" = "SLB").
  2. Si dos ofertas de Resultados quedan con la misma clave, deja una y la otra
     pasa a 'archived' con auto_reason='repetida'. Se queda la que el usuario
     tocó (guardada / con postulación), si no la que tiene link directo de la
     empresa (no Indeed), si no la más vieja.
  3. Tarjetas de Gmail que eran el aviso "Se ha activado tu alerta…" →
     'archived' con auto_reason='no_es_oferta'.
"""
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
load_dotenv(ROOT / "backend" / ".env")

import psycopg  # noqa: E402

from modules import offer_text  # noqa: E402
from modules.gmail_alerts import _NOT_ALERT_SUBJECT  # noqa: E402
from modules.job_search import dedupe_key  # noqa: E402

SQL = """
    SELECT id, status, application_status, origin, company, title, url, source, dedupe_key, created_at
    FROM job_offers ORDER BY id
"""


def _connect():
    url = os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")
    # Nunca SET SESSION contra el pool (ver CLAUDE.md): read_only va por transacción.
    return psycopg.connect(url, prepare_threshold=None)


def _keep_rank(o: dict) -> tuple:
    touched = o["status"] == "saved" or (o["application_status"] or "pendiente") != "pendiente"
    direct = bool(o["url"]) and "indeed." not in (o["url"] or "")
    return (not touched, not direct, o["created_at"], o["id"])


def build_plan(rows: list[dict]) -> list[dict]:
    plan = []
    for o in rows:
        new_key = dedupe_key(o["company"], o["title"])
        if new_key != o["dedupe_key"]:
            plan.append({"id": o["id"], "kind": "clave", "old_key": o["dedupe_key"], "set": {"dedupe_key": new_key},
                         "title": o["title"], "company": o["company"]})
        o["new_key"] = new_key

    not_offers = {o["id"] for o in rows
                  if o["origin"] == "gmail" and o["status"] == "result"
                  and _NOT_ALERT_SUBJECT.search(offer_text.plain(o["title"]))}
    for o in rows:
        if o["id"] in not_offers:
            plan.append({"id": o["id"], "kind": "no_es_oferta", "old_status": o["status"],
                         "set": {"status": "archived", "auto_reason": "no_es_oferta"},
                         "title": o["title"], "company": o["company"]})

    groups = defaultdict(list)
    for o in rows:
        if o["id"] not in not_offers and o["status"] in ("result", "saved"):
            groups[o["new_key"]].append(o)
    for key, items in groups.items():
        if len(items) < 2:
            continue
        keep, *extra = sorted(items, key=_keep_rank)
        for o in extra:
            if o["status"] != "result":
                continue  # una guardada nunca se archiva sola
            plan.append({"id": o["id"], "kind": "repetida", "old_status": o["status"], "keep": keep["id"],
                         "set": {"status": "archived", "auto_reason": "repetida"},
                         "title": o["title"], "company": o["company"]})
    return plan


def dry_run() -> Path:
    with _connect() as conn:
        conn.read_only = True
        cur = conn.execute(SQL)
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    plan = build_plan(rows)
    out = ROOT / "respaldos"
    out.mkdir(exist_ok=True)
    path = out / f"plan_dupes_{datetime.now().strftime('%Y-%m-%d_%H%M')}.json"
    path.write_text(json.dumps({"created_at": datetime.now(timezone.utc).isoformat(), "updates": plan},
                               ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    by_kind = defaultdict(int)
    for p in plan:
        by_kind[p["kind"]] += 1
        if p["kind"] == "repetida":
            print(f"  repetida: #{p['id']} {p['company']} — {p['title'][:60]} (queda la #{p['keep']})")
        elif p["kind"] == "no_es_oferta":
            print(f"  no es oferta: #{p['id']} {p['title'][:70]}")
    print(f"\nClaves recalculadas: {by_kind['clave']} · repetidas: {by_kind['repetida']} · "
          f"no son ofertas: {by_kind['no_es_oferta']}")
    print(f"Plan guardado (no se modificó nada): {path}")
    return path


def apply(plan_path: str) -> None:
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    done = skipped = 0
    with _connect() as conn:
        with conn.transaction():
            for p in plan["updates"]:
                if p["kind"] == "clave":
                    res = conn.execute("UPDATE job_offers SET dedupe_key = %(k)s WHERE id = %(id)s "
                                       "AND dedupe_key IS NOT DISTINCT FROM %(old)s",
                                       {"k": p["set"]["dedupe_key"], "id": p["id"], "old": p["old_key"]})
                else:
                    res = conn.execute("UPDATE job_offers SET status = %(s)s, auto_reason = %(r)s, updated_at = %(now)s "
                                       "WHERE id = %(id)s AND status = %(old)s",
                                       {"s": p["set"]["status"], "r": p["set"]["auto_reason"], "now": now,
                                        "id": p["id"], "old": p["old_status"]})
                done += res.rowcount
                skipped += 1 - res.rowcount
    print(f"Aplicado: {done} cambios · salteados (cambiaron desde el plan): {skipped}")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--apply":
        apply(sys.argv[2])
    elif len(sys.argv) == 1:
        dry_run()
    else:
        print(__doc__)
        sys.exit(1)
