"""Repaso único de las ofertas de internet ya guardadas con las reglas nuevas (dic. 2026).

Igual que los otros: prueba en seco → plan en respaldos/plan_claims_<fecha>.json;
aplicar ESE plan con --apply (antes: tools/backup_db.py).
    backend/.venv/Scripts/python.exe tools/recheck_offer_claims.py
    backend/.venv/Scripts/python.exe tools/recheck_offer_claims.py --apply respaldos/plan_claims_<fecha>.json

Qué revisa (sin IA, modules/profile_claims):
  - "cumple" (✅): saca "vigente"/"al día"… de los cursos; si nombra una
    certificación que no está en el perfil (ej. "permisos ATS") pasa a
    "A confirmar". (Las viejas no traen cita del perfil: eso no se puede revisar.)
  - motivo (📌): saca "vigente"… y avisa si nombra algo fuera del perfil o
    dice que tiene experiencia en Vaca Muerta (la suya es en Comodoro).
  - nota: el mismo tope que las nuevas (job_search.cap_score): con requisitos
    que no cumple no hay A; sin resumen del aviso, como mucho B.
  - link de Bumeran / ZonaJobs / Jooble sin confirmar: se saca (queda en url_previous).
Solo ofertas con datos de internet ('internet' / 'both') que no estén descartadas.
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

from modules import offer_links, profile_claims  # noqa: E402
from modules.job_search import CONFIRM_PREFIX, cap_score, url_key, verify_reason  # noqa: E402

SQL = """
    SELECT id, status, title, company, meets, gaps, reason, url, link_status, score, aviso_summary
    FROM job_offers
    WHERE origin IN ('internet', 'both') AND status IN ('result', 'saved', 'archived')
    ORDER BY id
"""



def _connect():
    url = os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")
    # Nunca SET SESSION contra el pool (ver CLAUDE.md): read_only va por transacción.
    return psycopg.connect(url, prepare_threshold=None)


def _recheck(o: dict) -> dict:
    changes = {}
    meets_in = [l for l in (o["meets"] or "").split("\n") if l.strip()]
    gaps_in = [l for l in (o["gaps"] or "").split("\n") if l.strip()]
    meets, confirm = [], []
    for line in meets_in:
        clean = profile_claims.strip_validity(line)
        if not clean:
            continue
        (confirm if profile_claims.unbacked_terms(clean) else meets).append(clean)
    gaps = gaps_in + [f"{CONFIRM_PREFIX}{c}" for c in confirm if f"{CONFIRM_PREFIX}{c}" not in gaps_in]
    if meets != meets_in:
        changes["meets"] = "\n".join(meets)
    if gaps != gaps_in:
        changes["gaps"] = "\n".join(gaps)
    reason = verify_reason(o["reason"]) if o["reason"] else o["reason"]
    if o.get("score") in {"A", "B"}:
        score, note = cap_score(o["score"], gaps, [], o.get("aviso_summary") or "")
        if note:
            changes["score"] = score
            reason = f"{reason} (⚖ {note})" if reason else f"⚖ {note}"
    if reason != o["reason"]:
        changes["reason"] = reason
    if (o["url"] and o["link_status"] != offer_links.CONFIRMADO
            and offer_links.is_unverifiable_portal(o["url"])):
        changes.update({"url": None, "url_key": None, "url_previous": o["url"],
                        "link_status": offer_links.SIN_CONFIRMAR, "link_note": offer_links.unverifiable_note(o["url"]),
                        "url_verified": False})
    return changes


def dry_run() -> Path:
    with _connect() as conn:
        conn.read_only = True
        cur = conn.execute(SQL)
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]

    plan = []
    for o in rows:
        changes = _recheck(o)
        if changes:
            plan.append({"id": o["id"], "old": {k: o[k] for k in ("meets", "gaps", "reason", "url", "score")},
                         "set": changes, "title": o["title"], "company": o["company"]})

    out = ROOT / "respaldos"
    out.mkdir(exist_ok=True)
    path = out / f"plan_claims_{datetime.now().strftime('%Y-%m-%d_%H%M')}.json"
    path.write_text(json.dumps({"created_at": datetime.now(timezone.utc).isoformat(), "updates": plan},
                               ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    for p in plan:
        print(f"\n#{p['id']} {p['title'][:50]} — {p['company'][:25]}")
        s, old = p["set"], p["old"]
        if "meets" in s:
            print(f"   ✅ antes: {old['meets']!r}\n   ✅ ahora: {s['meets']!r}")
        if "gaps" in s:
            new = [l for l in s["gaps"].split("\n") if l not in (old["gaps"] or "").split("\n")]
            print(f"   ❓ nuevo: {new}")
        if "reason" in s:
            print(f"   📌 antes: {old['reason']}\n   📌 ahora: {s['reason']}")
        if "score" in s:
            print(f"   ⚖ nota: {old['score']} → {s['score']}")
        if "url" in s:
            print(f"   🔗 se saca el link (queda guardado): {old['url']}")
    print(f"\n{len(plan)} ofertas con cambios. Plan guardado (no se modificó nada): {path}")
    return path


def apply(plan_path: str) -> None:
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    done = skipped = 0
    with _connect() as conn:
        with conn.transaction():
            for p in plan["updates"]:
                sets = ", ".join(f"{k} = %({k})s" for k in p["set"])
                res = conn.execute(f"""
                    UPDATE job_offers SET {sets}, updated_at = %(now)s
                    WHERE id = %(id)s
                      AND meets IS NOT DISTINCT FROM %(old_meets)s
                      AND gaps IS NOT DISTINCT FROM %(old_gaps)s
                      AND reason IS NOT DISTINCT FROM %(old_reason)s
                      AND url IS NOT DISTINCT FROM %(old_url)s
                      AND score IS NOT DISTINCT FROM %(old_score)s
                """, {**p["set"], "id": p["id"], "now": now,
                      "old_score": None,  # planes viejos sin nota
                      **{f"old_{k}": v for k, v in p["old"].items()}})
                done += res.rowcount
                skipped += 1 - res.rowcount
    print(f"Aplicado: {done} ofertas · salteadas (cambiaron desde el plan): {skipped}")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--apply":
        apply(sys.argv[2])
    elif len(sys.argv) == 1:
        dry_run()
    else:
        print(__doc__)
        sys.exit(1)
