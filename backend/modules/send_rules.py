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
    # | fuera_de_oficina | dominio_hoy | empresa_rebota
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
             que rebotaron de forma permanente después del último reinicio)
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

    domain = email_domain(contact.get("email"))
    if (domain and domain not in PUBLIC_DOMAINS and stats.get("domain_bounces")
            and not stats["sends"]):
        return Verdict(False, "empresa_rebota")

    last = stats.get("last_sent_at")
    if last is not None:
        earliest = last + timedelta(days=rules.min_days_between)
        if now < earliest:
            return Verdict(False, "espera", retry_after=earliest)

    if is_auto and replied_at:
        resume = replied_at + timedelta(days=AUTOREPLY_PAUSE_DAYS)
        if now < resume:
            return Verdict(False, "fuera_de_oficina", retry_after=resume)

    if domain and domain not in PUBLIC_DOMAINS and stats.get("domain_sent_today"):
        return Verdict(False, "dominio_hoy", retry_after=now + timedelta(days=1))
    return Verdict(True)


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


def contact_stats(session, contact_id: int, email: str | None,
                  today_start_utc: datetime) -> dict:
    """Envíos REALES (status='sent'; los rebotados no cuentan) desde el último
    reinicio del contador, y si hoy ya salió un mail a la misma empresa."""
    row = session.execute(text("""
        SELECT COUNT(*), MAX(ej.sent_at)
        FROM email_jobs ej JOIN contacts c ON c.id = ej.contact_id
        WHERE ej.contact_id = :cid AND ej.status = 'sent' AND ej.sent_at IS NOT NULL
          AND (c.send_counter_reset_at IS NULL OR ej.sent_at > c.send_counter_reset_at)
    """), {"cid": contact_id}).fetchone()
    domain = email_domain(email)
    domain_today = False
    domain_bounces = 0
    if domain and domain not in PUBLIC_DOMAINS:
        domain_today = session.execute(text("""
            SELECT 1 FROM email_jobs ej JOIN contacts c ON c.id = ej.contact_id
            WHERE ej.sent_at >= :t0 AND ej.contact_id <> :cid
              AND lower(split_part(c.email, '@', 2)) = :dom
            LIMIT 1
        """), {"t0": today_start_utc, "cid": contact_id, "dom": domain}).fetchone() is not None
        domain_bounces = count_domain_bounces(session, contact_id, domain)
    return {"sends": int(row[0] or 0), "last_sent_at": row[1],
            "domain_sent_today": domain_today, "domain_bounces": domain_bounces}


def count_domain_bounces(session, contact_id: int, domain: str) -> int:
    """Cuántas OTRAS casillas de la empresa rebotaron de forma permanente.
    Si el usuario reactivó este contacto a mano (send_counter_reset_at), solo
    cuentan los rebotes posteriores: ya vio los anteriores y decidió mandar."""
    row = session.execute(text("""
        SELECT COUNT(*) FROM contacts o, contacts me
        WHERE me.id = :cid AND o.id <> :cid
          AND o.bounced_at IS NOT NULL
          AND o.bounce_reason = ANY(:reasons)
          AND lower(split_part(o.email, '@', 2)) = :dom
          AND (me.send_counter_reset_at IS NULL OR o.bounced_at > me.send_counter_reset_at)
    """), {"cid": contact_id, "dom": domain, "reasons": list(DOMAIN_BLOCKING_BOUNCES)}).fetchone()
    return int(row[0] or 0)
