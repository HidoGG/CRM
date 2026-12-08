"""Limpieza única de los links de las ofertas ya guardadas (tanda 2).

Dos pasos, a propósito:
  1) Prueba en seco (por defecto): revisa cada link y guarda el plan en
     respaldos/plan_links_<fecha>.json + un resumen legible. NO modifica nada.
       backend/.venv/Scripts/python.exe tools/clean_offer_links.py
  2) Aplicar ESE plan (sin volver a revisar, para que se aplique exactamente lo
     que se mostró). Antes: tools/backup_db.py.
       backend/.venv/Scripts/python.exe tools/clean_offer_links.py --apply respaldos/plan_links_<fecha>.json

Qué entra:
  - Links de ofertas de internet ('internet' / 'both') en Resultados o Mis
    postulaciones. Las descartadas por el usuario NO se tocan (ej. Tecpetrol).
    Los links de Gmail no se abren nunca.
  - Ofertas con nota D/F sin postular, en Resultados o descartadas → status
    'archived' (archivada, distinto de descartada).
Cada cambio guarda el link viejo en url_previous: se puede volver atrás.
Cada UPDATE exige que la fila siga como estaba en el plan; si cambió, se saltea.
"""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
load_dotenv(ROOT / "backend" / ".env")

import psycopg  # noqa: E402

from modules import offer_links  # noqa: E402
from modules.job_search import url_key  # noqa: E402

LINK_SQL = """
    SELECT id, status, origin, score, title, company, url, url_verified
    FROM job_offers
    WHERE origin IN ('internet', 'both') AND status IN ('result', 'saved')
    ORDER BY id
"""
ARCHIVE_SQL = """
    SELECT id, status, score, title, company
    FROM job_offers
    WHERE score IN ('D', 'F') AND status IN ('result', 'dismissed')
      AND application_status IS NULL
    ORDER BY id
"""


def _connect():
    url = os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")
    # Nunca SET SESSION contra el pool (ver CLAUDE.md): read_only va por transacción.
    return psycopg.connect(url, prepare_threshold=None)


def dry_run() -> Path:
    with _connect() as conn:
        conn.read_only = True
        cur = conn.execute(LINK_SQL)
        cols = [d.name for d in cur.description]
        offers = [dict(zip(cols, r)) for r in cur.fetchall()]
        cur = conn.execute(ARCHIVE_SQL)
        cols = [d.name for d in cur.description]
        to_archive = [dict(zip(cols, r)) for r in cur.fetchall()]

    archive_ids = {o["id"] for o in to_archive}
    offers = [o for o in offers if o["id"] not in archive_ids]
    checks = offer_links.assess_many([(o["url"], o["title"], bool(o["url_verified"])) for o in offers])

    links = []
    for o, c in zip(offers, checks):
        links.append({
            "id": o["id"], "status": o["status"], "title": o["title"], "company": o["company"],
            "old_url": o["url"], "old_verified": bool(o["url_verified"]),
            "new_url": c["url"], "url_previous": c["url_previous"],
            "link_status": c["link_status"], "link_note": c["link_note"],
        })
    plan = {"created_at": datetime.now(timezone.utc).isoformat(), "links": links,
            "archive": [{"id": o["id"], "old_status": o["status"], "score": o["score"],
                         "title": o["title"], "company": o["company"]} for o in to_archive]}

    out = ROOT / "respaldos"
    out.mkdir(exist_ok=True)
    path = out / f"plan_links_{datetime.now().strftime('%Y-%m-%d_%H%M')}.json"
    path.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")

    print("\n== Links ==")
    for l in links:
        action = ("se saca el link (queda guardado)" if l["old_url"] and not l["new_url"]
                  else "sin link" if not l["old_url"] else "se deja el link")
        print(f"#{l['id']:>3} [{l['status']}] {l['title'][:45]} — {l['company'][:20]}")
        print(f"      {l['old_url'] or '(sin link)'}")
        print(f"      → {l['link_status']}: {action}. {l['link_note']}")
    print("\n== Archivar (nota D/F) ==")
    for a in plan["archive"]:
        print(f"#{a['id']:>3} [{a['old_status']} → archived] nota {a['score']}: {a['title'][:50]} — {a['company'][:20]}")
    print(f"\nPlan guardado (no se modificó nada): {path}")
    return path


def apply(plan_path: str) -> None:
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    done = skipped = 0
    with _connect() as conn:
        with conn.transaction():
            for l in plan["links"]:
                res = conn.execute("""
                    UPDATE job_offers SET
                        url = %(new_url)s, url_key = %(ukey)s,
                        url_previous = COALESCE(%(url_previous)s, url_previous),
                        link_status = %(link_status)s, link_note = %(link_note)s,
                        link_checked_at = %(now)s,
                        url_verified = %(verified)s
                    WHERE id = %(id)s AND url IS NOT DISTINCT FROM %(old_url)s
                      AND status IN ('result', 'saved')
                """, {**l, "ukey": url_key(l["new_url"]), "now": now,
                      "verified": l["link_status"] == offer_links.CONFIRMADO})
                done += res.rowcount
                skipped += 1 - res.rowcount
            for a in plan["archive"]:
                res = conn.execute("""
                    UPDATE job_offers SET status = 'archived', updated_at = %(now)s
                    WHERE id = %(id)s AND status = %(old_status)s AND application_status IS NULL
                """, {**a, "now": now})
                done += res.rowcount
                skipped += 1 - res.rowcount
    print(f"Aplicado: {done} cambios · salteados (la oferta cambió desde el plan): {skipped}")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--apply":
        apply(sys.argv[2])
    elif len(sys.argv) == 1:
        dry_run()
    else:
        print(__doc__)
        sys.exit(1)
