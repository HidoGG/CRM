"""Mails de confirmación / rechazo de postulaciones → estado de la oferta.

Problema: Búsquedas mostraba en Resultados puestos a los que ya te habías
postulado por la web de la empresa (ej. "Operador de RCD 2" de Weatherford,
confirmado por mail el 27/11), y nada marcaba los rechazos.

Cómo funciona (REGLAS FIJAS, SIN IA; nada de estos mails va a una IA):
- Se buscan en Gmail SOLO los mails de los sistemas de empleo conocidos
  (RULES: remitente + asunto). De cada uno se piden el remitente, el asunto y
  el fragmento inicial que muestra Gmail (snippet) — no el cuerpo completo.
- Una regla por sistema saca el tipo (confirmado / rechazado), el puesto y la
  empresa. Se guarda solo eso en application_mails (+ ID y fecha del mail).
- Cada vez que se busca, las postulaciones sin oferta se comparan con las
  ofertas guardadas (match_offer: mismo puesto "pelado" + misma empresa). Si
  coincide: confirmado → Mis postulaciones con estado "Postulado"; rechazado →
  estado "Rechazado". Nunca se pisa un estado más avanzado que el usuario puso
  (en proceso, entrevista…).
- Solo lectura en Gmail: no se marca nada como leído ni se mueve.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from typing import Callable

from sqlalchemy import text
from sqlmodel import Session

from modules import offer_text
from modules.database import engine, now_utc

WINDOW_DAYS = 365  # SLB: la postulación a «Equipment Operator» fue el 25/08 (a 121 días)
OLDER_POSTING_DAYS = 30  # mail de postulación más viejo que esto respecto de la oferta → otro aviso
MAX_MAILS_PER_RUN = 60


def _clean(value: str | None) -> str:
    return re.sub(r"\s+", " ", (value or "").replace("​", "")).strip()


@dataclass(frozen=True)
class Rule:
    name: str
    query: str                                   # búsqueda de Gmail (remitente + asunto)
    parse: Callable[[str, str, str], dict | None]  # (remitente, asunto, snippet) → resultado


def _result(kind: str, title: str, company: str = "") -> dict | None:
    title = _clean(title).strip(" .-–")
    if len(title) < 3:
        return None
    return {"kind": kind, "title": title[:300], "company": _clean(company)[:200]}


def _addr(sender: str) -> str:
    return parseaddr(sender or "")[1].lower()


_REJECT_WORDS = re.compile(
    r"lamentamos|decidimos avanzar con otr|no has sido seleccionad|no fuiste seleccionad|"
    r"unfortunately|not been chosen|not been selected|will not be moving forward|"
    r"decided to (?:move|proceed) forward with other|other candidates|"
    # Weatherford: el fragmento se corta antes de "other candidates"
    r"while your skills are certainly|carefully considered your qualifications", re.I)


def _weatherford(sender, subject, snippet):
    if _addr(sender) != "weatherford.careers@weatherford.com":
        return None
    m = re.match(r"^Your recent job application for (?P<t>.+?)\s*-\s*\d+\s*$", subject, re.I)
    if m:
        return _result("confirmado", m.group("t"), "Weatherford")
    m = re.match(r"^Weatherford Application Status Update:\s*(?P<t>.+?)\s*-\s*\d+\s*$", subject, re.I)
    if m:
        return _result("rechazado" if _REJECT_WORDS.search(snippet) else "confirmado", m.group("t"), "Weatherford")
    return None


def _ypf(sender, subject, snippet):
    if _addr(sender) != "oportunidades@ypf.com":
        return None
    m = re.search(r"postulaci[oó]n\s*-?\s*\d+\s*-\s*(?P<t>.+?)\s*$", subject, re.I)
    if not m:
        return None
    # Confirmación y rechazo tienen el MISMO asunto: decide el texto inicial.
    kind = "rechazado" if _REJECT_WORDS.search(snippet) else "confirmado"
    return _result(kind, m.group("t"), "YPF")


def _nov(sender, subject, snippet):
    m = re.match(r"^NOV Careers\s*:\s*Your recent job application for (?P<t>.+?)\s*-\s*\d+\s*$", subject, re.I)
    return _result("confirmado", m.group("t"), "NOV") if m else None


def _baker(sender, subject, snippet):
    if _addr(sender) != "bakerhughes@myworkday.com":
        return None
    m = re.match(r"^Application confirmation for R\d+\s+(?P<t>.+?)\s*$", subject, re.I)
    return _result("confirmado", m.group("t"), "Baker Hughes") if m else None


def _halliburton(sender, subject, snippet):
    if _addr(sender) != "system@successfactors.com" or "halliburton" not in subject.lower():
        return None
    # "…selection process for Argentina - Neuquen: Field Professional I MWD - Sperry Drilling…"
    m = re.search(r"(?:selection process|consideration) for (?P<t>.+?)(?:\.\s|$)", snippet, re.I)
    if not m:
        return None
    title = re.sub(r"^Argentina\s*-\s*[^:]+:\s*", "", m.group("t"))
    kind = "rechazado" if _REJECT_WORDS.search(snippet) else "confirmado"
    return _result(kind, title, "Halliburton")


def _bumeran(sender, subject, snippet):
    if _addr(sender) != "no_reply@bumeran.com" or "ya recibieron tu postulaci" not in subject.lower():
        return None
    m = re.search(r"Te postulaste a (?P<t>.+?)\s+Ver postulaci", snippet, re.I)
    return _result("confirmado", m.group("t")) if m else None


def _hiringroom(sender, subject, snippet):
    if _addr(sender) != "info@hiringroom.com":
        return None
    # El puesto puede tener " en " ("Técnico administrativo en yacimiento en
    # Clusterciar"): la empresa es lo que va después del ÚLTIMO " en ".
    m = re.search(r"para la vacante (?P<t>.+) en (?P<c>[^,]+?) el d[ií]a", snippet, re.I)
    return _result("confirmado", m.group("t"), m.group("c")) if m else None


def _successfactors_eu(sender, subject, snippet):
    if _addr(sender) != "system@successfactors.eu":
        return None
    m = re.match(r"^Postulaci[oó]n\s+(?P<t>.+?)\s*$", subject, re.I)
    if not m:
        return None
    return _result("rechazado" if _REJECT_WORDS.search(snippet) else "confirmado", m.group("t"))


def _pampa(sender, subject, snippet):
    if _addr(sender) != "empleos@pampa.com":
        return None
    m = re.search(r"posici[oó]n de (?P<t>.+?)\.\s", snippet, re.I)
    return _result("rechazado" if _REJECT_WORDS.search(snippet) else "confirmado",
                   m.group("t"), "Pampa Energía") if m else None


def _slb(sender, subject, snippet):
    # "Gabriel, we have received your application" / "We have received your
    # application for Equipment Operator. We are currently reviewing it…"
    if _addr(sender) != "careers@careers.slb.com":
        return None
    m = re.search(r"received your application for (?P<t>.+?)\.\s", snippet, re.I)
    return _result("rechazado" if _REJECT_WORDS.search(snippet) else "confirmado",
                   m.group("t"), "SLB") if m else None


RULES: tuple[Rule, ...] = (
    Rule("slb", '(from:careers@careers.slb.com subject:"received your application")', _slb),
    Rule("weatherford", '(from:weatherford.careers@weatherford.com (subject:"recent job application" OR subject:"Application Status Update"))', _weatherford),
    Rule("ypf", "(from:oportunidades@ypf.com subject:postulación)", _ypf),
    Rule("nov", '(subject:"NOV Careers" subject:"job application")', _nov),
    Rule("baker", '(from:bakerhughes@myworkday.com subject:"Application confirmation")', _baker),
    Rule("halliburton", '(from:system@successfactors.com subject:"Halliburton Application")', _halliburton),
    Rule("bumeran", '(from:no_reply@bumeran.com subject:"Ya recibieron tu postulación")', _bumeran),
    Rule("hiringroom", '(from:info@hiringroom.com subject:"Postulación recibida")', _hiringroom),
    Rule("successfactors", "(from:system@successfactors.eu subject:postulación)", _successfactors_eu),
    Rule("pampa", "(from:empleos@pampa.com subject:postulación)", _pampa),
)


def parse_mail(sender: str, subject: str, snippet: str) -> dict | None:
    """Función pura: el primer resultado de una regla, o None si no es un mail de postulación."""
    subject, snippet = _clean(subject), _clean(snippet)
    for rule in RULES:
        try:
            found = rule.parse(sender or "", subject, snippet)
        except Exception:
            found = None
        if found:
            return found
    return None


# ── Comparar con las ofertas ─────────────────────────────────────────────────

def _company_word(company: str | None) -> str:
    return offer_text.company_key(company)


def match_offer(app: dict, offers: list[dict]) -> int | None:
    """La oferta de esta postulación (mismo puesto "pelado" y misma empresa).

    - Con empresa: el puesto tiene que ser igual, o el más corto estar entero
      dentro del otro con 3+ palabras ("field professional i mwd" ⊂ "field
      professional i mwd sperry"). Con 2 palabras no alcanza: "field operator"
      no es "field operator ii".
    - Sin empresa (Bumeran, SuccessFactors): solo puesto IGUAL y una sola oferta.
    Función pura (tests en tests/test_application_mails.py)."""
    title = offer_text.core_title(app.get("title"))
    if not title:
        return None
    company = _company_word(app.get("company"))
    candidates = []
    for offer in offers:
        other = offer_text.core_title(offer.get("title"))
        if not other:
            continue
        if company:
            if _company_word(offer.get("company")) != company:
                continue
            short, long_ = sorted((title, other), key=len)
            if title == other or (len(short.split()) >= 3 and f" {short} " in f" {long_} "):
                candidates.append(offer["id"])
        elif title == other:
            candidates.append(offer["id"])
    if not company and len(candidates) != 1:
        return None
    return candidates[0] if candidates else None


# Estados de postulación que el sistema NO pisa (los puso el usuario o son más avanzados)
_ADVANCED = {"en_proceso", "entrevista", "rechazado", "cerrado"}


def is_older_posting(mail_date, offer: dict) -> bool:
    """El mail de postulación es de bastante antes de que apareciera la oferta:
    casi seguro es OTRO aviso con el mismo título (SLB publica «Equipment
    Operator» varias veces por año). Entonces no se marca nada: la tarjeta solo
    avisa «ya te postulaste a un puesto con este título el …»."""
    seen = offer.get("seen_at")
    return bool(mail_date and seen and mail_date < seen - timedelta(days=OLDER_POSTING_DAYS))


def plan_update(app_kind: str, offer: dict, mail_date=None) -> dict | None:
    """Qué cambiar en la oferta. Función pura. None = no tocar."""
    if is_older_posting(mail_date, offer):
        return None
    current = offer.get("application_status")
    if current in _ADVANCED or offer.get("status") == "dismissed":
        return None  # estado que puso el usuario (o la descartó él): no se toca
    if app_kind == "confirmado":
        if current == "postulado":
            return None
        return {"status": "saved", "application_status": "postulado", "auto_reason": "ya_postulado",
                "set_applied_at": True}
    if app_kind == "rechazado":
        return {"status": "saved", "application_status": "rechazado", "auto_reason": "rechazado",
                "set_applied_at": not offer.get("applied_at")}
    return None


# ── Gmail + base ─────────────────────────────────────────────────────────────

def gmail_query() -> str:
    """Búsqueda de Gmail de todos los avisos de postulación conocidos (sin fechas)."""
    return _query()


def _query() -> str:
    return " OR ".join(rule.query for rule in RULES)


def read_application_mails(run_at: datetime | None = None) -> dict:
    """Lee los mails de postulación nuevos (solo remitente, asunto y snippet) y
    marca las ofertas que coinciden. Devuelve un resumen para la pantalla."""
    from modules import gmail_service

    run_at = run_at or now_utc()
    service = gmail_service._build_service()
    since = run_at - timedelta(days=WINDOW_DAYS)
    query = f"({_query()}) after:{int(since.timestamp())} -in:sent"
    ids: list[str] = []
    page_token = None
    while len(ids) < 500:
        resp = service.users().messages().list(userId="me", q=query, maxResults=100,
                                               pageToken=page_token).execute()
        ids += [m["id"] for m in resp.get("messages", [])]
        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    summary = {"mails": 0, "confirmed": 0, "rejected": 0, "offers_updated": 0}
    with Session(engine) as db:
        done = {r[0] for r in db.execute(
            text("SELECT message_id FROM application_mails WHERE message_id = ANY(:ids)"), {"ids": ids},
        ).fetchall()} if ids else set()
        for mid in [i for i in ids if i not in done][:MAX_MAILS_PER_RUN]:
            meta = service.users().messages().get(
                userId="me", id=mid, format="metadata", metadataHeaders=["From", "Subject"],
            ).execute()
            headers = {h["name"].lower(): h["value"] for h in meta.get("payload", {}).get("headers", [])}
            found = parse_mail(headers.get("from", ""), headers.get("subject", ""), meta.get("snippet", ""))
            mail_date = datetime.fromtimestamp(int(meta.get("internalDate", "0")) / 1000, tz=timezone.utc)
            if not found:
                # No es una postulación ("Base general", novedades…): se anota
                # como visto (sin datos) para no pedirlo de nuevo.
                db.execute(text("""
                    INSERT INTO application_mails (message_id, kind, title, mail_date)
                    VALUES (:mid, 'otro', '', :date) ON CONFLICT (message_id) DO NOTHING
                """), {"mid": mid, "date": mail_date})
                continue
            db.execute(text("""
                INSERT INTO application_mails (message_id, kind, title, company, mail_date)
                VALUES (:mid, :kind, :title, :company, :date)
                ON CONFLICT (message_id) DO NOTHING
            """), {"mid": mid, **found, "date": mail_date})
            summary["mails"] += 1
        db.commit()
    summary.update(match_pending())
    return summary


def match_pending() -> dict:
    """Compara las postulaciones sin oferta con las ofertas guardadas y las marca.
    Se procesan de la más vieja a la más nueva: un rechazo posterior a la
    confirmación queda como estado final."""
    updated = confirmed = rejected = 0
    with Session(engine) as db:
        apps = [dict(r._mapping) for r in db.execute(text("""
            SELECT message_id, kind, title, company, mail_date FROM application_mails
            WHERE offer_id IS NULL AND kind IN ('confirmado', 'rechazado')
            ORDER BY mail_date NULLS FIRST
        """)).fetchall()]
        if not apps:
            return {"offers_updated": 0, "confirmed": 0, "rejected": 0}
        offers = [dict(r._mapping) for r in db.execute(text("""
            SELECT o.id, o.title, o.company, o.status, o.application_status, o.applied_at,
                   -- cuándo apareció: el mail de alerta (si vino de Gmail) o cuándo se guardó
                   LEAST(o.created_at, (SELECT g.mail_date FROM gmail_alert_messages g
                                        WHERE g.message_id = o.gmail_message_id)) AS seen_at
            FROM job_offers o
        """)).fetchall()]
        by_id = {o["id"]: o for o in offers}
        for app in apps:
            offer_id = match_offer(app, offers)
            if not offer_id:
                continue
            offer = by_id[offer_id]
            change = plan_update(app["kind"], offer, app["mail_date"])
            db.execute(text("UPDATE application_mails SET offer_id = :oid, matched_at = now() WHERE message_id = :mid"),
                       {"oid": offer_id, "mid": app["message_id"]})
            if not change:
                continue
            db.execute(text("""
                UPDATE job_offers
                SET status = :status, application_status = :application_status, auto_reason = :auto_reason,
                    applied_at = CASE WHEN :set_applied THEN COALESCE(applied_at, :date) ELSE applied_at END,
                    updated_at = now()
                WHERE id = :id
            """), {"status": change["status"], "application_status": change["application_status"],
                   "auto_reason": change["auto_reason"], "set_applied": change["set_applied_at"],
                   "date": app["mail_date"], "id": offer_id})
            offer.update(status=change["status"], application_status=change["application_status"])
            updated += 1
            confirmed += app["kind"] == "confirmado"
            rejected += app["kind"] == "rechazado"
        db.commit()
    return {"offers_updated": updated, "confirmed": confirmed, "rejected": rejected}
