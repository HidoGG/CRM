"""Verifica las A y B ya guardadas buscando cada aviso puntual (como «Volver a evaluar»).

PRUEBA EN SECO: no guarda nada en la base. Deja la tabla en
respaldos/verificacion_<fecha>.md y el plan en respaldos/plan_verify_<fecha>.json.
Las que den D o F se evalúan dos veces; si no coinciden → «dudosa».

Uso (desde la carpeta CRM):
  backend/.venv/Scripts/python.exe -X utf8 tools/verify_saved_offers.py
Usa Gemini (2 llamadas por oferta, 4 si da D/F). Nada de Gmail va a la IA:
se saltean las ofertas que vinieron solo de un mail.
"""
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
os.chdir(ROOT / "backend")
from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / "backend" / ".env")
os.environ["DISABLE_SCHEDULER"] = "1"

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402

from modules import job_search  # noqa: E402
from modules.database import engine  # noqa: E402


def _offers():
    with Session(engine) as db:
        rows = db.execute(text("""
            SELECT id, title, company, location, score, origin, url, url_previous, posted_text
            FROM job_offers
            WHERE score IN ('A', 'B') AND status IN ('result', 'saved') AND origin <> 'gmail'
            ORDER BY score, id
        """)).mappings().all()
        cvs = job_search._cv_catalog(db)
    return [dict(r) for r in rows], cvs


async def _one(offer, cvs, sem):
    async with sem:
        try:
            match, sources = await job_search.research_offer(offer, cvs)
        except job_search.GeminiQuotaError:
            return {"offer": offer, "error": "límite de Gemini"}
        except Exception as exc:
            return {"offer": offer, "error": f"{type(exc).__name__}: {exc}"[:200]}
        result = {"offer": offer, "match": match, "sources": sources}
        if match and match["score"] in ("D", "F"):
            try:
                again, _ = await job_search.research_offer(offer, cvs)
            except Exception as exc:
                again = None
                result["second_error"] = str(exc)[:200]
            result["second_score"] = again["score"] if again else None
            result["doubtful"] = not again or again["score"] not in ("D", "F")
        return result


def _cell(value) -> str:
    return str(value or "").replace("|", "/").replace("\n", " ").strip()


async def main():
    offers, cvs = _offers()
    print(f"{len(offers)} ofertas A/B para verificar (no se guarda nada)…")
    sem = asyncio.Semaphore(job_search.VERIFY_PARALLEL)
    results = await asyncio.gather(*(_one(o, cvs, sem) for o in offers))

    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    out = ROOT / "respaldos"
    out.mkdir(exist_ok=True)
    lines = ["| # | Puesto | Empresa | Nota | Motivo copiado del aviso | Publicación | Link | Nota |",
             "|---|---|---|---|---|---|---|---|"]
    plan = []
    for r in results:
        o = r["offer"]
        if r.get("error") or not r.get("match"):
            why = r.get("error") or "no encontró el aviso"
            lines.append(f"| {o['id']} | {_cell(o['title'])} | {_cell(o['company'])} | {o['score']} → ? | — | "
                         f"{_cell(o['posted_text'])} | {_cell(o['url'] or o['url_previous'])} | sin verificar: {why} |")
            continue
        m = r["match"]
        flag = "dudosa" if r.get("doubtful") else ""
        if r.get("second_score"):
            flag = (flag + f" (2ª vez: {r['second_score']})").strip()
        title = _cell(m["title"]) + (f" (antes: {_cell(o['title'])})" if m["title"] != o["title"] else "")
        link = m.get("url") or (r["sources"][0] if r["sources"] else "") or o["url"] or o["url_previous"]
        lines.append(f"| {o['id']} | {title} | {_cell(o['company'])} | {o['score']} → {m['score']} | "
                     f"{_cell(m.get('discard_quote')) or '—'} | {_cell(m.get('posted_text') or o['posted_text'])} | "
                     f"{_cell(link)} | {flag} |")
        plan.append({"id": o["id"], "before": o["score"], "after": m["score"], "doubtful": bool(r.get("doubtful")),
                     "fields": {k: m.get(k) for k in job_search._REEVAL_FIELDS}})
    (out / f"verificacion_{stamp}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / f"plan_verify_{stamp}.json").write_text(json.dumps(plan, ensure_ascii=False, indent=1, default=str),
                                                   encoding="utf-8")
    print("\n".join(lines))
    print(f"\nTabla: respaldos/verificacion_{stamp}.md — plan: respaldos/plan_verify_{stamp}.json (NO aplicado)")


if __name__ == "__main__":
    asyncio.run(main())
