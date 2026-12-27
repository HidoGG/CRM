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

# ── Control de gasto (estimado, en US$) ─────────────────────────────────────
# Búsqueda de Google: US$ 14 cada 1.000 búsquedas (modelos Gemini 3+, después de
# las 5.000 gratis del mes: se cuentan todas como pagas, por las dudas).
# Texto: precio de referencia de Flash (entrada 0,50 / salida 3 por millón).
BUDGET_USD = float(os.environ.get("VERIFY_BUDGET_USD", "2"))
SEARCH_USD, IN_USD, OUT_USD = 14 / 1000, 0.50 / 1e6, 3.0 / 1e6
SPENT = {"usd": 0.0, "searches": 0, "calls": 0, "in_tok": 0, "out_tok": 0}
STOP = {"why": ""}
_orig_client = job_search._client


def _counting_client():
    client = _orig_client()
    real = client.aio.models.generate_content

    async def counted(*args, **kwargs):
        resp = await real(*args, **kwargs)
        SPENT["calls"] += 1
        u = getattr(resp, "usage_metadata", None)
        tin = getattr(u, "prompt_token_count", 0) or 0
        tout = (getattr(u, "candidates_token_count", 0) or 0) + (getattr(u, "thoughts_token_count", 0) or 0)
        searches = 0
        for cand in (getattr(resp, "candidates", None) or []):
            gm = getattr(cand, "grounding_metadata", None)
            searches += len(getattr(gm, "web_search_queries", None) or [])
        SPENT["in_tok"] += tin; SPENT["out_tok"] += tout; SPENT["searches"] += searches
        SPENT["usd"] += searches * SEARCH_USD + tin * IN_USD + tout * OUT_USD
        return resp

    client.aio.models.generate_content = counted
    return client


job_search._client = _counting_client
# Una verificación cuesta como mucho ~US$ 0,15: se frena antes de pasar el tope.
_MARGIN = 0.15


def _budget_left() -> bool:
    if not STOP["why"] and SPENT["usd"] + _MARGIN > BUDGET_USD:
        STOP["why"] = f"tope de US$ {BUDGET_USD:.2f}"
    return not STOP["why"]


FIRST_IDS = [int(x) for x in os.environ.get("VERIFY_FIRST", "").split(",") if x.strip()]


def _offers():
    with Session(engine) as db:
        rows = db.execute(text("""
            SELECT id, title, company, location, score, origin, url, url_previous, posted_text
            FROM job_offers
            WHERE score IN ('A', 'B') AND status IN ('result', 'saved') AND origin <> 'gmail'
              AND verified_at IS NULL
            ORDER BY (id = ANY(:first)) DESC, score, id
        """), {"first": FIRST_IDS}).mappings().all()
        cvs = job_search._cv_catalog(db)
    return [dict(r) for r in rows], cvs


async def _one(offer, cvs, sem):
    async with sem:
        if not _budget_left():
            return {"offer": offer, "error": f"no se verificó: se frenó por {STOP['why']}"}
        try:
            match, sources = await job_search.research_offer(offer, cvs)
        except job_search.GeminiQuotaError:
            STOP["why"] = STOP["why"] or "límite de Gemini"
            return {"offer": offer, "error": "límite de Gemini"}
        except Exception as exc:
            return {"offer": offer, "error": f"{type(exc).__name__}: {exc}"[:200]}
        result = {"offer": offer, "match": match, "sources": sources}
        if match and match["score"] in ("D", "F"):
            if not _budget_left():
                result["second_score"] = None
                result["doubtful"] = True
                result["second_error"] = f"sin 2ª evaluación: {STOP['why']}"
                return result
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
    print(f"\nGasto estimado: US$ {SPENT['usd']:.2f} ({SPENT['calls']} llamadas, {SPENT['searches']} búsquedas de Google, "
          f"{SPENT['in_tok']} tokens de entrada, {SPENT['out_tok']} de salida)" + (f" — FRENADO: {STOP['why']}" if STOP['why'] else ""))
    print(f"\nTabla: respaldos/verificacion_{stamp}.md — plan: respaldos/plan_verify_{stamp}.json (NO aplicado)")


if __name__ == "__main__":
    asyncio.run(main())
