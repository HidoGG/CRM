"""Reparación única de las ofertas ya guardadas (tanda 3: lectores de Gmail).

Dos pasos, igual que clean_offer_links.py:
  1) Prueba en seco (por defecto): arma el plan en respaldos/plan_gmail_<fecha>.json
     y lo muestra. NO modifica nada.
       backend/.venv/Scripts/python.exe tools/repair_gmail_offers.py
  2) Aplicar ESE plan. Antes: tools/backup_db.py.
       backend/.venv/Scripts/python.exe tools/repair_gmail_offers.py --apply respaldos/plan_gmail_<fecha>.json

No vuelve a leer ningún mail (eso solo lo hace el servidor): corrige con reglas
fijas lo que ya está guardado.
  - Campos corridos: Bumeran "Nuevo" como puesto; Halliburton con el puesto en el
    lugar o el lugar pegado al puesto; Indeed "Empresa · lugar".
  - Palabras clave: recalcula keyword_score de las ofertas solo-Gmail.
  - dedupe_key: lo recalcula para TODAS con la regla nueva (núcleo del puesto).
  - Otra zona: oferta solo-Gmail en Resultados que es de otra zona → 'archived'.
  - Duplicadas internet ↔ Gmail (misma empresa + núcleo del puesto): queda la de
    internet con los dos sellos (origin 'both' + datos del mail); la de Gmail
    pasa a 'archived'. Solo si la de Gmail está en Resultados y sin postular.
Nunca toca las descartadas por el usuario (ej. Tecpetrol #5).
Cada UPDATE exige que la fila siga como en el plan; si cambió, se saltea.
"""
import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
load_dotenv(ROOT / "backend" / ".env")

import psycopg  # noqa: E402

from modules import gmail_alerts as ga  # noqa: E402
from modules import offer_text  # noqa: E402
from modules.job_search import dedupe_key  # noqa: E402

SQL = """
    SELECT id, status, origin, source, score, ai_evaluated, application_status,
           title, company, location, url, dedupe_key, keyword_score,
           gmail_message_id, gmail_label, gmail_url, mail_link
    FROM job_offers
    ORDER BY id
"""

_HAL_LOC_WITH_TITLE = re.compile(r"^(?P<city>[^:,]+):\s*(?P<start>.+),\s*(?P<prov>[^,]+)$")


def _connect():
    url = os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")
    # Nunca SET SESSION contra el pool (ver CLAUDE.md): read_only va por transacción.
    return psycopg.connect(url, prepare_threshold=None)


def _fix_fields(o: dict) -> tuple[dict, list[str]]:
    """Devuelve (campos corregidos, motivos). Solo ofertas que vinieron de Gmail."""
    title, company, location = o["title"] or "", o["company"] or "", o["location"] or ""
    why = []
    if o["origin"] != "gmail":
        return {}, why
    source = (o["source"] or "").lower()

    if source == "bumeran" and offer_text.plain(title) in ga._BUMERAN_BADGES:
        title, company = company, "Confidencial"
        why.append(f"Bumeran: «{o['title']}» era una etiqueta, no el puesto")

    if source == "halliburton":
        m = _HAL_LOC_WITH_TITLE.match(location)
        if m:
            title = f"{m['start'].strip()} - {title}"
            location = f"{m['city'].strip()}, {m['prov'].strip()}"
            why.append("Halliburton: el puesto estaba en el lugar")
        elif ga._HAL_TAIL.match(title.split(" - ")[-1]):
            title, location = ga._split_halliburton(title)
            why.append("Halliburton: el lugar estaba pegado al puesto")

    cleaned = ga.clean_location(location)
    if cleaned != location:
        location = cleaned
        why.append("lugar con la empresa adelante («Empresa · …»)")

    changes = {}
    if title != (o["title"] or ""):
        changes["title"] = title
    if company != (o["company"] or ""):
        changes["company"] = company
    if location != (o["location"] or ""):
        changes["location"] = location
    return changes, why


def dry_run() -> Path:
    with _connect() as conn:
        conn.read_only = True
        cur = conn.execute(SQL)
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]

    updates, archive, merges, review = [], [], [], []
    fixed = {}
    for o in rows:
        changes, why = _fix_fields(o)
        new = {**o, **changes}
        fixed[o["id"]] = new
        upd = {"id": o["id"], "old": {k: o[k] for k in ("title", "company", "location", "dedupe_key",
                                                         "keyword_score", "status")},
               "set": dict(changes), "why": why}
        dkey = dedupe_key(new["company"], new["title"])
        if dkey != o["dedupe_key"]:
            upd["set"]["dedupe_key"] = dkey
        new["dedupe_key"] = dkey
        if o["ai_evaluated"] is False:
            kscore = len(ga.keyword_hits(new["title"]))
            if kscore != o["keyword_score"]:
                upd["set"]["keyword_score"] = kscore
                upd["why"].append(f"coincidencias {o['keyword_score']} → {kscore}: "
                                  f"{', '.join(ga.keyword_hits(new['title'])) or '—'}")
        if upd["set"]:
            updates.append(upd)

        if (o["origin"] == "gmail" and o["status"] == "result" and not o["application_status"]
                and ga.in_zone(new["location"], new["title"]) is False):
            archive.append({"id": o["id"], "old_status": "result", "title": new["title"],
                            "company": new["company"], "location": new["location"],
                            "why": "de otra zona"})

    # Duplicadas por la clave nueva (sin contar descartadas ni archivadas)
    archived_ids = {a["id"] for a in archive}
    groups = defaultdict(list)
    for o in fixed.values():
        if o["status"] in ("result", "saved") and o["id"] not in archived_ids:
            groups[o["dedupe_key"]].append(o)
    for key, group in groups.items():
        if len(group) < 2:
            continue
        internet = [g for g in group if g["origin"] in ("internet", "both")]
        gmail = [g for g in group if g["origin"] == "gmail"]
        movable = [g for g in gmail if g["status"] == "result" and not g["application_status"]]
        if internet and movable:
            keep = min(internet, key=lambda g: g["id"])
            for dup in movable:
                merges.append({
                    "keep_id": keep["id"], "keep_title": keep["title"], "keep_company": keep["company"],
                    "keep_origin": keep["origin"], "dup_id": dup["id"], "dup_title": dup["title"],
                    "dup_company": dup["company"], "message_id": dup["gmail_message_id"],
                    "label": dup["gmail_label"], "gmail_url": dup["gmail_url"],
                    "mail_link": dup["url"],
                })
        elif not internet and len(movable) >= 2:
            keep = min(gmail, key=lambda g: g["id"])
            for dup in movable:
                if dup["id"] != keep["id"]:
                    archive.append({"id": dup["id"], "old_status": "result", "title": dup["title"],
                                    "company": dup["company"], "location": dup["location"],
                                    "why": f"repetida de #{keep['id']} (las dos de Gmail)"})
        else:
            review.append({"key": key, "ids": [g["id"] for g in group],
                           "titles": [f"#{g['id']} [{g['origin']}/{g['status']}] {g['title']} — {g['company']}"
                                      for g in group]})

    plan = {"created_at": datetime.now(timezone.utc).isoformat(), "updates": updates,
            "archive": archive, "merges": merges, "review": review}
    out = ROOT / "respaldos"
    out.mkdir(exist_ok=True)
    path = out / f"plan_gmail_{datetime.now().strftime('%Y-%m-%d_%H%M')}.json"
    path.write_text(json.dumps(plan, ensure_ascii=False, indent=1, default=str), encoding="utf-8")

    print("\n== Correcciones de campos (solo Gmail) ==")
    for u in updates:
        if not u["why"] or not ({"title", "company", "location"} & u["set"].keys()):
            continue
        print(f"#{u['id']:>3} {'; '.join(u['why'])}")
        for k in ("title", "company", "location"):
            if k in u["set"]:
                print(f"      {k}: «{u['old'][k]}» → «{u['set'][k]}»")
    print("\n== Coincidencias recalculadas ==")
    for u in updates:
        if "keyword_score" in u["set"]:
            print(f"#{u['id']:>3} {(u['set'].get('title') or u['old']['title'])[:55]}: "
                  f"{[w for w in u['why'] if w.startswith('coincidencias')][0]}")
    n_keys = sum(1 for u in updates if "dedupe_key" in u["set"])
    print(f"\n== Clave de duplicados recalculada en {n_keys} ofertas (no cambia nada visible) ==")
    print("\n== Unir duplicadas (queda la de internet con los dos sellos; la de Gmail se archiva) ==")
    for m in merges:
        print(f"#{m['keep_id']:>3} «{m['keep_title'][:50]}» — {m['keep_company'][:25]}")
        print(f"   ← #{m['dup_id']} «{m['dup_title'][:50]}» — {m['dup_company'][:25]}")
    print("\n== Archivar ==")
    for a in archive:
        print(f"#{a['id']:>3} {a['why']}: {a['title'][:50]} — {a['company'][:20]} ({a['location'] or 'sin lugar'})")
    if review:
        print("\n== Para mirar a mano (no se tocan) ==")
        for r in review:
            print("   " + " | ".join(r["titles"]))
    print(f"\nPlan guardado (no se modificó nada): {path}")
    return path


def apply(plan_path: str) -> None:
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    done = skipped = 0
    with _connect() as conn:
        with conn.transaction():
            for u in plan["updates"]:
                sets = ", ".join(f"{k} = %({k})s" for k in u["set"])
                res = conn.execute(f"""
                    UPDATE job_offers SET {sets}, updated_at = %(now)s
                    WHERE id = %(id)s
                      AND title IS NOT DISTINCT FROM %(old_title)s
                      AND company IS NOT DISTINCT FROM %(old_company)s
                      AND location IS NOT DISTINCT FROM %(old_location)s
                      AND status = %(old_status)s
                """, {**u["set"], "id": u["id"], "now": now,
                      **{f"old_{k}": v for k, v in u["old"].items()}})
                done += res.rowcount
                skipped += 1 - res.rowcount
            for m in plan["merges"]:
                res = conn.execute("""
                    UPDATE job_offers SET origin = 'both',
                           gmail_message_id = COALESCE(gmail_message_id, %(message_id)s),
                           gmail_label = COALESCE(gmail_label, %(label)s),
                           gmail_url = COALESCE(gmail_url, %(gmail_url)s),
                           mail_link = COALESCE(mail_link, %(mail_link)s),
                           updated_at = %(now)s
                    WHERE id = %(keep_id)s AND origin = %(keep_origin)s
                """, {**m, "now": now})
                ok = res.rowcount
                if ok:
                    res = conn.execute("""
                        UPDATE job_offers SET status = 'archived', updated_at = %(now)s
                        WHERE id = %(dup_id)s AND status = 'result' AND application_status IS NULL
                    """, {**m, "now": now})
                    if not res.rowcount:
                        # No dejar una a medias: se deshace todo y se vuelve a la prueba en seco.
                        raise RuntimeError(f"#{m['dup_id']} cambió desde el plan: no se aplicó nada. "
                                           "Volvé a correr la prueba en seco.")
                done += ok
                skipped += 1 - ok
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
