"""Reglas de envío: cuándo se le puede mandar un mail a un contacto.

Todo el circuito de envío (worker, backfill, recordatorio) decide con
evaluate_send(), una función pura sin base de datos — fácil de testear.

Reglas (configurables en el cronograma por defecto):
- Máximo `max_sends` mails por contacto (el 1.º y un recordatorio).
- Al menos `min_days_between` días entre un mail y el siguiente.
- Nunca a quien respondió de verdad después de que se creó el envío.
- Auto-respuesta ("estoy de vacaciones"): sigue en la cola, pero espera
  AUTOREPLY_PAUSE_DAYS desde la auto-respuesta. Si la auto-respuesta trae
  otro mail de contacto, va a revisión manual.
- Nunca a rebotados, pausados (sacar) ni portales.
- Como mucho 1 mail por día a cada empresa (dominio no público).
- Empresa que ya rebotó: si otra casilla de la misma empresa rebotó de forma
  permanente (no existe, acceso denegado, etc.), una casilla NUEVA de esa
  empresa no recibe nada y va a Revisar. Pasó con Weatherford: rebotaron 7
  casillas personales en junio y en noviembre igual se le escribió a una
  octava. Excepciones: la casilla ya recibió un mail sin rebotar (está
  probado que existe) o el usuario la reactivó a mano después del rebote.
- Empresa que ya respondió: si otra casilla de la empresa respondió de verdad
  o derivó (portal / otra casilla), las demás no reciben nada y van a Revisar
  (caso TETRA: contestaron desde una casilla y se siguió escribiendo a otra).
- Como mucho COMPANY_MAX_SENDS mails por empresa cada COMPANY_WINDOW_DAYS días,
  aunque vayan a casillas distintas (el recordatorio de una casilla a los 30
  días no choca con su propio primer mail: ese ya quedó fuera de la ventana).
- "Empresa" = dominio, o el grupo de dominios de company_domains.

Convención de días: la de Python, dt.weekday() → 0 = lunes … 6 = domingo.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import text

PUBLIC_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "hotmail.com", "hotmail.com.ar", "outlook.com",
    "outlook.com.ar", "live.com", "live.com.ar", "yahoo.com", "yahoo.com.ar",
    "icloud.com", "fibertel.com.ar", "speedy.com.ar", "arnet.com.ar",
})
SENDABLE_ACTIONS = frozenset({"enviar", "seguir"})
BLOCKED_STATUSES = frozenset({"sacar", "portal"})
AUTOREPLY_PAUSE_DAYS = 14
COMPANY_MAX_SENDS = 2        # mails por empresa (todas sus casillas) …
COMPANY_WINDOW_DAYS = 30     # … en esta cantidad de días
# Motivos de rebote que dicen "esta empresa no recibe mails de afuera / esta
# casilla no existe". Los temporales (casilla llena, servidor caído) y el CV
# demasiado pesado no cuentan: no dicen nada sobre las otras casillas.
DOMAIN_BLOCKING_BOUNCES = (
    "usuario_inexistente", "direccion_invalida", "dominio_invalido",
    "rechazado_politica", "casilla_desactivada", "rebote_email",
)
DEFAULT_WEEKDAYS = frozenset({0, 1, 2, 3, 4, 5})  # lunes a sábado


@dataclass(frozen=True)
class SendRules:
    max_sends: int = 2
    min_days_between: int = 30
    daily_limit: int = 27
    interval_minutes: int = 20
    start_hour: int = 8
    end_hour: int = 17
    weekdays: frozenset = DEFAULT_WEEKDAYS


@dataclass(frozen=True)
class Verdict:
    ok: bool
    # respondio | mail_alternativo | rebote | fuera_de_cola | limite | espera
    # | fuera_de_oficina | dominio_hoy | empresa_rebota | empresa_respondio
    # | empresa_30_dias | empresa_excluida | dominio_sin_correo
    reason: str = ""
    # Con valor: reprogramar el envío para esa fecha. Sin valor: cancelarlo.
    retry_after: datetime | None = None


def email_domain(email: str | None) -> str:
    return (email or "").rsplit("@", 1)[-1].strip().lower()


def parse_weekdays(value: object) -> frozenset:
    """'0,1,2' → {0, 1, 2}. Valores inválidos se ignoran; vacío → lunes a sábado."""
    days = {int(x) for x in str(value or "").split(",") if x.strip().isdigit() and 0 <= int(x) <= 6}
    return frozenset(days) if days else DEFAULT_WEEKDAYS


def evaluate_send(contact: dict, job: dict, stats: dict, rules: SendRules,
                  now: datetime) -> Verdict:
    """Decide si este job puede salir ahora. PURA (no toca la base).

    contact: next_action, status, bounced_at, replied_at, reply_kind,
             alternative_email, email
    job:     created_at
    stats:   sends (envíos reales desde el último reinicio), last_sent_at,
             domain_sent_today, domain_bounces (otras casillas de la empresa
             que rebotaron de forma permanente después del último reinicio),
             company_replies (otras casillas que respondieron o derivaron),
             company_sends_window / company_window_oldest (mails que salieron a
             la empresa en los últimos COMPANY_WINDOW_DAYS días y el más viejo)
    """
    replied_at = contact.get("replied_at")
    created_at = job.get("created_at")
    is_auto = contact.get("reply_kind") == "auto"
    # ¿La respuesta llegó después de crear este envío? Si el usuario reactivó
    # al contacto a mano, el envío nuevo es posterior y no se bloquea.
    replied_after_job = bool(replied_at) and (created_at is None or replied_at >= created_at)

    if replied_after_job and not is_auto:
        return Verdict(False, "respondio")
    if replied_after_job and is_auto and contact.get("alternative_email"):
        return Verdict(False, "mail_alternativo")
    if contact.get("bounced_at"):
        return Verdict(False, "rebote")
    if contact.get("next_action") not in SENDABLE_ACTIONS:
        return Verdict(False, "fuera_de_cola")
    if contact.get("status") in BLOCKED_STATUSES:
        return Verdict(False, "fuera_de_cola")
    if stats["sends"] >= rules.max_sends:
        return Verdict(False, "limite")

    # Empresa excluida a mano (Configuración → Empresas excluidas): nunca.
    if stats.get("company_excluded"):
        return Verdict(False, "empresa_excluida")

    domain = email_domain(contact.get("email"))
    is_company = bool(domain) and domain not in PUBLIC_DOMAINS
    # El dominio no existe o no recibe correo (revisión DNS justo antes de
    # enviar). Vale aunque la casilla ya haya recibido mails o se la haya
    # reactivado a mano: si el dominio murió, ninguna casilla existe.
    # None = no se pudo verificar → no frena.
    if is_company and stats.get("domain_accepts_mail") is False:
        return Verdict(False, "dominio_sin_correo")
    if is_company and stats.get("domain_bounces") and not stats["sends"]:
        return Verdict(False, "empresa_rebota")
    if is_company and stats.get("company_replies"):
        return Verdict(False, "empresa_respondio")

    last = stats.get("last_sent_at")
    if last is not None:
        earliest = last + timedelta(days=rules.min_days_between)
        if now < earliest:
            return Verdict(False, "espera", retry_after=earliest)

    if is_auto and replied_at:
        resume = replied_at + timedelta(days=AUTOREPLY_PAUSE_DAYS)
        if now < resume:
            return Verdict(False, "fuera_de_oficina", retry_after=resume)

    company_sends = int(stats.get("company_sends_window") or 0)
    if is_company and company_sends >= COMPANY_MAX_SENDS:
        retry = company_quota_frees_at(stats, now)
        return Verdict(False, "empresa_30_dias", retry_after=max(retry, now + timedelta(minutes=1)))
    if is_company and stats.get("domain_sent_today"):
        return Verdict(False, "dominio_hoy", retry_after=now + timedelta(days=1))
    return Verdict(True)


# Rebotes que no llegaron a ninguna persona: no cuentan para COMPANY_MAX_SENDS.
NOT_DELIVERED_BOUNCES = frozenset({"usuario_inexistente", "direccion_invalida", "dominio_invalido"})


def company_quota_frees_at(stats: dict, now: datetime) -> datetime:
    """Cuándo vuelve a haber cupo para la empresa (menos de COMPANY_MAX_SENDS
    mails en la ventana). Con 4 mails y máximo 2 tienen que vencer 3: el
    reintento es cuando vence el 3.º más viejo, no el 1.º (antes se calculaba
    con el más viejo y se volvía a postergar: clear.com.ar, 28/12)."""
    times = sorted(t for t in (stats.get("company_window_times") or []) if t is not None)
    count = int(stats.get("company_sends_window") or 0)
    if times and count >= COMPANY_MAX_SENDS:
        idx = min(count - COMPANY_MAX_SENDS, len(times) - 1)
        return times[idx] + timedelta(days=COMPANY_WINDOW_DAYS)
    oldest = stats.get("company_window_oldest")
    return (oldest + timedelta(days=COMPANY_WINDOW_DAYS)) if oldest else now + timedelta(days=1)


def rules_from_schedule(d: dict | None) -> SendRules:
    """Arma las reglas a partir de una fila de delivery_schedules (o defaults)."""
    if not d:
        return SendRules()
    start = int(d.get("start_hour_art") if d.get("start_hour_art") is not None else 8)
    end = int(d.get("end_hour_art") if d.get("end_hour_art") is not None else 17)
    interval = max(1, int(d.get("interval_minutes") or 20))
    auto_limit = max(1, (end - start) * 60 // interval)  # 8–17 h cada 20 min = 27
    daily = d.get("daily_limit")
    return SendRules(
        max_sends=max(1, int(d.get("max_sends_per_contact") or 2)),
        min_days_between=max(1, int(d.get("min_days_between_sends") or 30)),
        daily_limit=int(daily) if daily else auto_limit,
        interval_minutes=interval,
        start_hour=start,
        end_hour=end,
        weekdays=parse_weekdays(d.get("send_weekdays")),
    )


def load_rules(session) -> SendRules:
    from modules.database import row_to_dict
    row = session.execute(
        text("SELECT * FROM delivery_schedules WHERE is_default = 1 LIMIT 1")
    ).fetchone()
    rules = rules_from_schedule(row_to_dict(row) if row else None)
    _cache["rules"], _cache["ts"] = rules, time.monotonic()
    return rules


# Caché en memoria para funciones que no tienen sesión a mano (p. ej. el
# cálculo de días hábiles). Se refresca cada 5 minutos o con load_rules().
_cache: dict = {"rules": None, "ts": 0.0}
_CACHE_TTL = 300


def cached_rules() -> SendRules:
    if _cache["rules"] is not None and time.monotonic() - _cache["ts"] < _CACHE_TTL:
        return _cache["rules"]
    try:
        from modules.database import get_session
        with get_session() as session:
            return load_rules(session)
    except Exception as exc:  # sin base disponible (tests, arranque): defaults
        print(f"[send_rules] No se pudieron leer las reglas, uso las de fábrica: {exc}")
        # Recordar el resultado por el mismo plazo: sin esto, cada consulta de
        # "¿es día hábil?" reintentaría la conexión y todo se volvería lentísimo.
        fallback = _cache["rules"] or SendRules()
        _cache["rules"], _cache["ts"] = fallback, time.monotonic()
        return fallback


def set_cached_rules(rules: SendRules | None) -> None:
    """Para tests y para invalidar tras editar un cronograma."""
    _cache["rules"] = rules
    _cache["ts"] = time.monotonic() if rules is not None else 0.0


# ── Empresa = dominio, salvo que esté agrupado en company_domains ─────────────
# (tetratec.com + onetetra.com = TETRA). Las reglas "por empresa" usan la clave
# de empresa, no el dominio suelto.

def company_key_sql(email_col: str) -> str:
    """Expresión SQL con la clave de empresa del mail de `email_col`."""
    dom = f"lower(split_part({email_col}, '@', 2))"
    return (f"COALESCE((SELECT cd.company_key FROM company_domains cd "
            f"WHERE cd.domain = {dom}), {dom})")


def company_key(session, domain: str) -> str:
    row = session.execute(text(
        "SELECT company_key FROM company_domains WHERE domain = :d"
    ), {"d": domain}).fetchone()
    return row[0] if row else domain


# Respuestas que frenan a las otras casillas de la misma empresa: una persona
# contestó o nos mandaron a un portal / a otra casilla.
COMPANY_BLOCKING_REPLIES = ("real", "derivacion")


def contact_stats(session, contact_id: int, email: str | None,
                  today_start_utc: datetime) -> dict:
    """Envíos REALES (status='sent'; los rebotados no cuentan) desde el último
    reinicio del contador, y qué pasó con las OTRAS casillas de la empresa:
    si hoy ya salió un mail, cuántas rebotaron y cuántas respondieron."""
    row = session.execute(text("""
        SELECT COUNT(*), MAX(ej.sent_at)
        FROM email_jobs ej JOIN contacts c ON c.id = ej.contact_id
        WHERE ej.contact_id = :cid AND ej.status = 'sent' AND ej.sent_at IS NOT NULL
          AND (c.send_counter_reset_at IS NULL OR ej.sent_at > c.send_counter_reset_at)
    """), {"cid": contact_id}).fetchone()
    domain = email_domain(email)
    domain_today = False
    domain_bounces = 0
    company_replies = 0
    company_sends_window, company_window_oldest = 0, None
    company_window_times: list = []
    if domain and domain not in PUBLIC_DOMAINS:
        key = company_key(session, domain)
        domain_today = session.execute(text(f"""
            SELECT 1 FROM email_jobs ej JOIN contacts c ON c.id = ej.contact_id
            WHERE ej.sent_at >= :t0 AND ej.contact_id <> :cid
              AND {company_key_sql('c.email')} = :key
            LIMIT 1
        """), {"t0": today_start_utc, "cid": contact_id, "key": key}).fetchone() is not None
        domain_bounces = count_domain_bounces(session, contact_id, domain, key)
        company_replies = count_company_replies(session, contact_id, key)
        win = session.execute(text(f"""
            SELECT COUNT(*), MIN(ej.sent_at), array_agg(ej.sent_at ORDER BY ej.sent_at)
            FROM email_jobs ej JOIN contacts c ON c.id = ej.contact_id
            WHERE ej.status IN ('sent', 'bounced') AND ej.sent_at IS NOT NULL
              -- Un rebote de casilla/dominio inexistente no llegó a nadie: no
              -- cuenta para el máximo por empresa. "Rechazado por política",
              -- temporal y casilla llena SÍ cuentan (el servidor lo vio).
              AND NOT (ej.status = 'bounced' AND COALESCE(c.bounce_reason, '') = ANY(:hard))
              AND ej.sent_at > now() - make_interval(days => :days)
              AND {company_key_sql('c.email')} = :key
        """), {"days": COMPANY_WINDOW_DAYS, "key": key, "hard": list(NOT_DELIVERED_BOUNCES)}).fetchone()
        company_sends_window, company_window_oldest = int(win[0] or 0), win[1]
        company_window_times = [t for t in (win[2] or []) if t is not None]
    return {"sends": int(row[0] or 0), "last_sent_at": row[1],
            "domain_sent_today": domain_today, "domain_bounces": domain_bounces,
            "company_replies": company_replies,
            "company_sends_window": company_sends_window,
            "company_window_oldest": company_window_oldest,
            "company_window_times": company_window_times}


def count_domain_bounces(session, contact_id: int, domain: str, key: str | None = None) -> int:
    """Cuántas OTRAS casillas de la empresa rebotaron de forma permanente.
    Si el usuario reactivó este contacto a mano (send_counter_reset_at), solo
    cuentan los rebotes posteriores: ya vio los anteriores y decidió mandar."""
    key = key or company_key(session, domain)
    row = session.execute(text(f"""
        SELECT COUNT(*) FROM contacts o, contacts me
        WHERE me.id = :cid AND o.id <> :cid
          AND o.bounced_at IS NOT NULL
          AND o.bounce_reason = ANY(:reasons)
          AND {company_key_sql('o.email')} = :key
          AND (me.send_counter_reset_at IS NULL OR o.bounced_at > me.send_counter_reset_at)
    """), {"cid": contact_id, "key": key, "reasons": list(DOMAIN_BLOCKING_BOUNCES)}).fetchone()
    return int(row[0] or 0)


def count_company_replies(session, contact_id: int, key: str) -> int:
    """Cuántas OTRAS casillas de la empresa respondieron de verdad o derivaron.
    Igual que con los rebotes, si el usuario reactivó este contacto después,
    las respuestas anteriores no cuentan."""
    row = session.execute(text(f"""
        SELECT COUNT(*) FROM contacts o, contacts me
        WHERE me.id = :cid AND o.id <> :cid
          AND o.replied_at IS NOT NULL
          AND o.reply_kind = ANY(:kinds)
          AND {company_key_sql('o.email')} = :key
          AND (me.send_counter_reset_at IS NULL OR o.replied_at > me.send_counter_reset_at)
    """), {"cid": contact_id, "key": key, "kinds": list(COMPANY_BLOCKING_REPLIES)}).fetchone()
    return int(row[0] or 0)
