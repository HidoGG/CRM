from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, datetime, timedelta, timezone
from http import HTTPStatus
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

from sqlalchemy import text

from modules.database import get_session, insert_history, now_utc, row_to_dict
from modules import exclusions, industry_service


# ---------------------------------------------------------------------------
# Constants & regex
# ---------------------------------------------------------------------------

EMAIL_RE = re.compile(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}", re.IGNORECASE)
VALID_EMAIL_RE = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$", re.IGNORECASE)

# Zona horaria oficial de Argentina (IANA). Maneja offset y reglas históricas
# correctamente, sin aritmética manual de horas.
ART_TZ = ZoneInfo("America/Argentina/Buenos_Aires")


def now_art() -> datetime:
    """Retorna la hora actual en Argentina (aware)."""
    return datetime.now(ART_TZ)


# ── Feriados argentinos ───────────────────────────────────────────────────────
# Cache en memoria: año → set de strings "YYYY-MM-DD".
# TTL de 24 horas para refrescar automáticamente al día siguiente.
import time as _time
_holiday_cache: dict[int, set[str]] = {}
_holiday_cache_ts: dict[int, float] = {}
_HOLIDAY_CACHE_TTL = 86400  # 24 horas


def _fetch_holidays(year: int) -> set[str]:
    """Descarga los feriados argentinos del año desde argentinadatos.com."""
    import requests as _requests
    url = f"https://api.argentinadatos.com/v1/feriados/{year}"
    try:
        resp = _requests.get(url, timeout=5)
        resp.raise_for_status()
        return {entry["fecha"] for entry in resp.json()}
    except Exception as exc:
        print(f"[feriados] No se pudo obtener feriados {year}: {exc} — se ignoran")
        return set()


def _get_holidays(year: int) -> set[str]:
    """Retorna el set de feriados del año, usando cache de 24 horas."""
    now_ts = _time.monotonic()
    ts = _holiday_cache_ts.get(year, 0)
    if year not in _holiday_cache or (now_ts - ts) > _HOLIDAY_CACHE_TTL:
        _holiday_cache[year] = _fetch_holidays(year)
        _holiday_cache_ts[year] = now_ts
    return _holiday_cache[year]


def _is_sending_day(dt: datetime) -> bool:
    """Día habilitado en el cronograma por defecto (por defecto lunes a sábado)
    y que no sea feriado argentino. Convención Python: 0 = lunes … 6 = domingo."""
    from modules import send_rules
    if dt.weekday() not in send_rules.cached_rules().weekdays:
        return False
    date_str = dt.date().isoformat() if isinstance(dt, datetime) else dt.isoformat()
    return date_str not in _get_holidays(dt.year)


def _next_working_day(dt: datetime) -> datetime:
    """Avanza al siguiente día hábil (salta domingos y feriados argentinos)."""
    nxt = dt + timedelta(days=1)
    while not _is_sending_day(nxt):
        nxt += timedelta(days=1)
    return nxt


def _next_slot_start_art(start_h: int, end_h: int, now: datetime | None = None) -> datetime:
    """
    Retorna el próximo momento válido para enviar un job en hora ART,
    saltando domingos automáticamente. `now` es inyectable para tests.
    """
    if now is None:
        now = now_art()
    # Si hoy es domingo, empezar el lunes desde el inicio de la ventana
    # (no desde la misma hora del domingo, que desperdicia ventana útil).
    base = now
    if not _is_sending_day(base):
        base = _next_working_day(base).replace(
            hour=start_h, minute=0, second=0, microsecond=0
        )
    today_start = base.replace(hour=start_h, minute=0, second=0, microsecond=0)
    today_end = base.replace(hour=end_h, minute=0, second=0, microsecond=0)
    if base <= today_start:
        return today_start
    if base < today_end:
        return base
    # Ventana cerrada — avanzar al siguiente día hábil
    next_day = _next_working_day(base)
    return next_day.replace(hour=start_h, minute=0, second=0, microsecond=0)


def calc_job_scheduled_at(schedule: dict, job_index: int = 0, now: datetime | None = None) -> datetime:
    """
    Calcula el scheduled_at (datetime UTC aware) para el job número job_index
    dentro de un lote. Distribuye los envíos respetando la ventana horaria ART;
    si el lote supera la ventana diaria, los jobs restantes se programan para
    días siguientes. `now` es inyectable para tests.
    """
    start_h = int(schedule["start_hour_art"])
    end_h = int(schedule["end_hour_art"])
    interval = max(1, int(schedule["interval_minutes"]))

    base_art = _next_slot_start_art(start_h, end_h, now=now)
    remaining = job_index * interval
    current = base_art

    while remaining > 0:
        day_end = current.replace(hour=end_h, minute=0, second=0, microsecond=0)
        mins_left = max(0, int((day_end - current).total_seconds() / 60))
        if remaining <= mins_left:
            current = current + timedelta(minutes=remaining)
            remaining = 0
        else:
            # El lote supera la ventana del día — avanzar al siguiente día hábil
            next_day = _next_working_day(current)
            current = next_day.replace(hour=start_h, minute=0, second=0, microsecond=0)
            remaining -= mins_left

    # Almacenar siempre en UTC
    return current.astimezone(timezone.utc)


def _is_within_art_window(start_h: int, end_h: int) -> bool:
    """¿La hora actual en Argentina está dentro de la ventana [start_h, end_h)?"""
    return start_h <= now_art().hour < end_h


# ---------------------------------------------------------------------------
# Service exception
# ---------------------------------------------------------------------------

class ServiceError(Exception):
    def __init__(self, message: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST) -> None:
        self.message = message
        self.status = status
        super().__init__(message)


def _build_set_clause(fields: dict, allowed: frozenset[str]) -> tuple[str, dict]:
    """Construye SET clause validando que cada campo esté en el allowlist.

    Retorna (clause_string, safe_fields_dict). Lanza ValueError si no queda
    ningún campo válido después de filtrar — el caller debe manejar este caso.
    """
    safe_fields = {k: v for k, v in fields.items() if k in allowed}
    if not safe_fields:
        raise ValueError("No hay campos válidos para actualizar.")
    clause = ", ".join(f"{col} = :{col}" for col in safe_fields)
    return clause, safe_fields


# ---------------------------------------------------------------------------
# Pure data normalizers
# ---------------------------------------------------------------------------

def clean_optional(value: object) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


def clean_name(value: object) -> str:
    return str(value or "").strip()


def normalize_email(value: object) -> str | None:
    cleaned = str(value or "").strip().lower()
    return cleaned or None


def normalize_status(value: object) -> str:
    text_val = str(value or "revisar").strip().lower()
    if text_val in {"mantener", "revisar", "seguimiento", "prioridad", "sacar", "portal"}:
        return text_val
    return "revisar"


def normalize_next_action(value: object) -> str:
    text_val = str(value or "revisar_manual").strip().lower()
    if text_val in {"enviar", "seguir", "portal", "descartar", "revisar_manual", "revisar", "volver_a_cola"}:
        return text_val
    return "revisar_manual"


def normalize_decision(value: object) -> str:
    text_val = str(value or "pending").strip().lower()
    if text_val in {"approve", "skip", "duplicate", "invalid", "pending"}:
        return text_val
    return "pending"


def normalize_follow_up_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    cleaned = clean_optional(value)
    if not cleaned:
        return None
    try:
        return date.fromisoformat(cleaned)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Path extractors
# ---------------------------------------------------------------------------

def extract_contact_id(path: str) -> int | None:
    match = re.fullmatch(r"/contacts/(\d+)/execute", path)
    return int(match.group(1)) if match else None


def extract_contact_history_id(path: str) -> int | None:
    match = re.fullmatch(r"/contacts/(\d+)/history", path)
    return int(match.group(1)) if match else None


def extract_import_id(path: str) -> int | None:
    match = re.fullmatch(r"/imports/(\d+)(?:/confirm)?", path)
    return int(match.group(1)) if match else None


# ---------------------------------------------------------------------------
# Action & business logic helpers
# ---------------------------------------------------------------------------

def infer_follow_up_date_for_action(action: object) -> date | None:
    normalized = normalize_next_action(action)
    today = datetime.now(timezone.utc).date()
    if normalized == "enviar":
        return today + timedelta(days=3)
    if normalized == "seguir":
        return today + timedelta(days=7)
    return None


def resolve_contact_action_result(action: str, contact: dict) -> tuple[str, str, str | None, str]:
    company = contact.get("company") or "la empresa"
    name = contact.get("name") or "el contacto"
    if action == "portal":
        return (
            "portal",
            "revisar_manual",
            None,
            f"Portal revisado para {company}; queda fuera de la bandeja operativa hasta nueva decision.",
        )
    if action == "descartar":
        return (
            "sacar",
            "revisar_manual",
            None,
            f"Contacto descartado para futuras corridas en {company}.",
        )
    if action == "seguir":
        return (
            "seguimiento",
            "seguir",
            infer_follow_up_date_for_action("seguir"),
            f"Seguimiento realizado con {name} en {company}. Reingresa a la cola para proxima revision.",
        )
    return (
        "seguimiento",
        "seguir",
        infer_follow_up_date_for_action("enviar"),
        f"Envio inicial realizado a {name} en {company}; queda marcado para seguimiento.",
    )


def merge_notes(existing: object, addition: str | None) -> str | None:
    previous = clean_optional(existing)
    extra = clean_optional(addition)
    if previous and extra:
        return f"{previous}\n{extra}"
    return previous or extra


def build_executed_message(contact: dict, action: str) -> str:
    company = contact.get("company") or "la empresa"
    name = contact.get("name") or "el contacto"
    if action == "portal":
        return f"Portal revisado para {company}. Definir si conviene volver a cargar o esperar vacante."
    if action == "descartar":
        return f"Contacto descartado en {company}. No incluir en la siguiente corrida."
    if action == "seguir":
        return f"Seguimiento realizado con {name} en {company}. Esperar respuesta o nueva oportunidad."
    return f"Envio realizado a {name} en {company}. Preparar seguimiento corto si no responde."


def build_structured_action_note(
    action: str,
    portal_url: str | None,
    portal_status: str | None,
    discard_reason: str | None,
) -> str | None:
    if action == "portal":
        parts = []
        if portal_status:
            parts.append(f"Estado portal: {portal_status}.")
        if portal_url:
            parts.append(f"Link portal: {portal_url}.")
        return " ".join(parts) or None
    if action == "descartar" and discard_reason:
        return f"Motivo descarte: {discard_reason}."
    return None


def build_action_draft(contact: dict, action: str) -> dict | None:
    if action not in {"enviar", "seguir"}:
        return None
    email = clean_optional(contact.get("email"))
    if not email:
        return None
    subject = build_draft_subject(contact, action)
    body = build_draft_body(contact, action)
    query = urlencode({"subject": subject, "body": body}, quote_via=quote)
    return {
        "to": email,
        "subject": subject,
        "body": body,
        "mailto_url": f"mailto:{quote(email)}?{query}",
    }


def build_draft_subject(contact: dict, action: str) -> str:
    company = contact.get("company") or "tu empresa"
    if action == "seguir":
        return f"Seguimiento - postulacion para {company}"
    return f"Postulacion y CV - {contact.get('name') or company}"


def build_draft_body(contact: dict, action: str) -> str:
    name = contact.get("name") or "Hola"
    company = contact.get("company") or "su empresa"
    if action == "seguir":
        return (
            f"{name},\n\n"
            f"Queria retomar mi contacto anterior respecto de oportunidades en {company}. "
            "Quedo a disposicion para ampliar informacion y volver a compartir mi CV actualizado.\n\n"
            "Muchas gracias por tu tiempo.\n"
            "Gabriel"
        )
    return (
        f"{name},\n\n"
        f"Te comparto mi CV para ser considerado en futuras oportunidades dentro de {company}. "
        "Cuento con experiencia en entornos operativos y administrativos, y quedo disponible para ampliar informacion.\n\n"
        "Muchas gracias por tu tiempo.\n"
        "Gabriel"
    )


# ---------------------------------------------------------------------------
# Reporting helpers
# ---------------------------------------------------------------------------

def parse_iso_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    cleaned = clean_optional(value)
    if not cleaned:
        return None
    try:
        return date.fromisoformat(cleaned)
    except ValueError:
        return None


def parse_iso_datetime(value: object) -> datetime | None:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    cleaned = clean_optional(value)
    if not cleaned:
        return None
    try:
        parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_metadata_json(value: object) -> dict:
    if not value:
        return {}
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def count_actions_since(history: list[dict], threshold: datetime) -> dict:
    return count_actions_between(history, threshold, None)


def count_actions_between(history: list[dict], start: datetime, end: datetime | None) -> dict:
    counters = {"enviar": 0, "seguir": 0, "portal": 0, "descartar": 0}
    for row in history:
        created_at = parse_iso_datetime(row.get("created_at"))
        if created_at is None or created_at < start:
            continue
        if end is not None and created_at >= end:
            continue
        metadata = parse_metadata_json(row.get("metadata_json"))
        action = normalize_next_action(metadata.get("action"))
        if action in counters:
            counters[action] += 1
    return counters


def build_reporting_overview(contacts: list[dict], history: list[dict]) -> dict:
    today = datetime.now(timezone.utc).date()
    week_end = today + timedelta(days=6)
    queue = {"overdue": 0, "due_today": 0, "due_this_week": 0, "without_date": 0, "active_total": 0}
    actions = {action: 0 for action in ("enviar", "seguir", "portal", "descartar", "revisar_manual")}
    statuses: dict[str, int] = {}
    portal_statuses = {"aplicado": 0, "pendiente": 0, "revisar": 0, "total": 0}
    discard_reasons: dict[str, int] = {}

    for contact in contacts:
        next_action = normalize_next_action(contact.get("next_action"))
        status = normalize_status(contact.get("status"))
        follow_up = parse_iso_date(contact.get("follow_up_date"))
        portal_status = clean_optional(contact.get("portal_status"))
        discard_reason = clean_optional(contact.get("discard_reason"))

        statuses[status] = statuses.get(status, 0) + 1
        actions[next_action] = actions.get(next_action, 0) + 1

        if next_action in {"enviar", "seguir", "portal", "descartar"}:
            queue["active_total"] += 1

        if next_action in {"enviar", "seguir", "portal"}:
            if follow_up is None:
                queue["without_date"] += 1
            elif follow_up < today:
                queue["overdue"] += 1
            elif follow_up == today:
                queue["due_today"] += 1
            elif follow_up <= week_end:
                queue["due_this_week"] += 1

        if status == "portal":
            portal_statuses["total"] += 1
            normalized_ps = (portal_status or "pendiente").lower()
            if normalized_ps not in portal_statuses:
                normalized_ps = "pendiente"
            portal_statuses[normalized_ps] += 1

        if status == "sacar":
            normalized_dr = (discard_reason or "sin_detalle").lower()
            discard_reasons[normalized_dr] = discard_reasons.get(normalized_dr, 0) + 1

    now = datetime.now(timezone.utc)
    last_24h = count_actions_since(history, now - timedelta(hours=24))
    last_7d = count_actions_since(history, now - timedelta(days=7))
    previous_7d = count_actions_between(history, now - timedelta(days=14), now - timedelta(days=7))

    return {
        "generated_at": now_utc(),
        "snapshot_date": today,
        "queue": queue,
        "actions": actions,
        "statuses": [
            {"key": k, "label": k.replace("_", " "), "count": v}
            for k, v in sorted(statuses.items(), key=lambda item: (-item[1], item[0]))
        ],
        "pipeline": {
            "by_status": [
                {"key": k, "label": k.replace("_", " "), "count": v}
                for k, v in sorted(statuses.items(), key=lambda item: (-item[1], item[0]))
            ],
            "by_action": [
                {"key": k, "label": k.replace("_", " "), "count": v}
                for k, v in sorted(actions.items(), key=lambda item: (-item[1], item[0]))
            ],
        },
        "outcomes": {
            "portal": portal_statuses,
            "discard": {
                "total": sum(discard_reasons.values()),
                "reasons": [
                    {"key": k, "label": k.replace("_", " "), "count": v}
                    for k, v in sorted(discard_reasons.items(), key=lambda item: (-item[1], item[0]))
                ],
            },
        },
        "activity": {
            "last_24h": last_24h,
            "last_7d": last_7d,
            "previous_7d": previous_7d,
            "deltas_7d": {
                key: last_7d.get(key, 0) - previous_7d.get(key, 0)
                for key in ("enviar", "seguir", "portal", "descartar")
            },
        },
    }


def build_reporting_overview_payload(session) -> dict:
    contact_rows = session.execute(
        text("""
            SELECT id, status, next_action, follow_up_date, portal_status, discard_reason, updated_at
            FROM contacts
        """)
    ).fetchall()
    cutoff = datetime.now(timezone.utc) - timedelta(days=14)
    history_rows = session.execute(
        text("""
            SELECT event_type, metadata_json, created_at
            FROM history
            WHERE event_type = 'contact.action_executed'
              AND created_at >= :cutoff
            ORDER BY created_at DESC, id DESC
        """),
        {"cutoff": cutoff},
    ).fetchall()
    contacts = [row_to_dict(row) for row in contact_rows]
    history = [row_to_dict(row) for row in history_rows]
    return build_reporting_overview(contacts, history)


def persist_reporting_snapshot(session, overview: dict) -> None:
    snapshot_date = overview.get("snapshot_date")
    queue = overview.get("queue", {})
    now = now_utc()
    session.execute(
        text("""
            INSERT INTO reporting_snapshots (
                snapshot_date, total_contacts, active_total,
                overdue_count, due_today_count, due_this_week_count,
                without_date_count, statuses_json, actions_json,
                created_at, updated_at
            )
            VALUES (
                :snapshot_date, :total_contacts, :active_total,
                :overdue_count, :due_today_count, :due_this_week_count,
                :without_date_count, :statuses_json, :actions_json,
                :created_at, :updated_at
            )
            ON CONFLICT (snapshot_date) DO UPDATE SET
                total_contacts = EXCLUDED.total_contacts,
                active_total = EXCLUDED.active_total,
                overdue_count = EXCLUDED.overdue_count,
                due_today_count = EXCLUDED.due_today_count,
                due_this_week_count = EXCLUDED.due_this_week_count,
                without_date_count = EXCLUDED.without_date_count,
                statuses_json = EXCLUDED.statuses_json,
                actions_json = EXCLUDED.actions_json,
                updated_at = EXCLUDED.updated_at
        """),
        {
            "snapshot_date": snapshot_date,
            "total_contacts": int(sum(
                item.get("count", 0) for item in overview.get("pipeline", {}).get("by_status", [])
            )),
            "active_total": int(queue.get("active_total", 0)),
            "overdue_count": int(queue.get("overdue", 0)),
            "due_today_count": int(queue.get("due_today", 0)),
            "due_this_week_count": int(queue.get("due_this_week", 0)),
            "without_date_count": int(queue.get("without_date", 0)),
            "statuses_json": json.dumps(
                overview.get("pipeline", {}).get("by_status", []), ensure_ascii=True
            ),
            "actions_json": json.dumps(
                overview.get("pipeline", {}).get("by_action", []), ensure_ascii=True
            ),
            "created_at": now,
            "updated_at": now,
        },
    )


def get_previous_reporting_snapshot(session, snapshot_date: str) -> dict | None:
    row = session.execute(
        text("""
            SELECT snapshot_date, total_contacts, active_total, overdue_count,
                   due_today_count, due_this_week_count, without_date_count,
                   statuses_json, actions_json, created_at, updated_at
            FROM reporting_snapshots
            WHERE snapshot_date < :snapshot_date
            ORDER BY snapshot_date DESC
            LIMIT 1
        """),
        {"snapshot_date": snapshot_date},
    ).fetchone()
    return row_to_dict(row) if row is not None else None


def get_recent_reporting_snapshots(session, limit: int) -> list[dict]:
    rows = session.execute(
        text("""
            SELECT snapshot_date, total_contacts, active_total, overdue_count,
                   due_today_count, due_this_week_count, without_date_count
            FROM reporting_snapshots
            ORDER BY snapshot_date DESC
            LIMIT :limit
        """),
        {"limit": limit},
    ).fetchall()
    return [row_to_dict(row) for row in rows]


def build_stock_comparison(overview: dict, previous_snapshot: dict | None) -> dict:
    queue = overview.get("queue", {})
    current = {
        "total_contacts": int(sum(
            item.get("count", 0) for item in overview.get("pipeline", {}).get("by_status", [])
        )),
        "active_total": int(queue.get("active_total", 0)),
        "overdue_count": int(queue.get("overdue", 0)),
        "without_date_count": int(queue.get("without_date", 0)),
    }
    if previous_snapshot is None:
        return {
            "previous_snapshot_date": None,
            "current": current,
            "deltas": {"total_contacts": 0, "active_total": 0, "overdue_count": 0, "without_date_count": 0},
        }
    return {
        "previous_snapshot_date": previous_snapshot.get("snapshot_date"),
        "current": current,
        "deltas": {
            "total_contacts": current["total_contacts"] - int(previous_snapshot.get("total_contacts", 0)),
            "active_total": current["active_total"] - int(previous_snapshot.get("active_total", 0)),
            "overdue_count": current["overdue_count"] - int(previous_snapshot.get("overdue_count", 0)),
            "without_date_count": current["without_date_count"] - int(previous_snapshot.get("without_date_count", 0)),
        },
    }


def build_reporting_snapshots_csv(snapshots: list[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([
        "snapshot_date", "total_contacts", "active_total",
        "overdue_count", "due_today_count", "due_this_week_count", "without_date_count",
    ])
    for s in snapshots:
        writer.writerow([
            s.get("snapshot_date", ""), s.get("total_contacts", 0), s.get("active_total", 0),
            s.get("overdue_count", 0), s.get("due_today_count", 0),
            s.get("due_this_week_count", 0), s.get("without_date_count", 0),
        ])
    return buffer.getvalue()


def build_reporting_overview_csv(overview: dict) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["section", "metric", "value"])
    writer.writerow(["meta", "snapshot_date", overview.get("snapshot_date", "")])
    writer.writerow(["meta", "generated_at", overview.get("generated_at", "")])
    for key, value in (overview.get("queue") or {}).items():
        writer.writerow(["queue", key, value])
    for key, value in (overview.get("actions") or {}).items():
        writer.writerow(["actions", key, value])
    for key, value in (overview.get("activity", {}).get("last_24h") or {}).items():
        writer.writerow(["activity_last_24h", key, value])
    for key, value in (overview.get("activity", {}).get("last_7d") or {}).items():
        writer.writerow(["activity_last_7d", key, value])
    for key, value in (overview.get("activity", {}).get("previous_7d") or {}).items():
        writer.writerow(["activity_previous_7d", key, value])
    for key, value in (overview.get("activity", {}).get("deltas_7d") or {}).items():
        writer.writerow(["activity_deltas_7d", key, value])
    for key, value in (overview.get("stock_comparison", {}).get("current") or {}).items():
        writer.writerow(["stock_current", key, value])
    for key, value in (overview.get("stock_comparison", {}).get("deltas") or {}).items():
        writer.writerow(["stock_deltas", key, value])
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Contact service functions
# ---------------------------------------------------------------------------

_CONTACT_COLS = (
    "id, email, name, company, title, status, next_action, suggested_message, "
    "follow_up_date, portal_url, portal_status, discard_reason, source, notes, "
    "bounced_at, bounce_reason, industry, alternative_email, autoreply_reason, "
    "replied_at, reply_seen_at, reply_kind, last_sent_at, send_counter_reset_at, "
    "derivation_kind, derivation_target, derivation_status, derivation_at, "
    "created_at, updated_at"
)


def get_contacts(limit: int = 500, offset: int = 0) -> list[dict]:
    """Contactos con su próximo envío: next_job_scheduled_at ("no antes de") y
    next_job_estimated_at (hora estimada real según el ritmo de envío)."""
    from modules import send_rules

    with get_session() as session:
        rows = session.execute(
            text(f"""
                SELECT {_CONTACT_COLS}, ej.job_scheduled_at AS next_job_scheduled_at,
                       ej.job_id AS next_job_id, ej.job_is_reminder AS next_job_is_reminder,
                       ej.job_note AS next_job_note
                FROM contacts c
                LEFT JOIN LATERAL (
                    -- alias propios: _CONTACT_COLS usa "id" sin prefijo y un
                    -- segundo "id" acá lo vuelve ambiguo (error de la base)
                    SELECT id AS job_id, scheduled_at AS job_scheduled_at,
                           COALESCE(is_reminder, FALSE) AS job_is_reminder,
                           error_message AS job_note FROM email_jobs
                    WHERE contact_id = c.id AND status = 'pending'
                    ORDER BY scheduled_at ASC LIMIT 1
                ) ej ON true
                ORDER BY c.id DESC LIMIT :limit OFFSET :offset
            """),
            {"limit": limit, "offset": offset},
        ).fetchall()
        contacts = [row_to_dict(row) for row in rows]
        estimates: dict = {}
        if any(c.get("next_job_id") for c in contacts):
            try:
                pending = [row_to_dict(r) for r in session.execute(text("""
                    SELECT id, scheduled_at FROM email_jobs
                    WHERE status IN ('pending', 'processing')
                    ORDER BY scheduled_at ASC, id ASC
                """)).fetchall()]
                rules = send_rules.load_rules(session)
                sent_today, last_sent = session.execute(text(
                    "SELECT COUNT(*), MAX(sent_at) FROM email_jobs WHERE sent_at >= :t0"
                ), {"t0": _today_start_utc()}).fetchone()
                estimates = estimate_send_times(pending, rules, int(sent_today or 0), last_sent, now_utc())
            except Exception as exc:  # la estimación nunca debe romper el listado
                print(f"[contacts] No se pudo estimar horarios: {exc}")
    for c in contacts:
        est = estimates.get(c.pop("next_job_id", None))
        c["next_job_estimated_at"] = est.isoformat() if est else None
    return contacts


def delete_contact(contact_id: int) -> dict:
    with get_session() as session:
        row = session.execute(
            text("SELECT id, email FROM contacts WHERE id = :id"), {"id": contact_id}
        ).fetchone()
        if not row:
            raise ServiceError("Contacto no encontrado.", HTTPStatus.NOT_FOUND)
        # Los jobs pendientes se borran por ON DELETE CASCADE — informarlo al caller
        pending_jobs = session.execute(
            text("SELECT COUNT(*) FROM email_jobs WHERE contact_id = :id AND status = 'pending'"),
            {"id": contact_id},
        ).scalar()
        session.execute(text("DELETE FROM contacts WHERE id = :id"), {"id": contact_id})
    return {"deleted": contact_id, "cancelled_jobs": int(pending_jobs or 0)}


def _pct(a: int, b: int) -> int | None:
    return round(100 * a / b) if b else None


def calcular_metricas(session, since: datetime | None = None) -> dict:
    """ÚNICA fuente de las métricas de envío (Hoy, Estadísticas, menú).

    since=None → histórico total; since=medianoche ART → solo hoy.
    - enviados: mails que salieron de verdad (status sent o bounced).
    - rebotados: de esos, los que rebotaron. entregados = enviados − rebotados.
    - fallidos: nunca salieron (error al enviar). No cuentan como enviados.
    - contactados: personas distintas que recibieron al menos un mail.
    - respuestas: personas que contestaron DE VERDAD (sin auto-respuestas).
    - autorespuestas: "fuera de oficina", licencias, etc. (dato aparte).
    - sin_ver: respuestas reales todavía no marcadas como vistas (siempre total).
    """
    t0 = since or datetime(1970, 1, 1, tzinfo=timezone.utc)
    j = session.execute(text("""
        SELECT
          COUNT(*) FILTER (WHERE sent_at >= :t0 AND status IN ('sent', 'bounced'))  AS enviados,
          COUNT(*) FILTER (WHERE sent_at >= :t0 AND status = 'bounced')             AS rebotados,
          COUNT(*) FILTER (WHERE status = 'failed'
                           AND COALESCE(scheduled_at, created_at) >= :t0)           AS fallidos,
          COUNT(DISTINCT contact_id) FILTER (WHERE sent_at >= :t0
                           AND status IN ('sent', 'bounced'))                       AS contactados
        FROM email_jobs
    """), {"t0": t0}).fetchone()
    en_cola = session.execute(text("""
        SELECT COUNT(*) FROM email_jobs
        WHERE status IN ('pending', 'processing')
          AND (CAST(:hoy AS BOOLEAN) IS FALSE OR scheduled_at < :t1)
    """), {"hoy": since is not None, "t1": (since or now_utc()) + timedelta(days=1)}).scalar()
    c = session.execute(text("""
        SELECT
          COUNT(*) FILTER (WHERE replied_at >= :t0 AND reply_kind = 'real')          AS respuestas,
          COUNT(*) FILTER (WHERE replied_at >= :t0 AND reply_kind = 'auto')          AS autorespuestas,
          COUNT(*) FILTER (WHERE replied_at >= :t0 AND reply_kind = 'derivacion')    AS derivaciones,
          COUNT(*) FILTER (WHERE bounced_at >= :t0)                                  AS contactos_rebotados,
          COUNT(*) FILTER (WHERE replied_at IS NOT NULL AND reply_kind = 'real'
                           AND reply_seen_at IS NULL)                                AS sin_ver
        FROM contacts
    """), {"t0": t0}).fetchone()
    enviados, rebotados, fallidos, contactados = (int(x or 0) for x in j)
    respuestas, autorespuestas, derivaciones, contactos_rebotados, sin_ver = (int(x or 0) for x in c)
    entregados = max(0, enviados - rebotados)
    return {
        "periodo": "hoy" if since else "total",
        "enviados": enviados,
        "entregados": entregados,
        "rebotados": rebotados,
        "fallidos": fallidos,
        "en_cola": int(en_cola or 0),
        "contactados": contactados,
        "respuestas": respuestas,
        "autorespuestas": autorespuestas,
        "derivaciones": derivaciones,
        "contactos_rebotados": contactos_rebotados,
        "sin_ver": sin_ver,
        "tasa_entrega": _pct(entregados, enviados),
        "tasa_rebote": _pct(rebotados, enviados),
        "tasa_respuesta": _pct(respuestas, contactados),
    }


def get_metrics() -> dict:
    with get_session() as session:
        return {
            "total": calcular_metricas(session),
            "hoy": calcular_metricas(session, since=_today_start_utc()),
        }


def get_summary() -> dict:
    with get_session() as session:
        total_contacts = session.execute(text("SELECT COUNT(*) FROM contacts")).fetchone()[0]
        total_companies = session.execute(text(
            "SELECT COUNT(DISTINCT company) FROM contacts WHERE company IS NOT NULL AND TRIM(company) <> ''"
        )).fetchone()[0]
        priority_contacts = session.execute(text(
            "SELECT COUNT(*) FROM contacts WHERE lower(status) = 'prioridad'"
        )).fetchone()[0]
        review_contacts = session.execute(text(
            "SELECT COUNT(*) FROM contacts WHERE lower(status) = 'revisar'"
        )).fetchone()[0]
        imports_count = session.execute(text("SELECT COUNT(*) FROM imports")).fetchone()[0]
        draft_imports = session.execute(text(
            "SELECT COUNT(*) FROM imports WHERE status = 'draft'"
        )).fetchone()[0]
        confirmed_imports = session.execute(text(
            "SELECT COUNT(*) FROM imports WHERE status = 'confirmed'"
        )).fetchone()[0]
        metrics = calcular_metricas(session)
    return {
        "metrics": metrics,
        "total_contacts": int(total_contacts),
        "total_companies": int(total_companies),
        "priority_contacts": int(priority_contacts),
        "review_contacts": int(review_contacts),
        "imports_count": int(imports_count),
        "draft_imports": int(draft_imports),
        "confirmed_imports": int(confirmed_imports),
    }


def get_contact_history(contact_id: int) -> list[dict]:
    with get_session() as session:
        row = session.execute(
            text("SELECT id FROM contacts WHERE id = :id"),
            {"id": contact_id},
        ).fetchone()
        if row is None:
            raise ServiceError("Contacto no encontrado.", HTTPStatus.NOT_FOUND)
        # Consulta por entidad (indexada) — todos los eventos de contacto
        # registran entity_id, por lo que el match por substring ya no es necesario.
        rows = session.execute(
            text("""
                SELECT id, event_type, entity_type, entity_id, message, metadata_json, created_at
                FROM history
                WHERE entity_type = 'contact' AND entity_id = :contact_id
                ORDER BY created_at DESC, id DESC
                LIMIT 30
            """),
            {"contact_id": str(contact_id)},
        ).fetchall()
    return [row_to_dict(row) for row in rows]


def create_contact(payload: dict) -> dict:
    email = str(payload.get("email", "")).strip().lower()
    name = str(payload.get("name", "")).strip()
    if not VALID_EMAIL_RE.fullmatch(email):
        raise ServiceError("Formato de email inválido.", HTTPStatus.UNPROCESSABLE_ENTITY)

    now = now_utc()
    with get_session() as session:
        existing = session.execute(
            text("SELECT id FROM contacts WHERE email = :email"),
            {"email": email},
        ).fetchone()
        if existing is not None:
            raise ServiceError("Ya existe un contacto con ese email.", HTTPStatus.CONFLICT)

        # Rubro: usar el explícito si es válido; si no, clasificar por empresa
        company = clean_optional(payload.get("company"))
        industry = (
            payload.get("industry")
            if payload.get("industry") in industry_service.VALID_SECTORS
            else industry_service.resolve_industry(session, company)
        )
        result = session.execute(
            text(f"""
                INSERT INTO contacts (
                    email, name, company, title, status, next_action, suggested_message,
                    follow_up_date, portal_url, portal_status, discard_reason, source, notes,
                    industry, created_at, updated_at
                )
                VALUES (
                    :email, :name, :company, :title, :status, :next_action, :suggested_message,
                    :follow_up_date, :portal_url, :portal_status, :discard_reason, :source, :notes,
                    :industry, :created_at, :updated_at
                )
                RETURNING id
            """),
            {
                "email": email,
                "name": name,
                "company": company,
                "industry": industry,
                "title": clean_optional(payload.get("title")),
                "status": normalize_status(payload.get("status", "mantener")),
                "next_action": normalize_next_action(payload.get("next_action")),
                "suggested_message": clean_optional(payload.get("suggested_message")),
                "follow_up_date": (
                    normalize_follow_up_date(payload.get("follow_up_date"))
                    or infer_follow_up_date_for_action(payload.get("next_action"))
                ),
                "portal_url": clean_optional(payload.get("portal_url")),
                "portal_status": clean_optional(payload.get("portal_status")),
                "discard_reason": clean_optional(payload.get("discard_reason")),
                "source": str(payload.get("source", "manual")).strip() or "manual",
                "notes": clean_optional(payload.get("notes")),
                "created_at": now,
                "updated_at": now,
            },
        )
        contact_id = int(result.fetchone()[0])
        insert_history(
            session,
            event_type="contact.created",
            entity_type="contact",
            entity_id=str(contact_id),
            message=f"Contacto {email} creado",
            metadata_json=json.dumps({"email": email, "name": name}, ensure_ascii=True),
        )
        _auto_create_email_job(
            session, contact_id, payload.get("next_action", ""),
            schedule_id=payload.get("schedule_id"),
        )
        row = session.execute(
            text(f"SELECT {_CONTACT_COLS} FROM contacts WHERE id = :id"),
            {"id": contact_id},
        ).fetchone()
        # Aviso (no bloquea ni une): ¿ya hay una casilla casi igual en la empresa?
        from modules.email_validation import similar_mailboxes
        same_domain = [r[0] for r in session.execute(
            text("SELECT email FROM contacts WHERE id <> :id AND lower(email) LIKE :dom"),
            {"id": contact_id, "dom": "%@" + email.rsplit("@", 1)[-1]},
        ).fetchall()]
    result = row_to_dict(row)
    result["warnings"] = [
        f"Ya tenés una casilla parecida en la misma empresa: {twin} (¿es la misma escrita de otra forma?)"
        for twin in similar_mailboxes(email, same_domain)[:3]
    ]
    return result


# Etiquetas en español para mostrar en el historial
_FIELD_LABEL_ES = {
    "email":             "email",
    "name":              "nombre",
    "company":           "empresa",
    "title":             "cargo",
    "status":            "estado",
    "next_action":       "acción",
    "suggested_message": "mensaje sugerido",
    "follow_up_date":    "fecha de seguimiento",
    "portal_url":        "URL portal",
    "portal_status":     "estado portal",
    "discard_reason":    "motivo de descarte",
    "notes":             "notas",
    "industry":          "rubro",
    "alternative_email": "email alternativo",
    "autoreply_reason":  "motivo auto-respuesta",
}

# Campos editables vía PATCH y su normalizador correspondiente
_UPDATABLE_CONTACT_FIELDS = {
    "email": normalize_email,
    "name": clean_name,
    "company": clean_optional,
    "title": clean_optional,
    "status": normalize_status,
    "next_action": normalize_next_action,
    "suggested_message": clean_optional,
    "follow_up_date": normalize_follow_up_date,
    "portal_url": clean_optional,
    "portal_status": clean_optional,
    "discard_reason": clean_optional,
    "notes": clean_optional,
    "industry": clean_optional,
    "alternative_email": clean_optional,
    "autoreply_reason": clean_optional,
}


def update_contact(contact_id: int, payload: dict) -> dict:
    """Actualización parcial de un contacto. Sólo toca los campos presentes."""
    updates: dict = {}
    for field, normalizer in _UPDATABLE_CONTACT_FIELDS.items():
        if field in payload:
            updates[field] = normalizer(payload[field])

    if not updates:
        raise ServiceError("No hay campos para actualizar.", HTTPStatus.UNPROCESSABLE_ENTITY)

    if "email" in updates:
        email = updates["email"]
        if not email or not VALID_EMAIL_RE.fullmatch(email):
            raise ServiceError("Formato de email inválido.", HTTPStatus.UNPROCESSABLE_ENTITY)

    if "industry" in updates and updates["industry"] is not None \
            and updates["industry"] not in industry_service.VALID_SECTORS:
        raise ServiceError(
            f"Rubro inválido: {updates['industry']}. Valores permitidos: "
            f"{', '.join(sorted(industry_service.VALID_SECTORS))}.",
            HTTPStatus.UNPROCESSABLE_ENTITY,
        )
    with get_session() as session:
        row = session.execute(
            text(f"SELECT {_CONTACT_COLS} FROM contacts WHERE id = :id"),
            {"id": contact_id},
        ).fetchone()
        if row is None:
            raise ServiceError("Contacto no encontrado.", HTTPStatus.NOT_FOUND)
        previous = row_to_dict(row)

        if "email" in updates and updates["email"] != previous["email"]:
            duplicate = session.execute(
                text("SELECT id FROM contacts WHERE email = :email AND id != :id"),
                {"email": updates["email"], "id": contact_id},
            ).fetchone()
            if duplicate is not None:
                raise ServiceError("Ya existe un contacto con ese email.", HTTPStatus.CONFLICT)

        # Si cambió la empresa pero no se especificó rubro → reclasificar
        if "company" in updates and "industry" not in updates:
            updates["industry"] = industry_service.resolve_industry(session, updates["company"])
        # Si se cambió el rubro manualmente → persistir en company_sectors
        elif "industry" in updates and updates["industry"]:
            contact_company = updates.get("company") or previous.get("company")
            if contact_company:
                industry_service.save_company_sector(session, contact_company, updates["industry"])

        updates["updated_at"] = now_utc()
        _CONTACT_UPDATE_ALLOWED = frozenset(_UPDATABLE_CONTACT_FIELDS) | {"updated_at"}
        set_clause, safe_updates = _build_set_clause(updates, _CONTACT_UPDATE_ALLOWED)
        params = {**safe_updates, "id": contact_id}
        session.execute(
            text(f"UPDATE contacts SET {set_clause} WHERE id = :id"), params
        )

        # Al pausar un contacto ("sacar"), cancelar los envíos que quedaron programados
        cancelled_jobs = 0
        if updates.get("status") == "sacar":
            result = session.execute(
                text("DELETE FROM email_jobs WHERE contact_id = :id AND status = 'pending'"),
                {"id": contact_id},
            )
            cancelled_jobs = result.rowcount or 0

        changed_fields = [f for f in updates if f != "updated_at"]
        changed_labels = [_FIELD_LABEL_ES.get(f, f) for f in changed_fields]
        insert_history(
            session,
            event_type="contact.updated",
            entity_type="contact",
            entity_id=str(contact_id),
            message=f"Contacto {previous.get('email')} actualizado: {', '.join(changed_labels)}",
            metadata_json=json.dumps(
                {
                    "contact_id": contact_id,
                    "changed_fields": changed_fields,
                    "previous": {f: previous.get(f) for f in changed_fields},
                },
                ensure_ascii=True,
                default=str,
            ),
        )

        # Si next_action cambió a enviar/seguir y no hay job vivo, crear uno
        # ('processing' cuenta como vivo — la cola circular crea el siguiente)
        new_action = normalize_next_action(updates.get("next_action", ""))
        prev_action = normalize_next_action(previous.get("next_action", ""))
        # Volver a la cola a mano (botón Reanudar o edición) = empezar de cero:
        # se reinicia el contador, así recibe un mail y, si no responde, un
        # recordatorio — aunque antes hubiera recibido 10.
        if new_action in {"enviar", "seguir"} and prev_action not in {"enviar", "seguir"}:
            _reset_send_counter(session, contact_id)
        if new_action in {"enviar", "seguir"} and new_action != prev_action:
            existing_job = session.execute(
                text("SELECT id FROM email_jobs WHERE contact_id = :id AND status IN ('pending', 'processing') LIMIT 1"),
                {"id": contact_id},
            ).fetchone()
            if existing_job is None:
                _auto_create_email_job(session, contact_id, new_action)

        updated = session.execute(
            text(f"SELECT {_CONTACT_COLS} FROM contacts WHERE id = :id"),
            {"id": contact_id},
        ).fetchone()
    return {**row_to_dict(updated), "cancelled_jobs": cancelled_jobs}


DERIVATION_ACTIONS = {"hecha", "descartada", "usar_mail"}


def derivation_action(contact_id: int, action: str) -> dict:
    """Cierra la tarea de una derivación (sección "Te derivaron" de Hoy).

    - hecha: ya se postuló en el portal / ya escribió a la otra casilla.
    - descartada: no le interesa.
    - usar_mail: (derivación a otra casilla) el contacto pasa a esa dirección
      y vuelve a la cola desde cero (mismo flujo que "Usar el mail alternativo").
    """
    if action not in DERIVATION_ACTIONS:
        raise ServiceError("Acción inválida.", HTTPStatus.UNPROCESSABLE_ENTITY)
    with get_session() as session:
        row = session.execute(text(
            "SELECT derivation_kind, derivation_target FROM contacts WHERE id = :id"
        ), {"id": contact_id}).fetchone()
        if row is None:
            raise ServiceError("Contacto no encontrado.", HTTPStatus.NOT_FOUND)
        kind, target = row[0], row[1]
        if not kind:
            raise ServiceError("Este contacto no tiene una derivación.", HTTPStatus.UNPROCESSABLE_ENTITY)
        if action == "usar_mail" and kind != "email":
            raise ServiceError("Esta derivación es a un portal, no a otra casilla.",
                               HTTPStatus.UNPROCESSABLE_ENTITY)
    if action == "usar_mail":
        use_alternative_email(contact_id)  # valida duplicados y reencola
        action = "hecha"
    now = now_utc()
    with get_session() as session:
        session.execute(text("""
            UPDATE contacts
            SET derivation_status = :st, reply_seen_at = :now,
                portal_status = CASE WHEN derivation_kind = 'portal' AND :st = 'hecha'
                                     THEN 'aplicado' ELSE portal_status END,
                updated_at = :now
            WHERE id = :id
        """), {"st": action, "now": now, "id": contact_id})
        verbo = "Tarea hecha" if action == "hecha" else "Tarea descartada"
        insert_history(session, event_type="contact.derivation", entity_type="contact",
                       entity_id=str(contact_id), message=f"{verbo}: {target}")
        row = session.execute(text(f"SELECT {_CONTACT_COLS} FROM contacts WHERE id = :id"),
                              {"id": contact_id}).fetchone()
    return row_to_dict(row)


_DOMAIN_RE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")


def _normalize_domain(value: str | None) -> str:
    d = (value or "").strip().lower()
    d = d.split("@")[-1]
    for prefix in ("https://", "http://", "www."):
        if d.startswith(prefix):
            d = d[len(prefix):]
    return d.split("/")[0].strip(".")


def _company_key_from_name(name: str) -> str:
    import unicodedata
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")


def list_company_domains() -> list[dict]:
    """Empresas con varios dominios: [{company_key, company_name, domains: [...]}]."""
    with get_session() as session:
        rows = session.execute(text("""
            SELECT company_key, MAX(company_name), array_agg(domain ORDER BY domain)
            FROM company_domains GROUP BY company_key ORDER BY MAX(company_name), company_key
        """)).fetchall()
    return [{"company_key": r[0], "company_name": r[1] or r[0], "domains": list(r[2] or [])}
            for r in rows]


def add_company_domain(domain: str, company_name: str) -> list[dict]:
    from modules.send_rules import PUBLIC_DOMAINS
    dom = _normalize_domain(domain)
    name = (company_name or "").strip()
    if not _DOMAIN_RE.fullmatch(dom):
        raise ServiceError("Escribí un dominio, por ejemplo onetetra.com.", HTTPStatus.UNPROCESSABLE_ENTITY)
    if dom in PUBLIC_DOMAINS:
        raise ServiceError("Gmail, Hotmail y similares no son una empresa.", HTTPStatus.UNPROCESSABLE_ENTITY)
    key = _company_key_from_name(name)
    if not key:
        raise ServiceError("Escribí el nombre de la empresa.", HTTPStatus.UNPROCESSABLE_ENTITY)
    with get_session() as session:
        session.execute(text("""
            INSERT INTO company_domains (domain, company_key, company_name)
            VALUES (:d, :k, :n)
            ON CONFLICT (domain) DO UPDATE SET company_key = :k, company_name = :n
        """), {"d": dom, "k": key, "n": name})
        session.execute(text("UPDATE company_domains SET company_name = :n WHERE company_key = :k"),
                        {"n": name, "k": key})
        insert_history(session, event_type="company.domain", entity_type="company",
                       entity_id=key, message=f"{dom} se cuenta como la empresa {name}")
    return list_company_domains()


def delete_company_domain(domain: str) -> list[dict]:
    dom = _normalize_domain(domain)
    with get_session() as session:
        session.execute(text("DELETE FROM company_domains WHERE domain = :d"), {"d": dom})
    return list_company_domains()


def use_alternative_email(contact_id: int) -> dict:
    """Pasa a usar el mail alternativo que trajo una auto-respuesta
    ("ya no trabajo acá, escribile a …") o que se cargó a mano.

    Intercambia email ↔ alternative_email (la dirección vieja queda guardada
    como alternativa), limpia rebote y auto-respuesta, vuelve a la cola y
    reinicia el contador: la dirección nueva nunca recibió nada.
    """
    with get_session() as session:
        row = session.execute(
            text("SELECT id, email, alternative_email FROM contacts WHERE id = :id"),
            {"id": contact_id},
        ).fetchone()
        if row is None:
            raise ServiceError("Contacto no encontrado.", HTTPStatus.NOT_FOUND)
        current = row_to_dict(row)
        new_email = normalize_email(current.get("alternative_email"))
        if not new_email or not VALID_EMAIL_RE.fullmatch(new_email):
            raise ServiceError("Este contacto no tiene un mail alternativo válido.",
                               HTTPStatus.UNPROCESSABLE_ENTITY)
        if new_email == (current.get("email") or "").lower():
            raise ServiceError("El mail alternativo es igual al actual.", HTTPStatus.UNPROCESSABLE_ENTITY)
        duplicate = session.execute(
            text("SELECT id, name, company FROM contacts WHERE lower(email) = :e AND id <> :id"),
            {"e": new_email, "id": contact_id},
        ).fetchone()
        if duplicate is not None:
            d = row_to_dict(duplicate)
            who = d.get("name") or d.get("company") or f"#{d['id']}"
            raise ServiceError(
                f"{new_email} ya está cargado en otro contacto ({who}). No se cambió nada.",
                HTTPStatus.CONFLICT,
            )

        now = now_utc()
        session.execute(text("""
            UPDATE contacts
            SET email = :new_email, alternative_email = :old_email,
                bounced_at = NULL, bounce_reason = NULL, bounce_retry_count = 0,
                last_bounce_message_id = NULL,
                autoreply_reason = NULL,
                reply_kind = CASE WHEN reply_kind = 'auto' THEN NULL ELSE reply_kind END,
                replied_at = CASE WHEN reply_kind = 'auto' THEN NULL ELSE replied_at END,
                status = 'mantener', next_action = 'enviar', discard_reason = NULL,
                send_counter_reset_at = :now, updated_at = :now
            WHERE id = :id
        """), {"new_email": new_email, "old_email": current.get("email"), "now": now, "id": contact_id})
        session.execute(text("""
            UPDATE email_jobs SET status = 'cancelled', error_message = 'Cambio a mail alternativo'
            WHERE contact_id = :id AND status = 'pending'
        """), {"id": contact_id})
        _auto_create_email_job(session, contact_id, "enviar")
        insert_history(
            session,
            event_type="contact.updated",
            entity_type="contact",
            entity_id=str(contact_id),
            message=f"Ahora se usa el mail alternativo {new_email} (antes: {current.get('email')}). "
                    "Vuelve a la cola desde cero.",
        )
        updated = session.execute(
            text(f"SELECT {_CONTACT_COLS} FROM contacts WHERE id = :id"), {"id": contact_id}
        ).fetchone()
    return row_to_dict(updated)


def mark_reply_seen(contact_id: int) -> dict:
    """Marca la respuesta del contacto como vista (sale del panel de Respuestas)."""
    with get_session() as session:
        row = session.execute(
            text("SELECT id, email, replied_at FROM contacts WHERE id = :id"),
            {"id": contact_id},
        ).fetchone()
        if row is None:
            raise ServiceError("Contacto no encontrado.", HTTPStatus.NOT_FOUND)
        if row[2] is None:
            raise ServiceError("El contacto no tiene una respuesta registrada.", HTTPStatus.UNPROCESSABLE_ENTITY)
        now = now_utc()
        session.execute(
            text("UPDATE contacts SET reply_seen_at = :now, updated_at = :now WHERE id = :id"),
            {"now": now, "id": contact_id},
        )
        insert_history(
            session,
            event_type="contact.reply_seen",
            entity_type="contact",
            entity_id=str(contact_id),
            message=f"Respuesta de {row[1]} marcada como vista",
        )
        updated = session.execute(
            text(f"SELECT {_CONTACT_COLS} FROM contacts WHERE id = :id"),
            {"id": contact_id},
        ).fetchone()
    return row_to_dict(updated)


def execute_contact_action(contact_id: int, payload: dict) -> dict:
    raw_action = clean_optional(payload.get("action"))
    requested_action = normalize_next_action(raw_action) if raw_action else None
    manual_note = clean_optional(payload.get("note"))
    manual_follow_up_date = normalize_follow_up_date(payload.get("follow_up_date"))
    portal_url = clean_optional(payload.get("portal_url"))
    portal_status = clean_optional(payload.get("portal_status"))
    discard_reason = clean_optional(payload.get("discard_reason"))
    now = now_utc()

    with get_session() as session:
        row = session.execute(
            text(f"SELECT {_CONTACT_COLS} FROM contacts WHERE id = :id"),
            {"id": contact_id},
        ).fetchone()
        if row is None:
            raise ServiceError("Contacto no encontrado.", HTTPStatus.NOT_FOUND)

        contact = row_to_dict(row)
        current_action = normalize_next_action(contact.get("next_action"))
        action = requested_action or current_action

        # Acción especial: volver a la cola circular
        if action == "volver_a_cola":
            max_row = session.execute(text("""
                SELECT ej.scheduled_at, ds.interval_minutes, c.schedule_id
                FROM contacts c
                LEFT JOIN delivery_schedules ds ON ds.id = c.schedule_id
                LEFT JOIN (
                    SELECT schedule_id, MAX(scheduled_at) AS scheduled_at
                    FROM email_jobs WHERE status = 'pending'
                    GROUP BY schedule_id
                ) ej ON ej.schedule_id = c.schedule_id
                WHERE c.id = :id
            """), {"id": contact_id}).fetchone()
            if max_row and max_row[0] and max_row[1]:
                max_sched = max_row[0]
                if hasattr(max_sched, "tzinfo") and max_sched.tzinfo is None:
                    max_sched = max_sched.replace(tzinfo=timezone.utc)
                next_scheduled = max_sched + timedelta(minutes=int(max_row[1]))
                sched_id = max_row[2]
            else:
                next_scheduled = datetime.now(timezone.utc) + timedelta(days=3)
                sched_id = None
            follow_up_art = next_scheduled.astimezone(ART_TZ).date().isoformat()
            session.execute(text("""
                UPDATE contacts
                SET next_action = 'enviar', status = 'mantener',
                    follow_up_date = :fdate, updated_at = :now
                WHERE id = :id
            """), {"fdate": follow_up_art, "now": now, "id": contact_id})
            # Cancelar jobs pending existentes antes de crear el nuevo
            session.execute(text("""
                UPDATE email_jobs SET status = 'cancelled'
                WHERE contact_id = :id AND status = 'pending'
            """), {"id": contact_id})
            _reset_send_counter(session, contact_id)
            _auto_create_email_job(session, contact_id, "enviar", schedule_id=sched_id)
            insert_history(session, event_type="contact.action_executed",
                           entity_type="contact", entity_id=str(contact_id),
                           message=f"Contacto devuelto a la cola de envío — próximo: {follow_up_art}")
            updated_row = session.execute(
                text(f"SELECT {_CONTACT_COLS} FROM contacts WHERE id = :id"), {"id": contact_id}
            ).fetchone()
            return {"contact": row_to_dict(updated_row), "executed_action": "volver_a_cola",
                    "message": f"Contacto devuelto a la cola. Próximo envío: {follow_up_art}"}

        if action == "revisar_manual" and manual_follow_up_date is None:
            raise ServiceError("Se requiere una acción.", HTTPStatus.UNPROCESSABLE_ENTITY)

        if manual_follow_up_date is not None and requested_action is None:
            next_status = normalize_status(contact.get("status"))
            next_action = current_action
            follow_up_date = manual_follow_up_date
            default_note = f"Seguimiento reprogramado para {manual_follow_up_date}."
        else:
            next_status, next_action, follow_up_date, default_note = resolve_contact_action_result(action, contact)
            if manual_follow_up_date is not None:
                follow_up_date = manual_follow_up_date

        merged_note = merge_notes(contact.get("notes"), manual_note or default_note)
        updated_message = build_executed_message(contact, action)
        next_portal_url = portal_url or clean_optional(contact.get("portal_url"))
        next_portal_status = portal_status or clean_optional(contact.get("portal_status"))
        next_discard_reason = discard_reason or clean_optional(contact.get("discard_reason"))

        if action == "portal":
            if not next_portal_status:
                next_portal_status = "pendiente"
            merged_note = merge_notes(
                merged_note,
                build_structured_action_note(action, next_portal_url, next_portal_status, next_discard_reason),
            )
        if action == "descartar":
            if not next_discard_reason:
                next_discard_reason = "sin_detalle"
            merged_note = merge_notes(
                merged_note,
                build_structured_action_note(action, next_portal_url, next_portal_status, next_discard_reason),
            )

        session.execute(
            text("""
                UPDATE contacts
                SET status = :status, next_action = :next_action, suggested_message = :suggested_message,
                    follow_up_date = :follow_up_date, portal_url = :portal_url, portal_status = :portal_status,
                    discard_reason = :discard_reason, notes = :notes, updated_at = :updated_at
                WHERE id = :id
            """),
            {
                "status": next_status,
                "next_action": next_action,
                "suggested_message": updated_message,
                "follow_up_date": follow_up_date,
                "portal_url": next_portal_url,
                "portal_status": next_portal_status,
                "discard_reason": next_discard_reason,
                "notes": merged_note,
                "updated_at": now,
                "id": contact_id,
            },
        )
        # Si la acción saca al contacto del circuito de envío (descartar,
        # portal, etc.), cancelar su job pendiente en la cola.
        if normalize_next_action(next_action) not in {"enviar", "seguir"}:
            session.execute(text("""
                UPDATE email_jobs SET status = 'cancelled', error_message = :err
                WHERE contact_id = :id AND status = 'pending'
            """), {"err": f"Contacto fuera de la cola (acción: {action})", "id": contact_id})
        insert_history(
            session,
            event_type="contact.action_executed",
            entity_type="contact",
            entity_id=str(contact_id),
            message=f"Acción '{action}' ejecutada para {contact.get('email') or contact_id}",
            metadata_json=json.dumps(
                {
                    "contact_id": contact_id,
                    "action": action,
                    "previous_status": contact.get("status"),
                    "new_status": next_status,
                    "new_next_action": next_action,
                    "follow_up_date": follow_up_date,
                    "portal_url": next_portal_url,
                    "portal_status": next_portal_status,
                    "discard_reason": next_discard_reason,
                },
                ensure_ascii=True,
                default=str,
            ),
        )
        updated_row = session.execute(
            text(f"SELECT {_CONTACT_COLS} FROM contacts WHERE id = :id"),
            {"id": contact_id},
        ).fetchone()

    result = {
        "contact": row_to_dict(updated_row),
        "executed_action": action,
        "message": default_note,
    }
    draft = build_action_draft(contact, action)
    if draft is not None:
        result["draft"] = draft
    return result


# ---------------------------------------------------------------------------
# Reporting service functions
# ---------------------------------------------------------------------------

def get_reporting_overview() -> dict:
    """Lectura pura: NO persiste snapshots (eso lo hace el scheduler)."""
    with get_session() as session:
        overview = build_reporting_overview_payload(session)
        previous_snapshot = get_previous_reporting_snapshot(session, overview["snapshot_date"])
        recent_snapshots = get_recent_reporting_snapshots(session, 30)
    overview["stock_comparison"] = build_stock_comparison(overview, previous_snapshot)
    overview["recent_snapshots"] = recent_snapshots
    return overview


def persist_daily_snapshot_job() -> dict:
    """Job del scheduler: persiste el snapshot del día (upsert idempotente)."""
    with get_session() as session:
        overview = build_reporting_overview_payload(session)
        persist_reporting_snapshot(session, overview)
    print(f"[reporting] Snapshot {overview['snapshot_date']} persistido.")
    return {"snapshot_date": str(overview["snapshot_date"])}


def export_reporting_csv(export_type: str, limit: int) -> tuple[str, str]:
    with get_session() as session:
        overview = build_reporting_overview_payload(session)
        previous_snapshot = get_previous_reporting_snapshot(session, overview["snapshot_date"])
        recent_snapshots = get_recent_reporting_snapshots(session, limit)
    overview["stock_comparison"] = build_stock_comparison(overview, previous_snapshot)
    overview["recent_snapshots"] = recent_snapshots

    if export_type == "overview":
        filename = f"reporting-overview-{overview['snapshot_date']}.csv"
        content = build_reporting_overview_csv(overview)
    else:
        filename = f"reporting-snapshots-{overview['snapshot_date']}.csv"
        content = build_reporting_snapshots_csv(recent_snapshots)
    return content, filename


# ---------------------------------------------------------------------------
# Import service functions
# ---------------------------------------------------------------------------

_IMPORT_COLS = (
    "id, filename, mime_type, source, total_contacts, total_ready, total_duplicates, "
    "total_invalid, confirmed_contacts, status, notes, created_at, confirmed_at"
)

_CANDIDATE_COLS = (
    "id, import_id, email, name, company, title, status, next_action, suggested_message, "
    "source, notes, raw_text, decision, reason, suggested_email, warnings_json, created_at"
)


def _candidate_dict(row) -> dict:
    """Fila de import_candidates → dict, con `warnings` ya decodificado."""
    d = row_to_dict(row)
    raw = d.pop("warnings_json", None)
    try:
        d["warnings"] = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        d["warnings"] = []
    return d


def get_imports(limit: int = 50, offset: int = 0) -> list[dict]:
    with get_session() as session:
        rows = session.execute(
            text(f"SELECT {_IMPORT_COLS} FROM imports ORDER BY id DESC LIMIT :limit OFFSET :offset"),
            {"limit": limit, "offset": offset},
        ).fetchall()
    return [row_to_dict(row) for row in rows]


def get_import_detail(import_id: int) -> dict:
    with get_session() as session:
        batch = session.execute(
            text(f"SELECT {_IMPORT_COLS} FROM imports WHERE id = :id"),
            {"id": import_id},
        ).fetchone()
        if batch is None:
            raise ServiceError("Importación no encontrada.", HTTPStatus.NOT_FOUND)
        candidates = session.execute(
            text(f"SELECT {_CANDIDATE_COLS} FROM import_candidates WHERE import_id = :import_id ORDER BY id ASC"),
            {"import_id": import_id},
        ).fetchall()
    payload = row_to_dict(batch)
    payload["candidates"] = [_candidate_dict(row) for row in candidates]
    return payload


def create_mock_import(payload: dict) -> dict:
    filename = str(payload.get("filename", "mock_import.csv")).strip() or "mock_import.csv"
    source = str(payload.get("source", "manual")).strip() or "manual"
    total_contacts = int(payload.get("total_contacts", 0))
    notes = clean_optional(payload.get("notes"))
    now = now_utc()

    with get_session() as session:
        result = session.execute(
            text("""
                INSERT INTO imports (
                    filename, mime_type, source, total_contacts, total_ready,
                    total_duplicates, total_invalid, confirmed_contacts, status, notes, created_at
                )
                VALUES (
                    :filename, :mime_type, :source, :total_contacts, :total_ready,
                    :total_duplicates, :total_invalid, :confirmed_contacts, :status, :notes, :created_at
                )
                RETURNING id
            """),
            {
                "filename": filename, "mime_type": "text/csv", "source": source,
                "total_contacts": total_contacts, "total_ready": total_contacts,
                "total_duplicates": 0, "total_invalid": 0, "confirmed_contacts": 0,
                "status": "mock", "notes": notes, "created_at": now,
            },
        )
        import_id = int(result.fetchone()[0])
        insert_history(
            session,
            event_type="import.mock_created",
            entity_type="import",
            entity_id=str(import_id),
            message=f"Importación de prueba registrada: {filename}",
            metadata_json=json.dumps({"filename": filename, "total_contacts": total_contacts}, ensure_ascii=True),
        )
    return {
        "id": import_id, "filename": filename, "source": source,
        "total_contacts": total_contacts, "notes": notes, "created_at": now, "status": "mock",
    }


def preview_import(filename: str, mime_type: str, raw_bytes: bytes, source: str) -> dict:
    from modules.ocr_service import classify_candidates, extract_candidates_from_file, prepare_candidates, summarize_candidates

    extraction = extract_candidates_from_file(filename, mime_type, raw_bytes)
    with get_session() as session:
        existing_emails = {
            row_to_dict(row)["email"].strip().lower()
            for row in session.execute(
                text("SELECT email FROM contacts WHERE email IS NOT NULL")
            ).fetchall()
        }
        prepared = prepare_candidates(extraction, existing_emails)
        prepared, classification_provider = classify_candidates(prepared, capabilities=extraction["capabilities"])
        # Validar dominios antes de confirmar: el OCR inventa dominios
        # (hallburton.com, gmai.com…) y esos contactos después rebotan.
        from modules.email_validation import validate_candidates
        known_domains = {
            r[0]: int(r[1]) for r in session.execute(text("""
                SELECT lower(split_part(email, '@', 2)), COUNT(*) FROM contacts
                WHERE bounced_at IS NULL AND email LIKE '%@%' GROUP BY 1
            """)).fetchall() if r[0]
        }
        from modules.send_rules import DOMAIN_BLOCKING_BOUNCES, company_key_sql
        # Rebotes por EMPRESA (un grupo de dominios cuenta como una sola) y
        # después a cada dominio de la empresa, que es lo que mira el validador.
        bounced_by_company = {
            r[0]: int(r[1]) for r in session.execute(text(f"""
                SELECT {company_key_sql('email')}, COUNT(*) FROM contacts
                WHERE bounced_at IS NOT NULL AND email LIKE '%@%'
                  AND bounce_reason = ANY(:reasons)
                GROUP BY 1
            """), {"reasons": list(DOMAIN_BLOCKING_BOUNCES)}).fetchall() if r[0]
        }
        bounced_domains = dict(bounced_by_company)
        for dom, key in session.execute(text(
            "SELECT domain, company_key FROM company_domains"
        )).fetchall():
            if key in bounced_by_company:
                bounced_domains[dom] = bounced_by_company[key]
        try:
            prepared = validate_candidates(prepared, known_domains, existing_emails,
                                           bounced_domains=bounced_domains)
        except Exception as exc:  # la validación nunca debe impedir importar
            print(f"[import] No se pudo validar dominios: {exc}")
        totals = summarize_candidates(prepared)
        now = now_utc()
        result = session.execute(
            text("""
                INSERT INTO imports (
                    filename, mime_type, source, total_contacts, total_ready,
                    total_duplicates, total_invalid, confirmed_contacts, status, notes, created_at
                )
                VALUES (
                    :filename, :mime_type, :source, :total_contacts, :total_ready,
                    :total_duplicates, :total_invalid, :confirmed_contacts, :status, :notes, :created_at
                )
                RETURNING id
            """),
            {
                "filename": filename, "mime_type": mime_type, "source": source,
                "total_contacts": totals["total_contacts"], "total_ready": totals["total_ready"],
                "total_duplicates": totals["total_duplicates"], "total_invalid": totals["total_invalid"],
                "confirmed_contacts": 0, "status": "draft", "notes": extraction["notes"], "created_at": now,
            },
        )
        import_id = int(result.fetchone()[0])

        for candidate in prepared:
            session.execute(
                text("""
                    INSERT INTO import_candidates (
                        import_id, email, name, company, title, status, next_action, suggested_message,
                        source, notes, raw_text, decision, reason, suggested_email, warnings_json, created_at
                    )
                    VALUES (
                        :import_id, :email, :name, :company, :title, :status, :next_action, :suggested_message,
                        :source, :notes, :raw_text, :decision, :reason, :suggested_email, :warnings_json, :created_at
                    )
                """),
                {
                    "import_id": import_id,
                    "email": candidate["email"],
                    "name": candidate["name"],
                    "company": candidate["company"],
                    "title": candidate["title"],
                    "status": candidate["status"],
                    "next_action": candidate["next_action"],
                    "suggested_message": candidate["suggested_message"],
                    "source": candidate["source"],
                    "notes": candidate["notes"],
                    "raw_text": candidate["raw_text"],
                    "decision": candidate["decision"],
                    "reason": candidate["reason"],
                    "suggested_email": candidate.get("suggested_email"),
                    "warnings_json": json.dumps(candidate.get("warnings") or [], ensure_ascii=False),
                    "created_at": now,
                },
            )

        insert_history(
            session,
            event_type="import.preview_created",
            entity_type="import",
            entity_id=str(import_id),
            message=f"Vista previa generada para {filename}",
            metadata_json=json.dumps(
                {
                    "filename": filename, "mime_type": mime_type,
                    "warnings": extraction["warnings"],
                    "total_contacts": totals["total_contacts"],
                    "classification_provider": classification_provider,
                },
                ensure_ascii=True,
            ),
        )

        batch = session.execute(
            text(f"SELECT {_IMPORT_COLS} FROM imports WHERE id = :id"),
            {"id": import_id},
        ).fetchone()
        candidates = session.execute(
            text(f"SELECT {_CANDIDATE_COLS} FROM import_candidates WHERE import_id = :import_id ORDER BY id ASC"),
            {"import_id": import_id},
        ).fetchall()

        # Rubro detectado por empresa — solo informativo en el preview
        # (se persiste recién al confirmar la importación)
        candidate_dicts = []
        for row in candidates:
            d = _candidate_dict(row)
            d["industry"] = industry_service.resolve_industry(session, d.get("company"), persist=False)
            candidate_dicts.append(d)

    return {
        "batch": row_to_dict(batch),
        "candidates": candidate_dicts,
        "warnings": extraction["warnings"],
        "stats": totals,
        "provider": extraction["provider"],
        "classification_provider": classification_provider,
        "capabilities": extraction["capabilities"],
    }


def confirm_import(import_id: int, payload: dict) -> dict:
    requested_candidates = payload.get("candidates") or []
    template_id: int | None = payload.get("template_id")
    cv_file_id: int | None = payload.get("cv_file_id")
    schedule_id: int | None = payload.get("schedule_id")
    now = now_utc()
    inserted_contacts = []
    # Contador de jobs por schedule para espaciar correctamente los scheduled_at
    _schedule_job_index: dict[int | None, int] = {}

    with get_session() as session:
        batch = session.execute(
            text("SELECT id FROM imports WHERE id = :id"),
            {"id": import_id},
        ).fetchone()
        if batch is None:
            raise ServiceError("Importación no encontrada.", HTTPStatus.NOT_FOUND)

        for candidate in requested_candidates:
            candidate_id = int(candidate.get("id", 0))
            email = normalize_email(candidate.get("email"))
            name = clean_name(candidate.get("name"))
            company = clean_optional(candidate.get("company"))
            title = clean_optional(candidate.get("title"))
            status = normalize_status(candidate.get("status", "revisar"))
            next_action = normalize_next_action(candidate.get("next_action"))
            suggested_message = clean_optional(candidate.get("suggested_message"))
            source = str(candidate.get("source", "importacion")).strip() or "importacion"
            notes = clean_optional(candidate.get("notes"))
            decision = normalize_decision(candidate.get("decision", "pending"))
            reason = clean_optional(candidate.get("reason"))

            session.execute(
                text("""
                    UPDATE import_candidates
                    SET email = :email, name = :name, company = :company, title = :title,
                        status = :status, next_action = :next_action, suggested_message = :suggested_message,
                        source = :source, notes = :notes, decision = :decision, reason = :reason
                    WHERE id = :id AND import_id = :import_id
                """),
                {
                    "email": email, "name": name, "company": company, "title": title,
                    "status": status, "next_action": next_action, "suggested_message": suggested_message,
                    "source": source, "notes": notes, "decision": decision, "reason": reason,
                    "id": candidate_id, "import_id": import_id,
                },
            )

            if decision != "approve" or not email or not VALID_EMAIL_RE.fullmatch(email):
                continue

            exists = session.execute(
                text("SELECT id FROM contacts WHERE email = :email"),
                {"email": email},
            ).fetchone()
            if exists is not None:
                session.execute(
                    text("""
                        UPDATE import_candidates
                        SET decision = 'duplicate',
                            reason = COALESCE(reason, 'Ya existia en contactos.')
                        WHERE id = :id AND import_id = :import_id
                    """),
                    {"id": candidate_id, "import_id": import_id},
                )
                continue

            # Rubro: usar el elegido en la pantalla si es válido; si no, clasificar
            candidate_industry = candidate.get("industry")
            if candidate_industry not in industry_service.VALID_SECTORS:
                candidate_industry = industry_service.resolve_industry(session, company)
            elif company:
                industry_service.save_company_sector(session, company, candidate_industry)

            result = session.execute(
                text("""
                    INSERT INTO contacts (
                        email, name, company, title, status, next_action, suggested_message,
                        follow_up_date, source, notes, industry, created_at, updated_at
                    )
                    VALUES (
                        :email, :name, :company, :title, :status, :next_action, :suggested_message,
                        :follow_up_date, :source, :notes, :industry, :created_at, :updated_at
                    )
                    RETURNING id
                """),
                {
                    "email": email, "name": name, "company": company, "title": title,
                    "status": status, "next_action": next_action, "suggested_message": suggested_message,
                    "follow_up_date": infer_follow_up_date_for_action(next_action),
                    "source": source, "notes": notes, "industry": candidate_industry,
                    "created_at": now, "updated_at": now,
                },
            )
            contact_id = int(result.fetchone()[0])
            inserted_contacts.append({"id": contact_id, "email": email})
            insert_history(
                session,
                event_type="contact.imported",
                entity_type="contact",
                entity_id=str(contact_id),
                message=f"Contacto {email} importado desde lote {import_id}",
                metadata_json=json.dumps({"import_id": import_id, "email": email}, ensure_ascii=True),
            )
            job_idx = _schedule_job_index.get(schedule_id, 0)
            _schedule_job_index[schedule_id] = job_idx + 1
            _auto_create_email_job(
                session, contact_id, next_action, template_id, cv_file_id,
                schedule_id=schedule_id, job_index=job_idx,
            )

        session.execute(
            text("""
                UPDATE imports
                SET status = 'confirmed', confirmed_contacts = :confirmed_contacts, confirmed_at = :confirmed_at
                WHERE id = :id
            """),
            {"confirmed_contacts": len(inserted_contacts), "confirmed_at": now, "id": import_id},
        )
        insert_history(
            session,
            event_type="import.confirmed",
            entity_type="import",
            entity_id=str(import_id),
            message=f"Importación lote {import_id} confirmada",
            metadata_json=json.dumps({"confirmed_contacts": len(inserted_contacts)}, ensure_ascii=True),
        )
        updated_batch = session.execute(
            text(f"SELECT {_IMPORT_COLS} FROM imports WHERE id = :id"),
            {"id": import_id},
        ).fetchone()

    return {
        "batch": row_to_dict(updated_batch),
        "confirmed_contacts": len(inserted_contacts),
        "inserted_contacts": inserted_contacts,
    }


# ---------------------------------------------------------------------------
# Message templates
# ---------------------------------------------------------------------------

_DEFAULT_TEMPLATE_NAME = "Presentación Oil & Gas"
_DEFAULT_TEMPLATE_SUBJECT = "Postulacion y CV - {company}"
_DEFAULT_TEMPLATE_BODY = (
    "{name},\n\n"
    "Te comparto mi CV para ser considerado en futuras oportunidades dentro de {company}. "
    "Cuento con experiencia en entornos operativos y administrativos, "
    "y quedo disponible para ampliar informacion.\n\n"
    "Muchas gracias por tu tiempo.\n"
    "Gabriel"
)


def _ensure_default_template(session) -> None:
    count = session.execute(text("SELECT COUNT(*) FROM message_templates")).scalar()
    if count == 0:
        now = now_utc()
        session.execute(
            text("""
                INSERT INTO message_templates (name, subject, body, is_default, created_at, updated_at)
                VALUES (:name, :subject, :body, 1, :now, :now)
            """),
            {"name": _DEFAULT_TEMPLATE_NAME, "subject": _DEFAULT_TEMPLATE_SUBJECT,
             "body": _DEFAULT_TEMPLATE_BODY, "now": now},
        )


def get_templates() -> list[dict]:
    with get_session() as session:
        _ensure_default_template(session)
        rows = session.execute(
            text("SELECT * FROM message_templates ORDER BY is_default DESC, id ASC")
        ).fetchall()
        return [row_to_dict(r) for r in rows]


def create_template(payload: dict) -> dict:
    name = (payload.get("name") or "").strip()
    subject = (payload.get("subject") or "").strip()
    body = (payload.get("body") or "").strip()
    if not name or not subject or not body:
        raise ServiceError("Nombre, asunto y cuerpo son obligatorios.")
    now = now_utc()
    with get_session() as session:
        result = session.execute(
            text("""
                INSERT INTO message_templates (name, subject, body, is_default, created_at, updated_at)
                VALUES (:name, :subject, :body, 0, :now, :now)
                RETURNING id
            """),
            {"name": name, "subject": subject, "body": body, "now": now},
        )
        new_id = result.fetchone()[0]
        row = session.execute(
            text("SELECT * FROM message_templates WHERE id = :id"), {"id": new_id}
        ).fetchone()
        return row_to_dict(row)


def update_template(template_id: int, payload: dict) -> dict:
    with get_session() as session:
        existing = session.execute(
            text("SELECT id FROM message_templates WHERE id = :id"), {"id": template_id}
        ).fetchone()
        if not existing:
            raise ServiceError("Plantilla no encontrada.", HTTPStatus.NOT_FOUND)
        fields = {}
        if "name" in payload and payload["name"]:
            fields["name"] = payload["name"].strip()
        if "subject" in payload and payload["subject"]:
            fields["subject"] = payload["subject"].strip()
        if "body" in payload and payload["body"]:
            fields["body"] = payload["body"].strip()
        if not fields:
            raise ServiceError("No hay campos para actualizar.")
        fields["updated_at"] = now_utc()
        _TEMPLATE_UPDATE_ALLOWED = frozenset({"name", "subject", "body", "updated_at"})
        set_clause, safe_fields = _build_set_clause(fields, _TEMPLATE_UPDATE_ALLOWED)
        session.execute(
            text(f"UPDATE message_templates SET {set_clause} WHERE id = :id"),
            {**safe_fields, "id": template_id},
        )
        row = session.execute(
            text("SELECT * FROM message_templates WHERE id = :id"), {"id": template_id}
        ).fetchone()
        return row_to_dict(row)


def delete_template(template_id: int) -> dict:
    with get_session() as session:
        row = session.execute(
            text("SELECT * FROM message_templates WHERE id = :id"), {"id": template_id}
        ).fetchone()
        if not row:
            raise ServiceError("Plantilla no encontrada.", HTTPStatus.NOT_FOUND)
        t = row_to_dict(row)
        if t["is_default"]:
            raise ServiceError("No podés eliminar la plantilla por defecto.")
        session.execute(text("DELETE FROM message_templates WHERE id = :id"), {"id": template_id})
        return {"deleted": template_id}


def set_default_template(template_id: int) -> dict:
    with get_session() as session:
        existing = session.execute(
            text("SELECT id FROM message_templates WHERE id = :id"), {"id": template_id}
        ).fetchone()
        if not existing:
            raise ServiceError("Plantilla no encontrada.", HTTPStatus.NOT_FOUND)
        session.execute(text("UPDATE message_templates SET is_default = 0"))
        session.execute(
            text("UPDATE message_templates SET is_default = 1 WHERE id = :id"), {"id": template_id}
        )
        rows = session.execute(
            text("SELECT * FROM message_templates ORDER BY is_default DESC, id ASC")
        ).fetchall()
        return [row_to_dict(r) for r in rows]


def get_reminder_template_id(session) -> int | None:
    """Plantilla elegida para el recordatorio (2.º mail). None = la misma del rubro."""
    row = session.execute(
        text("SELECT value FROM app_settings WHERE key = 'reminder_template_id'")
    ).fetchone()
    try:
        return int(row[0]) if row and row[0] else None
    except (TypeError, ValueError):
        return None


def get_reminder_template_setting() -> dict:
    with get_session() as session:
        return {"template_id": get_reminder_template_id(session)}


def set_reminder_template(template_id: int | None) -> dict:
    """Elige (o quita, con None) la plantilla de recordatorio."""
    with get_session() as session:
        if template_id is not None:
            exists = session.execute(
                text("SELECT id FROM message_templates WHERE id = :id"), {"id": template_id}
            ).fetchone()
            if exists is None:
                raise ServiceError("Plantilla no encontrada.", HTTPStatus.NOT_FOUND)
        now = now_utc()
        session.execute(text("""
            INSERT INTO app_settings (key, value, updated_at)
            VALUES ('reminder_template_id', :val, :now)
            ON CONFLICT (key) DO UPDATE SET value = :val, updated_at = :now
        """), {"val": str(template_id) if template_id is not None else "", "now": now})
    return {"template_id": template_id}


def resolve_job_template_cv(
    session,
    industry: str | None,
    template_id: int | None = None,
    cv_file_id: int | None = None,
    is_reminder: bool = False,
) -> tuple[dict | None, dict | None]:
    """Resuelve la plantilla y el CV efectivos para un envío o preview.

    Prioridad: plantilla de recordatorio (si es el 2.º mail y está configurada
    en app_settings.reminder_template_id) → valor explícito del job → default
    del rubro (sector_defaults) → default global (is_default = 1). Única fuente
    de verdad compartida por el preview y el envío real: lo que se muestra es
    lo que sale. El CV siempre sale por rubro.

    Devuelve (template_dict | None, cv_dict | None); cv_dict tiene
    id, original_name y file_path.
    """
    tmpl_row = None
    if is_reminder:
        reminder_id = get_reminder_template_id(session)
        if reminder_id:
            tmpl_row = session.execute(
                text("SELECT * FROM message_templates WHERE id = :id"),
                {"id": reminder_id},
            ).fetchone()
    if tmpl_row is None and template_id:
        tmpl_row = session.execute(
            text("SELECT * FROM message_templates WHERE id = :id"),
            {"id": template_id},
        ).fetchone()
    if tmpl_row is None and industry:
        tmpl_row = session.execute(text("""
            SELECT mt.* FROM sector_defaults sd
            JOIN message_templates mt ON mt.id = sd.template_id
            WHERE sd.sector = :sector LIMIT 1
        """), {"sector": industry}).fetchone()
    if tmpl_row is None:
        tmpl_row = session.execute(
            text("SELECT * FROM message_templates WHERE is_default = 1 LIMIT 1")
        ).fetchone()

    cv_row = None
    if cv_file_id:
        cv_row = session.execute(
            text("SELECT id, original_name, file_path FROM cv_files WHERE id = :id"),
            {"id": cv_file_id},
        ).fetchone()
    if cv_row is None and industry:
        cv_row = session.execute(text("""
            SELECT cv.id, cv.original_name, cv.file_path FROM sector_defaults sd
            JOIN cv_files cv ON cv.id = sd.cv_file_id
            WHERE sd.sector = :sector LIMIT 1
        """), {"sector": industry}).fetchone()
    if cv_row is None:
        cv_row = session.execute(
            text("SELECT id, original_name, file_path FROM cv_files WHERE is_default = 1 LIMIT 1")
        ).fetchone()

    return (
        row_to_dict(tmpl_row) if tmpl_row else None,
        row_to_dict(cv_row) if cv_row else None,
    )


def _reset_send_counter(session, contact_id: int) -> None:
    """Reinicia el contador de envíos del contacto (los mails anteriores dejan
    de contar para el límite) y limpia el reintento por rebote temporal."""
    session.execute(text("""
        UPDATE contacts SET send_counter_reset_at = :now, bounce_retry_count = 0
        WHERE id = :id
    """), {"now": now_utc(), "id": contact_id})


def _auto_create_email_job(
    session,
    contact_id: int,
    next_action: str,
    template_id: int | None = None,
    cv_file_id: int | None = None,
    schedule_id: int | None = None,
    job_index: int = 0,
) -> None:
    """Crea un email_job para un contacto. Solo actúa para acciones enviar/seguir.

    template_id/cv_file_id en NULL significan "automático": se resuelven por
    rubro recién al momento del envío (resolve_job_template_cv), de modo que
    los cambios de rubro o de configuración se aplican a toda la cola.
    Si se provee schedule_id, calcula scheduled_at respetando la ventana horaria ART."""
    if normalize_next_action(next_action) not in {"enviar", "seguir"}:
        return

    # Calcular scheduled_at según el cronograma asignado
    if schedule_id is not None:
        sched_row = session.execute(
            text("SELECT * FROM delivery_schedules WHERE id = :id"), {"id": schedule_id}
        ).fetchone()
        scheduled_at = calc_job_scheduled_at(row_to_dict(sched_row), job_index) if sched_row else now_utc()
    else:
        scheduled_at = now_utc()

    session.execute(text("""
        INSERT INTO email_jobs (contact_id, template_id, cv_file_id, frequency_days,
            schedule_id, scheduled_at, status, created_at)
        VALUES (:contact_id, :template_id, :cv_file_id, 0,
            :schedule_id, :scheduled_at, 'pending', :now)
    """), {
        "contact_id": contact_id, "template_id": template_id, "cv_file_id": cv_file_id,
        "schedule_id": schedule_id, "scheduled_at": scheduled_at, "now": now_utc(),
    })


# Tratamientos que no son nombres: "Ing. Juan Pérez" → "Juan".
_NAME_TITLES = frozenset({
    "ing", "lic", "sr", "sra", "srta", "dr", "dra", "arq", "cr", "cdor", "cra", "tec", "prof",
})
# Palabras de saludo que, sin el nombre, dejan la línea vacía de sentido
# ("Estimado/a ," → se borra la línea).
_GREETING_WORDS = frozenset({
    "estimado", "estimada", "estimado/a", "estimados", "estimadas", "hola",
    "sr", "sra", "señor", "señora", "querido", "querida", "buenos", "buenas", "días", "dias", "tardes",
})


def first_name(full_name: str | None) -> str:
    """Primer nombre para el saludo: "MARÍA FLORENCIA DURRUTY" → "María".

    Devuelve "" si el nombre no sirve (vacío, armado desde un email, con números
    o una sola letra) — así el saludo sale sin nombre en vez de "Buenos días, rrhh2,".
    """
    parts = [p.strip(",.;:()") for p in str(full_name or "").split()]
    parts = [p for p in parts if p]
    while len(parts) > 1 and parts[0].lower().rstrip(".") in _NAME_TITLES:
        parts = parts[1:]
    if not parts:
        return ""
    first = parts[0]
    if "@" in first or "_" in first or any(ch.isdigit() for ch in first) or len(first) < 2:
        return ""
    if first.lower().rstrip(".") in _NAME_TITLES:
        return ""
    if first.isupper() or first.islower():
        first = first[:1].upper() + first[1:].lower()
    return first


def greeting(first: str, when_art: datetime | None = None) -> str:
    """"Buenos días, Juan," antes de las 13 h (ART), "Buenas tardes, Juan," después."""
    hour = (when_art or now_art()).hour
    base = "Buenos días" if hour < 13 else "Buenas tardes"
    return f"{base}, {first}," if first else f"{base},"


def render_template(template: dict, contact: dict, when_art: datetime | None = None) -> dict:
    """Reemplaza las variables de la plantilla:

    {saludo}               → "Buenos días, Juan," / "Buenos días," (sin nombre)
    {nombre}               → primer nombre (o nada)
    {empresa_o_su_empresa} → la empresa, o "su empresa" si no se conoce
    {company}              → igual que la anterior (compatibilidad)
    {name}                 → nombre completo; si falta, la línea que queda vacía se borra
    """
    import re as _re
    name = (contact.get("name") or "").strip()
    first = first_name(name)
    company = (contact.get("company") or "").strip() or "su empresa"
    variables = {
        "{saludo}": greeting(first, when_art),
        "{nombre}": first,
        "{empresa_o_su_empresa}": company,
        "{company}": company,
    }
    subject = template.get("subject", "")
    body = template.get("body", "")
    for key, value in variables.items():
        subject = subject.replace(key, value)
        body = body.replace(key, value)

    usable_name = name if first else ""
    if usable_name:
        subject = subject.replace("{name}", usable_name)
        body = body.replace("{name}", usable_name)
    else:
        subject = subject.replace("{name}", "").strip(" ,")
        # Sin nombre: si la línea queda solo con puntuación o con palabras de
        # saludo ("Estimado/a ,"), se elimina la línea entera.
        cleaned = []
        for line in body.split("\n"):
            if "{name}" in line:
                rest = line.replace("{name}", "")
                words = [w for w in _re.split(r"[\s,.;:!¡]+", rest.lower()) if w]
                if all(w in _GREETING_WORDS for w in words):
                    continue
                line = _re.sub(r"\s+([,.;:])", r"\1", rest)
            cleaned.append(line)
        body = _re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned)).lstrip("\n")

    return {"subject": subject, "body": body}


# ---------------------------------------------------------------------------
# CV files
# ---------------------------------------------------------------------------

def get_cv_files() -> list[dict]:
    with get_session() as session:
        rows = session.execute(
            text("SELECT * FROM cv_files ORDER BY is_default DESC, id ASC")
        ).fetchall()
        return [row_to_dict(r) for r in rows]


def save_cv_file(original_name: str, file_path: str, comment: str = "") -> dict:
    now = now_utc()
    with get_session() as session:
        result = session.execute(
            text("""
                INSERT INTO cv_files (original_name, file_path, is_default, comment, created_at)
                VALUES (:original_name, :file_path, 0, :comment, :now)
                RETURNING id
            """),
            {"original_name": original_name, "file_path": file_path,
             "comment": comment, "now": now},
        )
        new_id = result.fetchone()[0]
        row = session.execute(
            text("SELECT * FROM cv_files WHERE id = :id"), {"id": new_id}
        ).fetchone()
        return row_to_dict(row)


def update_cv_comment(cv_id: int, comment: str) -> dict:
    with get_session() as session:
        existing = session.execute(
            text("SELECT id FROM cv_files WHERE id = :id"), {"id": cv_id}
        ).fetchone()
        if not existing:
            raise ServiceError("CV no encontrado.", HTTPStatus.NOT_FOUND)
        session.execute(
            text("UPDATE cv_files SET comment = :comment WHERE id = :id"),
            {"comment": comment.strip(), "id": cv_id},
        )
        row = session.execute(
            text("SELECT * FROM cv_files WHERE id = :id"), {"id": cv_id}
        ).fetchone()
        return row_to_dict(row)



def delete_cv_file(cv_id: int) -> dict:
    with get_session() as session:
        row = session.execute(
            text("SELECT * FROM cv_files WHERE id = :id"), {"id": cv_id}
        ).fetchone()
        if not row:
            raise ServiceError("CV no encontrado.", HTTPStatus.NOT_FOUND)
        cv = row_to_dict(row)
        try:
            from modules import supabase_storage
            supabase_storage.delete(cv["file_path"])
        except Exception:
            pass
        session.execute(text("DELETE FROM cv_files WHERE id = :id"), {"id": cv_id})
        return {"deleted": cv_id}


# ---------------------------------------------------------------------------
# Delivery schedules
# ---------------------------------------------------------------------------

def get_schedules() -> list[dict]:
    with get_session() as session:
        rows = session.execute(
            text("SELECT * FROM delivery_schedules ORDER BY id ASC")
        ).fetchall()
        return [row_to_dict(r) for r in rows]


def create_schedule(payload: dict) -> dict:
    name = (payload.get("name") or "").strip()
    if not name:
        raise ServiceError("El nombre del cronograma es obligatorio.")
    interval_minutes = max(1, int(payload.get("interval_minutes") or 30))
    start_hour_art = int(payload.get("start_hour_art") or 8)
    end_hour_art = int(payload.get("end_hour_art") or 18)
    if not (0 <= start_hour_art < end_hour_art <= 23):
        raise ServiceError(
            "Horas inválidas: start_hour_art debe ser menor a end_hour_art y ambas entre 0 y 23."
        )
    now = now_utc()
    with get_session() as session:
        # Si es el primero, queda como default automáticamente
        count = session.execute(text("SELECT COUNT(*) FROM delivery_schedules")).scalar()
        is_default = 1 if count == 0 else 0
        result = session.execute(text("""
            INSERT INTO delivery_schedules (name, interval_minutes, start_hour_art, end_hour_art, is_default, created_at)
            VALUES (:name, :interval_minutes, :start_hour_art, :end_hour_art, :is_default, :now)
            RETURNING id
        """), {
            "name": name, "interval_minutes": interval_minutes,
            "start_hour_art": start_hour_art, "end_hour_art": end_hour_art,
            "is_default": is_default, "now": now,
        })
        new_id = result.fetchone()[0]
        rule_fields = _normalize_send_rule_fields(payload)
        if rule_fields:
            set_clause = ", ".join(f"{k} = :{k}" for k in rule_fields)
            session.execute(
                text(f"UPDATE delivery_schedules SET {set_clause} WHERE id = :id"),
                {**rule_fields, "id": new_id},
            )
        row = session.execute(
            text("SELECT * FROM delivery_schedules WHERE id = :id"), {"id": new_id}
        ).fetchone()
        return row_to_dict(row)


def _normalize_send_rule_fields(payload: dict) -> dict:
    """Valida los campos de reglas de envío de un cronograma.
    send_weekdays usa la convención Python: 0 = lunes … 6 = domingo."""
    out: dict = {}
    if payload.get("max_sends_per_contact") is not None:
        v = int(payload["max_sends_per_contact"])
        if not 1 <= v <= 10:
            raise ServiceError("El máximo de mails por contacto debe estar entre 1 y 10.")
        out["max_sends_per_contact"] = v
    if payload.get("min_days_between_sends") is not None:
        v = int(payload["min_days_between_sends"])
        if not 1 <= v <= 365:
            raise ServiceError("Los días entre mails deben estar entre 1 y 365.")
        out["min_days_between_sends"] = v
    if "daily_limit" in payload:
        v = payload["daily_limit"]
        if v in (None, "", 0, "0"):
            out["daily_limit"] = None  # automático
        else:
            v = int(v)
            if not 1 <= v <= 200:
                raise ServiceError("El límite diario debe estar entre 1 y 200 (o vacío = automático).")
            out["daily_limit"] = v
    if payload.get("send_weekdays") is not None:
        raw = str(payload["send_weekdays"]).strip()
        if not re.fullmatch(r"[0-6](,[0-6])*", raw):
            raise ServiceError("Días de envío inválidos.")
        days = sorted({int(x) for x in raw.split(",")})
        out["send_weekdays"] = ",".join(str(d) for d in days)
    return out


def update_schedule(schedule_id: int, payload: dict) -> dict:
    with get_session() as session:
        existing = session.execute(
            text("SELECT id FROM delivery_schedules WHERE id = :id"), {"id": schedule_id}
        ).fetchone()
        if not existing:
            raise ServiceError("Cronograma no encontrado.", HTTPStatus.NOT_FOUND)
        updates: dict = {}
        if payload.get("name"):
            updates["name"] = str(payload["name"]).strip()
        if "interval_minutes" in payload:
            updates["interval_minutes"] = max(1, int(payload["interval_minutes"] or 1))
        if "start_hour_art" in payload:
            updates["start_hour_art"] = int(payload["start_hour_art"])
        if "end_hour_art" in payload:
            updates["end_hour_art"] = int(payload["end_hour_art"])
        updates.update(_normalize_send_rule_fields(payload))
        if not updates:
            raise ServiceError("No hay campos para actualizar.")
        # Validar ventana si se modifican las horas
        s_h = updates.get("start_hour_art")
        e_h = updates.get("end_hour_art")
        if s_h is not None or e_h is not None:
            current = row_to_dict(existing) if existing else {}
            final_start = s_h if s_h is not None else int(current.get("start_hour_art", 8))
            final_end = e_h if e_h is not None else int(current.get("end_hour_art", 18))
            if not (0 <= final_start < final_end <= 23):
                raise ServiceError("Horas inválidas: start_hour_art debe ser menor a end_hour_art.")
        _SCHEDULE_UPDATE_ALLOWED = frozenset({
            "name", "interval_minutes", "start_hour_art", "end_hour_art",
            "max_sends_per_contact", "min_days_between_sends", "daily_limit", "send_weekdays",
        })
        set_clause, safe_updates = _build_set_clause(updates, _SCHEDULE_UPDATE_ALLOWED)
        session.execute(
            text(f"UPDATE delivery_schedules SET {set_clause} WHERE id = :id"),
            {**safe_updates, "id": schedule_id},
        )
        session.flush()  # garantiza que el SELECT siguiente vea los valores recién escritos

        # Construir new_schedule directamente desde los valores que acabamos de aplicar
        # (no depender de SELECT porque session cache puede devolver datos stale)
        full_row = session.execute(
            text("SELECT * FROM delivery_schedules WHERE id = :id"), {"id": schedule_id}
        ).fetchone()
        new_schedule = row_to_dict(full_row)
        # Sobrepisar con los valores del payload para asegurarnos de usar los correctos
        for key, val in updates.items():
            if key != "id":
                new_schedule[key] = val

        # Redistribuir los jobs pendientes usando un timestamp base fijo para todo el lote
        base_now = now_art()
        pending_jobs = session.execute(text("""
            SELECT id FROM email_jobs
            WHERE schedule_id = :sid AND status = 'pending' AND NOT is_reminder
            ORDER BY scheduled_at ASC, id ASC
        """), {"sid": schedule_id}).fetchall()
        for idx, job_row in enumerate(pending_jobs):
            new_scheduled_at = calc_job_scheduled_at(new_schedule, job_index=idx, now=base_now)
            session.execute(text("""
                UPDATE email_jobs SET scheduled_at = :sat WHERE id = :jid
            """), {"sat": new_scheduled_at, "jid": job_row[0]})

    from modules import send_rules
    send_rules.set_cached_rules(None)  # que la próxima lectura tome los valores nuevos
    return new_schedule


def set_default_schedule(schedule_id: int) -> list[dict]:
    with get_session() as session:
        existing = session.execute(
            text("SELECT id FROM delivery_schedules WHERE id = :id"), {"id": schedule_id}
        ).fetchone()
        if not existing:
            raise ServiceError("Cronograma no encontrado.", HTTPStatus.NOT_FOUND)
        session.execute(text("UPDATE delivery_schedules SET is_default = 0"))
        session.execute(
            text("UPDATE delivery_schedules SET is_default = 1 WHERE id = :id"), {"id": schedule_id}
        )
        rows = session.execute(
            text("SELECT * FROM delivery_schedules ORDER BY id ASC")
        ).fetchall()
        result = [row_to_dict(r) for r in rows]
    from modules import send_rules
    send_rules.set_cached_rules(None)  # las reglas salen del cronograma por defecto
    return result


def delete_schedule(schedule_id: int) -> dict:
    with get_session() as session:
        existing = session.execute(
            text("SELECT * FROM delivery_schedules WHERE id = :id"), {"id": schedule_id}
        ).fetchone()
        if not existing:
            raise ServiceError("Cronograma no encontrado.", HTTPStatus.NOT_FOUND)
        s = row_to_dict(existing)
        if s.get("is_default"):
            others = session.execute(text(
                "SELECT COUNT(*) FROM delivery_schedules WHERE id != :id"
            ), {"id": schedule_id}).scalar()
            if others > 0:
                raise ServiceError(
                    "No podés eliminar el cronograma por defecto. "
                    "Primero establecé otro como por defecto."
                )
        pending_count = session.execute(text("""
            SELECT COUNT(*) FROM email_jobs
            WHERE schedule_id = :id AND status = 'pending'
        """), {"id": schedule_id}).scalar()
        if pending_count > 0:
            raise ServiceError(
                f"No se puede eliminar: hay {pending_count} job(s) pendiente(s) usando este cronograma."
            )
        session.execute(
            text("DELETE FROM delivery_schedules WHERE id = :id"), {"id": schedule_id}
        )
        return {"deleted": schedule_id}


# ---------------------------------------------------------------------------
# Email jobs
# ---------------------------------------------------------------------------

def estimate_send_times(pending: list[dict], rules, sent_today: int,
                        last_sent: datetime | None, now: datetime) -> dict[int, datetime]:
    """Simula el envío automático para estimar cuándo sale cada job pendiente.

    Mismo ritmo que process_pending_email_jobs: 1 mail cada interval_minutes,
    solo en la ventana horaria y los días de envío, y como mucho daily_limit
    por día. `pending` debe venir en el orden de la cola (scheduled_at, id).
    Es una estimación: si un job se saltea por las reglas (p. ej. otro mail a
    la misma empresa ese día), los siguientes salen antes.
    """
    out: dict[int, datetime] = {}
    if last_sent is not None and last_sent.tzinfo is None:
        last_sent = last_sent.replace(tzinfo=timezone.utc)
    cursor = now if last_sent is None else max(now, last_sent + timedelta(minutes=rules.interval_minutes))
    used_by_day: dict = {now.astimezone(ART_TZ).date(): sent_today}
    interval = timedelta(minutes=rules.interval_minutes)

    for job in pending:
        sched = job.get("scheduled_at")
        if isinstance(sched, str):
            sched = parse_iso_datetime(sched)
        if sched is not None:
            if sched.tzinfo is None:
                sched = sched.replace(tzinfo=timezone.utc)
            cursor = max(cursor, sched)
        for _ in range(400):  # tope de seguridad: nunca más de ~400 días adelante
            cursor = _first_slot_at_or_after(cursor, rules)
            day = cursor.astimezone(ART_TZ).date()
            if used_by_day.get(day, 0) < rules.daily_limit:
                break
            next_day = cursor.astimezone(ART_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
            cursor = (next_day + timedelta(days=1)).astimezone(timezone.utc)
        out[job["id"]] = cursor
        used_by_day[day] = used_by_day.get(day, 0) + 1
        cursor = cursor + interval
    return out


def get_email_jobs() -> list[dict]:
    """Todos los jobs, con `estimated_at` (hora estimada real de envío) en los
    pendientes. scheduled_at solo marca el orden y el "no antes de"."""
    from modules import send_rules

    # template/cv NULL = automático por rubro: para el listado se muestra el
    # nombre efectivo resuelto vía sector_defaults del rubro del contacto.
    with get_session() as session:
        rows = session.execute(text("""
            SELECT ej.*, c.name as contact_name, c.email as contact_email,
                   c.company as contact_company,
                   COALESCE(mt.name, mt_sd.name) as template_name,
                   COALESCE(cv.original_name, cv_sd.original_name) as cv_name,
                   ds.name as schedule_name, ds.start_hour_art, ds.end_hour_art,
                   ds.interval_minutes
            FROM email_jobs ej
            LEFT JOIN contacts c ON ej.contact_id = c.id
            LEFT JOIN message_templates mt ON ej.template_id = mt.id
            LEFT JOIN cv_files cv ON ej.cv_file_id = cv.id
            LEFT JOIN sector_defaults sd ON sd.sector = c.industry
            LEFT JOIN message_templates mt_sd ON ej.template_id IS NULL AND mt_sd.id = sd.template_id
            LEFT JOIN cv_files cv_sd ON ej.cv_file_id IS NULL AND cv_sd.id = sd.cv_file_id
            LEFT JOIN delivery_schedules ds ON ej.schedule_id = ds.id
            ORDER BY ej.scheduled_at ASC, ej.id ASC
        """)).fetchall()
        jobs = [row_to_dict(r) for r in rows]
        rules = send_rules.load_rules(session)
        sent_today, last_sent = session.execute(text(
            "SELECT COUNT(*), MAX(sent_at) FROM email_jobs WHERE sent_at >= :t0"
        ), {"t0": _today_start_utc()}).fetchone()

    pending = [j for j in jobs if j.get("status") in ("pending", "processing")]
    try:
        estimates = estimate_send_times(pending, rules, int(sent_today or 0), last_sent, now_utc())
    except Exception as exc:  # una estimación nunca debe romper el listado
        print(f"[email_jobs] No se pudo estimar horarios: {exc}")
        estimates = {}
    for j in jobs:
        est = estimates.get(j["id"])
        j["estimated_at"] = est.isoformat() if est else None
    return jobs


def create_email_job(payload: dict) -> dict:
    contact_id = payload.get("contact_id")
    template_id = payload.get("template_id")
    cv_file_id = payload.get("cv_file_id")
    frequency_days = int(payload.get("frequency_days") or 0)
    scheduled_at = parse_iso_datetime(payload.get("scheduled_at")) or now_utc()

    if not contact_id:
        raise ServiceError("contact_id es obligatorio.")

    with get_session() as session:
        contact = session.execute(
            text("SELECT id FROM contacts WHERE id = :id"), {"id": contact_id}
        ).fetchone()
        if not contact:
            raise ServiceError("Contacto no encontrado.", HTTPStatus.NOT_FOUND)

        if not template_id:
            tmpl = session.execute(
                text("SELECT id FROM message_templates WHERE is_default = 1 LIMIT 1")
            ).fetchone()
            template_id = tmpl[0] if tmpl else None

        result = session.execute(
            text("""
                INSERT INTO email_jobs (contact_id, template_id, cv_file_id, frequency_days,
                    scheduled_at, status, created_at)
                VALUES (:contact_id, :template_id, :cv_file_id, :frequency_days,
                    :scheduled_at, 'pending', :now)
                RETURNING id
            """),
            {"contact_id": contact_id, "template_id": template_id, "cv_file_id": cv_file_id,
             "frequency_days": frequency_days, "scheduled_at": scheduled_at, "now": now_utc()},
        )
        new_id = result.fetchone()[0]
        row = session.execute(text("""
            SELECT ej.*, c.name as contact_name, c.email as contact_email,
                   c.company as contact_company, mt.name as template_name,
                   cv.original_name as cv_name
            FROM email_jobs ej
            LEFT JOIN contacts c ON ej.contact_id = c.id
            LEFT JOIN message_templates mt ON ej.template_id = mt.id
            LEFT JOIN cv_files cv ON ej.cv_file_id = cv.id
            WHERE ej.id = :id
        """), {"id": new_id}).fetchone()
        return row_to_dict(row)


def delete_email_job(job_id: int) -> dict:
    """«Cancelar» un envío desde la web.

    Antes BORRABA el job y el contacto seguía en 'enviar': a la hora,
    backfill_missing_email_jobs le creaba otro (26/12: recepcioncvnqn@clear.com.ar
    cancelado a las 10:51 y reprogramado a las 10:54). Ahora el job queda
    'cancelled' (con registro) y, si era el próximo envío del contacto, el
    contacto pasa a 'revisar_manual': no se vuelve a programar solo. Se
    reactiva con «Volver a cola». Un job ya enviado no se toca (es historia y
    cuenta en las métricas)."""
    with get_session() as session:
        existing = session.execute(
            text("SELECT id, status, contact_id FROM email_jobs WHERE id = :id"), {"id": job_id}
        ).fetchone()
        if not existing:
            raise ServiceError("Job no encontrado.", HTTPStatus.NOT_FOUND)
        status, contact_id = existing[1], existing[2]
        if status == "processing":
            raise ServiceError("Ese mail se está enviando en este momento: no se puede cancelar.",
                               HTTPStatus.CONFLICT)
        if status in ("sent", "bounced"):
            raise ServiceError("Ese mail ya salió: no se puede cancelar.", HTTPStatus.CONFLICT)
        session.execute(text("""
            UPDATE email_jobs SET status = 'cancelled', claimed_at = NULL,
                   error_message = 'Cancelado a mano desde la web'
            WHERE id = :id
        """), {"id": job_id})
        still_pending = session.execute(text("""
            SELECT 1 FROM email_jobs WHERE contact_id = :cid AND status IN ('pending', 'processing') LIMIT 1
        """), {"cid": contact_id}).fetchone()
        if status == "pending" and not still_pending:
            session.execute(text("""
                UPDATE contacts SET next_action = 'revisar_manual', updated_at = :now
                WHERE id = :cid AND next_action IN ('enviar', 'seguir')
            """), {"now": now_utc(), "cid": contact_id})
            insert_history(session, event_type="email.cancelled", entity_type="contact",
                           entity_id=str(contact_id),
                           message="Envío cancelado a mano: el contacto pasa a Revisar manual y no se "
                                   "vuelve a programar solo (para reactivarlo: «Volver a cola»).")
        return {"cancelled": job_id, "deleted": job_id}


def _today_start_utc() -> datetime:
    """Medianoche de hoy en hora Argentina, expresada en UTC."""
    art = now_art().replace(hour=0, minute=0, second=0, microsecond=0)
    return art.astimezone(timezone.utc)


def _first_slot_at_or_after(dt_utc: datetime, rules) -> datetime:
    """Primer momento >= dt_utc dentro de la ventana horaria y en día de envío."""
    slot = _next_slot_start_art(rules.start_hour, rules.end_hour, now=dt_utc.astimezone(ART_TZ))
    return slot.astimezone(timezone.utc)


def _release_stuck_processing_jobs() -> None:
    """Jobs reclamados por una corrida que murió (reinicio de Render) vuelven a la cola."""
    with get_session() as s:
        s.execute(text("""
            UPDATE email_jobs SET status = 'pending', claimed_at = NULL
            WHERE status = 'processing' AND sent_at IS NULL
              AND COALESCE(claimed_at, created_at) < :limit
        """), {"limit": now_utc() - timedelta(minutes=30)})


def _claim_next_job() -> dict | None:
    """Reclama UN job listo (pending → processing). SKIP LOCKED: dos corridas
    simultáneas (scheduler + 'Enviar ahora') nunca toman el mismo job."""
    with get_session() as s:
        row = s.execute(text("""
            UPDATE email_jobs SET status = 'processing', claimed_at = :now
            WHERE id = (
                SELECT id FROM email_jobs
                WHERE status = 'pending' AND scheduled_at <= :now
                ORDER BY scheduled_at ASC, id ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            RETURNING id
        """), {"now": now_utc()}).fetchone()
        if row is None:
            return None
        job = s.execute(text("""
            SELECT ej.id, ej.contact_id, ej.template_id, ej.cv_file_id, ej.schedule_id,
                   ej.scheduled_at, ej.retry_count, ej.created_at, ej.is_reminder,
                   c.email, c.name, c.company, c.industry, c.status AS contact_status,
                   c.next_action AS contact_next_action, c.bounced_at, c.replied_at,
                   c.reply_kind, c.alternative_email
            FROM email_jobs ej LEFT JOIN contacts c ON ej.contact_id = c.id
            WHERE ej.id = :id
        """), {"id": row[0]}).fetchone()
        return row_to_dict(job)


def _return_job_to_queue(job_id: int, delay_minutes: int = 0) -> None:
    """Devuelve el job a la cola sin contarlo como intento fallido."""
    with get_session() as s:
        s.execute(text("""
            UPDATE email_jobs SET status = 'pending', claimed_at = NULL,
                   scheduled_at = GREATEST(scheduled_at, :t)
            WHERE id = :id
        """), {"t": now_utc() + timedelta(minutes=delay_minutes), "id": job_id})


def _mark_limit_reached(s, contact_id: int, max_sends: int) -> None:
    """Llegó al máximo de envíos sin respuesta: sale de la cola, a revisión manual."""
    res = s.execute(text("""
        UPDATE contacts SET status = 'seguimiento', next_action = 'revisar_manual', updated_at = :now
        WHERE id = :id AND next_action IN ('enviar', 'seguir')
    """), {"now": now_utc(), "id": contact_id})
    s.execute(text("""
        UPDATE email_jobs SET status = 'cancelled', error_message = 'Límite de envíos'
        WHERE contact_id = :id AND status = 'pending'
    """), {"id": contact_id})
    if res.rowcount:
        insert_history(s, event_type="email.limit_reached", entity_type="contact",
                       entity_id=str(contact_id),
                       message=f"Recibió {max_sends} mails sin responder: pasa a revisión manual")


def _company_bounced_why(stats: dict) -> str:
    n = int(stats.get("domain_bounces") or 0)
    casillas = "otra casilla" if n == 1 else f"otras {n} casillas"
    return (f"No se envió: {casillas} de esta empresa ya rebotaron. "
            "Revisá si la dirección es real antes de mandar.")


def _company_replied_why(stats: dict) -> str:
    n = int(stats.get("company_replies") or 0)
    quien = "otra casilla" if n == 1 else f"otras {n} casillas"
    return (f"No se envió: {quien} de esta empresa ya respondió o te derivó. "
            "Mirá esa respuesta antes de escribir de nuevo.")


def review_contacts_of_blocked_companies() -> int:
    """Pasa a Revisar a los contactos en cola cuya empresa ya rebotó o ya
    respondió (mismas reglas que send_rules.evaluate_send → 'empresa_rebota' /
    'empresa_respondio'). Así no aparecen como "próximos envíos" en la cola
    hasta que el worker llegue a ellos. Corre al arrancar y cada hora, junto
    con el backfill. "Empresa" respeta los grupos de company_domains."""
    from modules import send_rules

    me_key = send_rules.company_key_sql("me.email")
    o_key = send_rules.company_key_sql("o.email")
    queued = """
        me.next_action IN ('enviar', 'seguir')
        AND me.bounced_at IS NULL
        AND COALESCE(lower(me.status), '') NOT IN ('sacar', 'portal')
        AND me.email LIKE '%@%'
        AND lower(split_part(me.email, '@', 2)) <> ALL(:public)
    """
    params = {"public": list(send_rules.PUBLIC_DOMAINS),
              "reasons": list(send_rules.DOMAIN_BLOCKING_BOUNCES),
              "kinds": list(send_rules.COMPANY_BLOCKING_REPLIES)}
    with get_session() as s:
        bounced = s.execute(text(f"""
            SELECT me.id, COUNT(o.id)
            FROM contacts me
            JOIN contacts o
              ON o.id <> me.id
             AND {o_key} = {me_key}
             AND o.bounced_at IS NOT NULL
             AND o.bounce_reason = ANY(:reasons)
             AND (me.send_counter_reset_at IS NULL OR o.bounced_at > me.send_counter_reset_at)
            WHERE {queued}
              AND NOT EXISTS (
                  SELECT 1 FROM email_jobs sj
                  WHERE sj.contact_id = me.id AND sj.status = 'sent' AND sj.sent_at IS NOT NULL
                    AND (me.send_counter_reset_at IS NULL OR sj.sent_at > me.send_counter_reset_at)
              )
            GROUP BY me.id
        """), params).fetchall()
        for cid, n in bounced:
            _mark_needs_review(s, cid, _company_bounced_why({"domain_bounces": n}))
        done = {cid for cid, _ in bounced}
        replied = s.execute(text(f"""
            SELECT me.id, COUNT(o.id)
            FROM contacts me
            JOIN contacts o
              ON o.id <> me.id
             AND {o_key} = {me_key}
             AND o.replied_at IS NOT NULL
             AND o.reply_kind = ANY(:kinds)
             AND (me.send_counter_reset_at IS NULL OR o.replied_at > me.send_counter_reset_at)
            WHERE {queued}
            GROUP BY me.id
        """), params).fetchall()
        replied = [(cid, n) for cid, n in replied if cid not in done]
        from modules.engagement_service import derivations_apply_enabled
        if derivations_apply_enabled(s):
            for cid, n in replied:
                _mark_needs_review(s, cid, _company_replied_why({"company_replies": n}))
        else:
            # Modo prueba (regla nueva): solo se guarda la lista de quién pasaría a Revisar.
            s.execute(text("""
                INSERT INTO system_settings (key, value) VALUES ('company_reply_preview', :v)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """), {"v": json.dumps({"at": now_utc().isoformat(),
                                    "contact_ids": [cid for cid, _ in replied]})})
            replied = []
    if bounced or replied:
        print(f"[email_jobs] A Revisar: {len(bounced)} por empresa que rebotó, "
              f"{len(replied)} por empresa que ya respondió")
    try:
        extra = review_excluded_and_dead_domains()
    except Exception as exc:  # no frena la revisión principal
        print(f"[email_jobs] No se pudo revisar exclusiones / dominios: {exc!r}")
        extra = 0
    return len(bounced) + len(replied) + extra


def review_excluded_and_dead_domains() -> int:
    """Contactos en cola de una empresa excluida → Sacar; de un dominio que no
    recibe correo (DNS) → Revisar. Mismas reglas que evaluate_send
    ('empresa_excluida' / 'dominio_sin_correo'), pero antes de llegar a la
    hora del envío: así no figuran como "próximos envíos"."""
    from modules import send_rules
    from modules.email_validation import check_domains

    with get_session() as s:
        rows = s.execute(text("""
            SELECT id, email, company FROM contacts
            WHERE next_action IN ('enviar', 'seguir')
              AND bounced_at IS NULL
              AND COALESCE(lower(status), '') NOT IN ('sacar', 'portal')
              AND email LIKE '%@%'
        """)).fetchall()
        entries = exclusions.load(s, use_cache=False)
        excluded = [(cid, e) for cid, email, company in rows
                    if (e := exclusions.match_company(entries, company, email))]
        for cid, entry in excluded:
            _mark_excluded(s, cid, entry.label)
        skip = {cid for cid, _ in excluded}
        rest = [(cid, send_rules.email_domain(email)) for cid, email, _ in rows if cid not in skip]
        domains = {d for _, d in rest if d and d not in send_rules.PUBLIC_DOMAINS}
        # Consulta en paralelo y llena el mismo recuerdo de 6 h que usa el envío
        pending = {d for d in domains if d not in _DOMAIN_MAIL_CACHE}
        for d, ok in check_domains(pending).items():
            if ok is not None:
                _DOMAIN_MAIL_CACHE[d] = (_time.monotonic(), ok)
        dead = [(cid, d) for cid, d in rest if _DOMAIN_MAIL_CACHE.get(d, (0, None))[1] is False]
        for cid, d in dead:
            _mark_needs_review(s, cid, _domain_dead_why(f"x@{d}"))
    if excluded or dead:
        print(f"[email_jobs] {len(excluded)} contactos de empresas excluidas → Sacar; "
              f"{len(dead)} con dominio sin correo → Revisar")
    return len(excluded) + len(dead)


_DOMAIN_MAIL_CACHE: dict[str, tuple[float, bool | None]] = {}
_DOMAIN_MAIL_TTL = 6 * 3600


def _domain_accepts_mail_cached(domain: str) -> bool | None:
    """¿El dominio recibe correo? (DNS: MX o A). None = público, vacío o no se
    pudo verificar. Se recuerda 6 h para no consultar el DNS en cada envío."""
    from modules import send_rules
    from modules.email_validation import domain_accepts_mail

    if not domain or domain in send_rules.PUBLIC_DOMAINS:
        return None
    cached = _DOMAIN_MAIL_CACHE.get(domain)
    if cached and _time.monotonic() - cached[0] < _DOMAIN_MAIL_TTL:
        return cached[1]
    result = domain_accepts_mail(domain)
    if result is not None:  # un error de red no se recuerda
        _DOMAIN_MAIL_CACHE[domain] = (_time.monotonic(), result)
    return result


def _domain_dead_why(email: str | None) -> str:
    domain = (email or "").rsplit("@", 1)[-1]
    return (f"El dominio {domain} no existe o no recibe correo (revisión DNS antes de enviar): "
            "no se envió. Revisá si la empresa cambió de dominio.")


def _mark_excluded(s, contact_id: int, label: str) -> None:
    """Empresa excluida: sale de la cola (Sacar) y se cancelan sus envíos."""
    why = f"Empresa excluida ({label}): no se le manda nada." if label else "Empresa excluida: no se le manda nada."
    s.execute(text("""
        UPDATE contacts SET status = 'sacar', next_action = 'revisar_manual', updated_at = :now
        WHERE id = :id
    """), {"now": now_utc(), "id": contact_id})
    s.execute(text("""
        UPDATE email_jobs SET status = 'cancelled', error_message = :e
        WHERE contact_id = :id AND status = 'pending'
    """), {"e": why[:500], "id": contact_id})
    insert_history(s, event_type="contact.excluded", entity_type="contact",
                   entity_id=str(contact_id), message=why)


def _mark_needs_review(s, contact_id: int, why: str) -> None:
    """Sale de la cola y va a Revisar (p. ej. auto-respuesta con otro mail)."""
    s.execute(text("""
        UPDATE contacts SET status = 'revisar', next_action = 'revisar', updated_at = :now
        WHERE id = :id
    """), {"now": now_utc(), "id": contact_id})
    s.execute(text("""
        UPDATE email_jobs SET status = 'cancelled', error_message = :e
        WHERE contact_id = :id AND status = 'pending'
    """), {"e": why[:500], "id": contact_id})
    insert_history(s, event_type="contact.review", entity_type="contact",
                   entity_id=str(contact_id), message=why)


def _register_send_failure(j: dict, exc: Exception, max_retries: int = 3) -> None:
    """Error no relacionado con el permiso de Gmail: reintento con espera
    creciente (5, 15 y 45 min) y después 'failed'."""
    err_msg = str(exc)[:500]
    retry_count = int(j.get("retry_count") or 0)
    try:
        with get_session() as s:
            if retry_count < max_retries:
                delay_min = 5 * (3 ** retry_count)
                s.execute(text("""
                    UPDATE email_jobs
                    SET status = 'pending', claimed_at = NULL, retry_count = :rc,
                        scheduled_at = :next_try, error_message = :err
                    WHERE id = :id
                """), {
                    "rc": retry_count + 1,
                    "next_try": now_utc() + timedelta(minutes=delay_min),
                    "err": err_msg, "id": j["id"],
                })
                print(f"[email_jobs] Fallo job {j['id']} ({j.get('email')}): {err_msg} "
                      f"— reintento {retry_count + 1}/{max_retries} en {delay_min} min")
            else:
                s.execute(text("""
                    UPDATE email_jobs SET status = 'failed', error_message = :err WHERE id = :id
                """), {"err": err_msg, "id": j["id"]})
                print(f"[email_jobs] Fallo definitivo job {j['id']} ({j.get('email')}) "
                      f"tras {retry_count} reintentos: {err_msg}")
    except Exception as db_exc:
        print(f"[email_jobs] No se pudo registrar fallo en DB: {db_exc}")


def deferral_note(reason: str, stats: dict, next_try: datetime) -> str:
    """Por qué un mail no salió a su hora y cuándo se reintenta (texto para el
    usuario). Función pura, con tests."""
    from modules import send_rules

    when = next_try.astimezone(ART_TZ).strftime("%d/%m %H:%M")
    texts = {
        "empresa_30_dias": (f"la empresa ya recibió {int(stats.get('company_sends_window') or 0)} mails "
                            f"en los últimos {send_rules.COMPANY_WINDOW_DAYS} días (máximo {send_rules.COMPANY_MAX_SENDS})"),
        "dominio_hoy": "la empresa ya recibió un mail hoy (máximo 1 por día)",
        "espera": "todavía no pasaron los días mínimos desde el último mail a este contacto",
        "fuera_de_oficina": "respondió con una respuesta automática: se espera antes de insistir",
    }
    return f"En espera: {texts.get(reason, reason)}. Se reintenta el {when} hs."


def _process_one_job(j: dict, rules) -> str:
    """Evalúa las reglas y, si corresponde, envía el job.
    Devuelve 'sent' | 'skipped' | 'failed' | 'gmail_paused'."""
    from modules import gmail_service, send_rules

    now = now_utc()
    with get_session() as s:
        stats = send_rules.contact_stats(s, j["contact_id"], j.get("email"), _today_start_utc())
        excluded = exclusions.match_company(exclusions.load(s), j.get("company"), j.get("email"))
    stats["company_excluded"] = bool(excluded)
    stats["domain_accepts_mail"] = _domain_accepts_mail_cached(send_rules.email_domain(j.get("email")))
    contact = {
        "next_action": normalize_next_action(j.get("contact_next_action")),
        "status": normalize_status(j.get("contact_status")),
        "bounced_at": j.get("bounced_at"),
        "replied_at": j.get("replied_at"),
        "reply_kind": j.get("reply_kind"),
        "alternative_email": j.get("alternative_email"),
        "email": j.get("email"),
    }
    verdict = send_rules.evaluate_send(contact, j, stats, rules, now)

    if not verdict.ok:
        with get_session() as s:
            if verdict.retry_after:
                # Postergado por una regla: queda escrito el motivo (cola, bandeja
                # e historial). Antes se movía en silencio y la pantalla seguía
                # mostrándolo como «sale hoy» (24/12: clear.com.ar, 4 mails en 30 días).
                next_try = _first_slot_at_or_after(verdict.retry_after, rules)
                note = deferral_note(verdict.reason, stats, next_try)
                s.execute(text("""
                    UPDATE email_jobs SET status = 'pending', claimed_at = NULL, scheduled_at = :t,
                           error_message = :note
                    WHERE id = :id
                """), {"t": next_try, "note": note[:500], "id": j["id"]})
                insert_history(s, event_type="email.deferred", entity_type="contact",
                               entity_id=str(j["contact_id"]), message=note)
            else:
                s.execute(text("""
                    UPDATE email_jobs SET status = 'cancelled', error_message = :e WHERE id = :id
                """), {"e": f"Regla de envío: {verdict.reason}", "id": j["id"]})
                if verdict.reason == "limite":
                    _mark_limit_reached(s, j["contact_id"], rules.max_sends)
                elif verdict.reason == "mail_alternativo":
                    _mark_needs_review(s, j["contact_id"],
                                       "Auto-respuesta con otro mail de contacto: revisar a mano")
                elif verdict.reason == "empresa_rebota":
                    _mark_needs_review(s, j["contact_id"], _company_bounced_why(stats))
                elif verdict.reason == "empresa_respondio":
                    _mark_needs_review(s, j["contact_id"], _company_replied_why(stats))
                elif verdict.reason == "empresa_excluida":
                    _mark_excluded(s, j["contact_id"], excluded.label if excluded else "")
                elif verdict.reason == "dominio_sin_correo":
                    _mark_needs_review(s, j["contact_id"], _domain_dead_why(j.get("email")))
        print(f"[email_jobs] Job {j['id']} no sale ({verdict.reason}) — {j.get('email')}")
        return "skipped"

    try:
        # Plantilla y CV: explícito del job o automático por rubro (misma
        # resolución que el preview — lo que se ve es lo que sale).
        with get_session() as s:
            tmpl, cv_info = resolve_job_template_cv(
                s, j.get("industry"), j.get("template_id"), j.get("cv_file_id"),
                is_reminder=bool(j.get("is_reminder")),
            )
        cv_bytes: bytes | None = None
        cv_filename = cv_info.get("original_name") if cv_info else None
        if cv_info and cv_info.get("file_path"):
            from modules import supabase_storage
            cv_bytes = supabase_storage.download(cv_info["file_path"])

        mail_contact = {"name": j["name"], "company": j["company"], "email": j["email"]}
        if tmpl:
            rendered = render_template(tmpl, mail_contact)
        else:
            rendered = {
                "subject": f"Postulacion y CV - {j['company'] or j['email']}",
                "body": f"{j['name'] or 'Hola'},\n\nTe comparto mi CV.\n\nGracias,\nGabriel",
            }
        send_result = gmail_service.send_email(
            to=j["email"],
            subject=rendered["subject"],
            body=rendered["body"],
            cv_bytes=cv_bytes,
            cv_filename=cv_filename,
        )
    except gmail_service.GmailAuthError as exc:
        # Permiso de Gmail vencido o revocado: pausa, no es un fallo del job.
        _return_job_to_queue(j["id"])
        gmail_service.set_auth_state(False, str(exc))
        print(f"[email_jobs] Gmail sin permiso — cola en pausa: {exc}")
        return "gmail_paused"
    except gmail_service.GmailTemporaryError as exc:
        _return_job_to_queue(j["id"], delay_minutes=15)
        print(f"[email_jobs] Gmail con falla temporal — se reintenta en 15 min: {exc}")
        return "gmail_paused"
    except Exception as exc:
        _register_send_failure(j, exc)
        return "failed"

    with get_session() as s:
        # Sellar la plantilla/CV que realmente se usaron (los jobs automáticos
        # tienen NULL): las estadísticas por plantilla cuentan lo enviado.
        s.execute(text("""
            UPDATE email_jobs SET status = 'sent', sent_at = :now, claimed_at = NULL, error_message = NULL,
                gmail_message_id = :msg_id, thread_id = :thread_id,
                template_id = :used_tmpl, cv_file_id = :used_cv
            WHERE id = :id
        """), {
            "now": now, "msg_id": send_result["id"],
            "thread_id": send_result.get("thread_id"),
            "used_tmpl": tmpl["id"] if tmpl else None,
            "used_cv": cv_info["id"] if cv_info else None,
            "id": j["id"],
        })

        # En vez de la vieja cola circular: como mucho UN recordatorio.
        follow_up_art = None
        if stats["sends"] + 1 < rules.max_sends:
            next_at = _first_slot_at_or_after(now + timedelta(days=rules.min_days_between), rules)
            s.execute(text("""
                INSERT INTO email_jobs (contact_id, template_id, cv_file_id, frequency_days,
                    schedule_id, scheduled_at, status, created_at, is_reminder)
                VALUES (:contact_id, NULL, NULL, 0, :schedule_id, :scheduled_at,
                    'pending', :now, TRUE)
            """), {
                "contact_id": j["contact_id"], "schedule_id": j.get("schedule_id"),
                "scheduled_at": next_at, "now": now,
            })
            follow_up_art = next_at.astimezone(ART_TZ).date().isoformat()
        else:
            _mark_limit_reached(s, j["contact_id"], rules.max_sends)

        s.execute(text("""
            UPDATE contacts
            SET last_sent_at = :now, updated_at = :now,
                follow_up_date = COALESCE(:fdate, follow_up_date)
            WHERE id = :id
        """), {"fdate": follow_up_art, "now": now, "id": j["contact_id"]})
        _check_and_advance_cycle(s)
        kind = "Recordatorio" if j.get("is_reminder") else "Email"
        insert_history(s, event_type="email.sent", entity_type="contact",
                       entity_id=str(j["contact_id"]),
                       message=f"{kind} enviado a {j['email']}")
    print(f"[email_jobs] {kind} enviado a {j['email']} (job {j['id']})")
    return "sent"


# ── Pausa manual de TODOS los envíos automáticos ───────────────────────────────
# app_settings.sending_paused: vacío = activo; con texto = pausado (el texto es
# el motivo). Frena la cola de email_jobs y los reenvíos del Asistente. Se usa
# cuando hay que corregir plantillas/perfil y no puede salir ni un mail más.

def get_sending_pause(session=None) -> dict:
    def _read(s):
        row = s.execute(text(
            "SELECT value, updated_at FROM app_settings WHERE key = 'sending_paused'"
        )).fetchone()
        reason = (row[0] or "").strip() if row else ""
        return {"paused": bool(reason), "reason": reason or None,
                "since": row[1].isoformat() if row and reason and row[1] else None}
    if session is not None:
        return _read(session)
    with get_session() as s:
        return _read(s)


def set_sending_pause(paused: bool, reason: str | None = None) -> dict:
    value = ((reason or "").strip() or "Pausa manual") if paused else ""
    with get_session() as s:
        s.execute(text("""
            INSERT INTO app_settings (key, value, updated_at)
            VALUES ('sending_paused', :val, :now)
            ON CONFLICT (key) DO UPDATE SET value = :val, updated_at = :now
        """), {"val": value, "now": now_utc()})
        insert_history(s, event_type="sending.paused" if paused else "sending.resumed",
                       entity_type="system", entity_id="email_jobs",
                       message=(f"Envíos automáticos en pausa: {value}" if paused
                                else "Envíos automáticos reactivados"))
    return get_sending_pause()


def process_pending_email_jobs() -> dict:
    """Una corrida del envío automático (cada 10 min y botón 'Enviar ahora').

    Reglas de ritmo: solo en días y horario del cronograma por defecto, como
    mucho `daily_limit` mails por día (hora Argentina), nunca dos envíos a
    menos de `interval_minutes` y como mucho UN envío por corrida — así un
    cold start de Render no larga una ráfaga de mails atrasados. Si Gmail no
    está disponible, la cola se pausa sin tocar ningún job.
    """
    from modules import gmail_service, send_rules

    pause = get_sending_pause()
    if pause["paused"]:
        return {"sent": 0, "paused": "manual", "reason": pause["reason"]}

    _release_stuck_processing_jobs()
    reschedule_overdue_jobs()

    with get_session() as s:
        rules = send_rules.load_rules(s)
        sent_today, last_sent = s.execute(text(
            "SELECT COUNT(*), MAX(sent_at) FROM email_jobs WHERE sent_at >= :t0"
        ), {"t0": _today_start_utc()}).fetchone()
    sent_today = int(sent_today or 0)
    now_local = now_art()

    if not _is_sending_day(now_local):
        return {"sent": 0, "paused": "dia_no_habil"}
    if not (rules.start_hour <= now_local.hour < rules.end_hour):
        return {"sent": 0, "paused": "fuera_de_horario"}
    if sent_today >= rules.daily_limit:
        return {"sent": 0, "paused": "tope_diario", "sent_today": sent_today}
    if last_sent is not None:
        if last_sent.tzinfo is None:
            last_sent = last_sent.replace(tzinfo=timezone.utc)
        if now_utc() - last_sent < timedelta(minutes=rules.interval_minutes):
            return {"sent": 0, "paused": "ritmo"}

    state = gmail_service.auth_check()  # 'ok' | 'temporal' | 'desconectado'
    if state != "ok":
        print(f"[email_jobs] Envío en pausa: Gmail {state}")
        return {"sent": 0, "paused": f"gmail_{state}"}

    result = {"sent": 0, "skipped": 0, "failed": 0}
    # Hasta 15 jobs salteados por las reglas, pero como mucho 1 envío real.
    for _ in range(15):
        job = _claim_next_job()
        if job is None:
            break
        outcome = _process_one_job(job, rules)
        if outcome == "gmail_paused":
            result["paused"] = "gmail"
            break
        result[outcome] += 1
        if outcome != "skipped":
            break

    print(f"[email_jobs] Corrida — {result} · hoy: {sent_today + result['sent']}/"
          f"{rules.daily_limit} · hora ART: {now_local.strftime('%H:%M')}")
    return result



def get_email_preview(contact_id: int) -> dict:
    """Devuelve asunto, cuerpo renderizado e info del CV para el próximo job pendiente."""
    with get_session() as session:
        row = session.execute(
            text(f"SELECT {_CONTACT_COLS} FROM contacts WHERE id = :id"),
            {"id": contact_id},
        ).fetchone()
        if row is None:
            raise ServiceError("Contacto no encontrado.", HTTPStatus.NOT_FOUND)
        contact = row_to_dict(row)

        job_row = session.execute(text("""
            SELECT ej.id, ej.template_id, ej.cv_file_id, ej.scheduled_at, ej.is_reminder
            FROM email_jobs ej
            WHERE ej.contact_id = :id AND ej.status = 'pending'
            ORDER BY ej.scheduled_at ASC LIMIT 1
        """), {"id": contact_id}).fetchone()

        job_template_id = None
        job_cv_file_id = None
        job_scheduled_at = None
        job_is_reminder = False
        if job_row:
            j = row_to_dict(job_row)
            job_scheduled_at = j.get("scheduled_at")
            job_is_reminder = bool(j.get("is_reminder"))
            job_template_id = j.get("template_id")
            job_cv_file_id = j.get("cv_file_id")

        # Misma resolución que el envío real (resolve_job_template_cv):
        # explícito del job → default del rubro → default global
        tmpl, cv_row = resolve_job_template_cv(
            session, contact.get("industry"), job_template_id, job_cv_file_id,
            is_reminder=job_is_reminder,
        )
        cv_info = {"id": cv_row["id"], "name": cv_row["original_name"]} if cv_row else None

    if tmpl:
        rendered = render_template(tmpl, contact)
    else:
        rendered = {
            "subject": f"Postulacion y CV - {contact.get('company') or contact.get('email')}",
            "body": f"Hola,\n\nTe comparto mi CV.\n\nGracias,\nGabriel",
        }

    sched_str = None
    if job_scheduled_at is not None:
        if hasattr(job_scheduled_at, "isoformat"):
            sched_str = job_scheduled_at.isoformat()
        else:
            sched_str = str(job_scheduled_at)

    return {
        "subject": rendered["subject"],
        "body": rendered["body"],
        "cv": cv_info,
        "scheduled_at": sched_str,
        "is_reminder": job_is_reminder,
    }


# ---------------------------------------------------------------------------
# Ciclo de envío
# ---------------------------------------------------------------------------

def _get_cycle_started_at(session) -> datetime:
    row = session.execute(
        text("SELECT value FROM app_settings WHERE key = 'cycle_started_at'")
    ).fetchone()
    if row:
        try:
            dt = datetime.fromisoformat(row[0])
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except Exception:
            pass
    return datetime.now(timezone.utc)


def _start_new_cycle(session) -> datetime:
    now = now_utc()
    session.execute(text("""
        INSERT INTO app_settings (key, value, updated_at)
        VALUES ('cycle_started_at', :val, :now)
        ON CONFLICT (key) DO UPDATE SET value = :val, updated_at = :now
    """), {"val": now.isoformat(), "now": now})
    print(f"[ciclo] Nuevo ciclo iniciado: {now.isoformat()}")
    return now


def _check_and_advance_cycle(session) -> bool:
    """Verifica si el ciclo terminó (todos los contactos enviados) y arranca uno nuevo."""
    cycle_start = _get_cycle_started_at(session)
    pending_count = session.execute(text("""
        SELECT COUNT(*) FROM contacts
        WHERE next_action = 'enviar'
        AND (last_sent_at IS NULL OR last_sent_at < :cycle_start)
    """), {"cycle_start": cycle_start}).scalar()
    if pending_count == 0:
        _start_new_cycle(session)
        return True
    return False


def get_cycle_info() -> dict:
    """Retorna la fecha de inicio del ciclo actual."""
    with get_session() as session:
        cycle_started_at = _get_cycle_started_at(session)
        total = session.execute(text(
            "SELECT COUNT(*) FROM contacts WHERE next_action = 'enviar'"
        )).scalar()
        sent_this_cycle = session.execute(text("""
            SELECT COUNT(*) FROM contacts
            WHERE next_action = 'enviar' AND last_sent_at >= :cycle_start
        """), {"cycle_start": cycle_started_at}).scalar()
    return {
        "cycle_started_at": cycle_started_at.isoformat(),
        "total_enviar": total,
        "sent_this_cycle": sent_this_cycle,
        "pending_this_cycle": total - sent_this_cycle,
    }


def backfill_missing_email_jobs() -> int:
    """Crea el job que falta para contactos con next_action='enviar' sin job en cola.

    Se llama al arrancar el servidor y cada hora, para recuperar contactos que
    quedaron sin job (por ejemplo, tras una caída del backend). Respeta las
    reglas de envío: quien ya llegó al máximo pasa a revisión manual en vez de
    recibir otro job, y el recordatorio se programa recién a los
    `min_days_between` días del último envío.
    """
    from modules import send_rules

    try:
        review_contacts_of_blocked_companies()
    except Exception as exc:
        print(f"[email_jobs] No se pudo revisar empresas que rebotaron o respondieron: {exc}")

    with get_session() as session:
        sched_row = session.execute(
            text("SELECT * FROM delivery_schedules WHERE is_default = 1 LIMIT 1")
        ).fetchone()
        if sched_row is None:
            return 0
        schedule = row_to_dict(sched_row)
        schedule_id = schedule["id"]
        rules = send_rules.load_rules(session)

        # 'processing' cuenta como job vivo: si el contacto está siendo enviado
        # en este momento, el envío mismo crea su recordatorio — crear otro acá
        # lo duplicaría.
        contacts = session.execute(text("""
            SELECT c.id,
                   (SELECT COUNT(*) FROM email_jobs s
                     WHERE s.contact_id = c.id AND s.status = 'sent' AND s.sent_at IS NOT NULL
                       AND (c.send_counter_reset_at IS NULL OR s.sent_at > c.send_counter_reset_at)
                   ) AS sends,
                   (SELECT MAX(s.sent_at) FROM email_jobs s
                     WHERE s.contact_id = c.id AND s.status = 'sent' AND s.sent_at IS NOT NULL
                       AND (c.send_counter_reset_at IS NULL OR s.sent_at > c.send_counter_reset_at)
                   ) AS last_sent
            FROM contacts c
            WHERE c.next_action = 'enviar'
              AND c.bounced_at IS NULL
              AND COALESCE(lower(c.status), '') NOT IN ('sacar', 'portal')
              AND NOT EXISTS (
                  SELECT 1 FROM email_jobs ej
                  WHERE ej.contact_id = c.id AND ej.status IN ('pending', 'processing')
              )
            ORDER BY c.id ASC
        """)).fetchall()

        if not contacts:
            return 0

        # El tail es el MAX(scheduled_at) de los jobs pending "de primera vuelta"
        # (los recordatorios a 30 días no cuentan: si no, todo lo nuevo
        # quedaría detrás de ellos).
        max_row = session.execute(text("""
            SELECT MAX(scheduled_at) FROM email_jobs
            WHERE schedule_id = :sid AND status = 'pending' AND NOT is_reminder
        """), {"sid": schedule_id}).fetchone()
        tail = max_row[0] if max_row and max_row[0] else None
        if tail is not None and tail.tzinfo is None:
            tail = tail.replace(tzinfo=timezone.utc)

        interval = rules.interval_minutes
        created = 0
        limited = 0
        now = now_utc()

        for row in contacts:
            contact_id, sends, last_sent = row[0], int(row[1] or 0), row[2]
            if sends >= rules.max_sends:
                _mark_limit_reached(session, contact_id, rules.max_sends)
                limited += 1
                continue
            is_reminder = sends >= 1

            if is_reminder and last_sent is not None:
                if last_sent.tzinfo is None:
                    last_sent = last_sent.replace(tzinfo=timezone.utc)
                # El recordatorio va en su fecha, sin mover el tail de la cola.
                slot = _first_slot_at_or_after(
                    max(now, last_sent + timedelta(days=rules.min_days_between)), rules
                )
            else:
                if tail is None:
                    tail = calc_job_scheduled_at(schedule, 0)
                else:
                    tail = _first_slot_at_or_after(tail + timedelta(minutes=interval), rules)
                slot = tail

            session.execute(text("""
                INSERT INTO email_jobs (contact_id, template_id, cv_file_id, frequency_days,
                    schedule_id, scheduled_at, status, created_at, is_reminder)
                VALUES (:cid, NULL, NULL, 0, :sid, :t, 'pending', :now, :rem)
            """), {"cid": contact_id, "sid": schedule_id, "t": slot, "now": now,
                   "rem": is_reminder})
            session.execute(text("""
                UPDATE contacts SET follow_up_date = :fdate, updated_at = :now WHERE id = :id
            """), {"fdate": slot.astimezone(ART_TZ).date().isoformat(), "now": now, "id": contact_id})
            created += 1

    print(f"[backfill] {created} jobs creados; {limited} contactos llegaron al límite de envíos.")
    return created


def reschedule_overdue_jobs() -> int:
    """Reprograma jobs pending ESTANCADOS (de días anteriores) al final de la cola.

    Los jobs atrasados de hoy NO se tocan: el claim de process_pending_email_jobs
    los envía con normalidad (máx. 25 por ciclo), así una caída temporal del
    backend no frena la cola. Solo los jobs cuyo día ya pasó se reubican al
    final, para que salgan del filtro 'Hoy' y retomen su posición circular.
    Los jobs sin cronograma tampoco se tocan: se envían apenas el backend
    esté disponible.
    """
    now = now_utc()
    # Umbral: inicio del día actual en ART. Lo anterior a esto es "estancado".
    today_art_start = now.astimezone(ART_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    threshold = today_art_start.astimezone(timezone.utc)

    with get_session() as session:
        rows = session.execute(text("""
            SELECT ej.id, ej.contact_id, ej.schedule_id,
                   ds.start_hour_art, ds.end_hour_art, ds.interval_minutes
            FROM email_jobs ej
            JOIN delivery_schedules ds ON ej.schedule_id = ds.id
            WHERE ej.status = 'pending' AND ej.scheduled_at < :threshold
              AND NOT ej.is_reminder
            ORDER BY ej.schedule_id, ej.id ASC
        """), {"threshold": threshold}).fetchall()

        if not rows:
            return 0

        # Para cada schedule_id, el "final de cola" es MAX(scheduled_at) de jobs
        # pending NO estancados. Lo calculamos una sola vez por schedule y lo
        # actualizamos a medida que agregamos jobs.
        tail: dict = {}

        rescheduled = 0
        for row in rows:
            j = row_to_dict(row)
            sid = j.get("schedule_id")
            interval = max(1, int(j.get("interval_minutes") or 15))

            if sid not in tail:
                max_row = session.execute(text("""
                    SELECT MAX(scheduled_at) FROM email_jobs
                    WHERE schedule_id = :sid AND status = 'pending' AND scheduled_at >= :threshold
                      AND NOT is_reminder
                """), {"sid": sid, "threshold": threshold}).fetchone()
                max_sched = max_row[0] if max_row and max_row[0] else None
                if max_sched is not None:
                    if hasattr(max_sched, "tzinfo") and max_sched.tzinfo is None:
                        max_sched = max_sched.replace(tzinfo=timezone.utc)
                    # El primer reubicado va DESPUÉS del último de la cola
                    tail[sid] = max_sched + timedelta(minutes=interval)
                else:
                    # Cola vacía: calcular próximo slot hábil desde ahora
                    sched_dict = {
                        "start_hour_art": j["start_hour_art"],
                        "end_hour_art": j["end_hour_art"],
                        "interval_minutes": interval,
                    }
                    tail[sid] = calc_job_scheduled_at(sched_dict, 0)
            else:
                tail[sid] = tail[sid] + timedelta(minutes=interval)

            next_slot = tail[sid]

            session.execute(text("""
                UPDATE email_jobs SET scheduled_at = :t WHERE id = :id
            """), {"t": next_slot, "id": j["id"]})

            follow_up_art = next_slot.astimezone(ART_TZ).date().isoformat()
            session.execute(text("""
                UPDATE contacts SET follow_up_date = :fdate, updated_at = :now
                WHERE id = :id
            """), {"fdate": follow_up_art, "now": now_utc(), "id": j["contact_id"]})

            rescheduled += 1

    if rescheduled:
        print(f"[scheduler] {rescheduled} jobs vencidos reubicados al final de la cola.")
    return rescheduled


def retry_failed_email_jobs() -> dict:
    """Resetea jobs con status='failed' a 'pending' con scheduled_at=ahora.

    Solo reintenta jobs de contactos que siguen en el circuito de envío
    (enviar/seguir, sin rebote) y que no tengan ya otro job vivo — evita
    duplicar la cola y re-enviar a direcciones que rebotaron."""
    with get_session() as session:
        result = session.execute(text("""
            UPDATE email_jobs ej
            SET status = 'pending', scheduled_at = :now, error_message = NULL
            FROM contacts c
            WHERE ej.contact_id = c.id
              AND ej.status = 'failed'
              AND c.next_action IN ('enviar', 'seguir')
              AND c.bounced_at IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM email_jobs vivo
                  WHERE vivo.contact_id = ej.contact_id
                    AND vivo.status IN ('pending', 'processing')
              )
        """), {"now": now_utc()})
        retried = result.rowcount
    print(f"[email_jobs] Retry: {retried} jobs fallidos reseteados a pending.")
    return {"retried": retried}
