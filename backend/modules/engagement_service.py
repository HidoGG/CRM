"""Engagement: detección de respuestas, rebotes y métricas de conversión.

Cierra el ciclo del outreach: hoy el CRM envía correos pero no sabe quién
contestó ni qué direcciones rebotaron. Mantener el bounce rate bajo es
crítico para no perder reputación del remitente en Gmail.

Requiere el scope gmail.readonly (además de gmail.send). Si el token vigente
no lo tiene, las funciones devuelven un resultado informativo sin lanzar.
"""
from __future__ import annotations

import base64
import json
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

_ART_TZ = ZoneInfo("America/Argentina/Buenos_Aires")

from sqlalchemy import bindparam, text

from modules.database import get_session, insert_history, now_utc, row_to_dict

EMAIL_RE = re.compile(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}", re.IGNORECASE)

# ── Bounce reason helpers ──────────────────────────────────────────────────────
# Clasificación basada en:
#   RFC 3463 (Enhanced Mail System Status Codes): https://www.rfc-editor.org/rfc/rfc3463
#   RFC 3464 (DSN format): https://www.rfc-editor.org/rfc/rfc3464

# Mapeo de prefijo de status code (RFC 3463) → razón clasificada
_STATUS_CODE_MAP = [
    ("5.1.1", "usuario_inexistente"),   # Bad destination mailbox address
    ("5.1.2", "dominio_invalido"),      # Bad destination system address
    ("5.1.3", "direccion_invalida"),    # Bad destination mailbox address syntax
    ("5.1.6", "usuario_inexistente"),   # Mailbox moved permanently (no forwarding)
    ("5.4.1", "direccion_invalida"),    # Recipient address rejected: Access denied (Microsoft 365)
    ("5.2.1", "casilla_desactivada"),   # Mailbox disabled, not accepting messages
    ("5.2.2", "casilla_llena"),         # Mailbox full
    ("5.2.3", "tamano_excedido"),       # Message length exceeds administrative limit
    ("5.4.4", "dominio_invalido"),      # Unable to route (DNS failure)
    ("5.7.0", "rechazado_politica"),    # Other security/policy status
    ("5.7.1", "rechazado_politica"),    # Delivery not authorized
]

# Frases heurísticas: inglés + español (Gmail genera notificaciones en el idioma del usuario).
# Las frases en español cubren los rebotes generados por Google (mailer-daemon@googlemail.com)
# cuando no hay parte MIME message/delivery-status separada.
_HEURISTIC_RULES = [
    # Usuario inexistente
    (["user unknown", "no such user", "does not exist", "invalid user",
      "no mailbox", "bad destination", "user not found",
      "mailbox not found", "recipient not found",
      # español (Gmail)
      "no se encuentra o no puede recibir"], "usuario_inexistente"),
    # Casilla llena
    (["mailbox full", "over quota", "quota exceeded", "storage limit",
      "mailbox size limit", "user over quota",
      # español
      "casilla llena", "cuota excedida"], "casilla_llena"),
    # Dominio inválido / DNS
    (["domain not found", "host not found", "no mx", "invalid domain",
      "name or service not known", "domain lookup failed",
      "nxdomain", "domain name not found", "dns error",
      # español (Gmail: "no encontramos el dominio")
      "no encontramos el dominio", "dominio no encontrado"], "dominio_invalido"),
    # Cuenta desactivada
    (["account disabled", "account closed", "account deactivated",
      "mailbox disabled", "account does not exist", "inactive account",
      # variantes con "account" genérico + rechazo
      "account suspended"], "casilla_desactivada"),
    # Rechazado por política / spam
    (["spam", "blocked", "blacklist", "dmarc", "spf", "policy violation",
      "policy rejection", "rejected due to", "address rejected"], "rechazado_politica"),
    # Persona ya no trabaja ahí
    (["no longer works", "has left", "person has", "left the company",
      "no longer with", "no longer employed", "no longer at",
      # español
      "ya no trabaja", "no trabaja más"], "persona_no_trabaja"),
    # Rebote temporario
    (["temporary", "try again", "temporarily",
      # español (Gmail: "Hubo un problema temporal")
      "problema temporal", "entrega no se completó",
      "seguirá intentando"], "rebote_temporario"),
]


def _decode_part_data(data: str) -> str:
    """Decodifica base64url de Gmail API a string UTF-8."""
    if not data:
        return ""
    try:
        return base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")
    except Exception:
        return ""


def _find_mime_parts(payload: dict, mime_prefix: str) -> list[dict]:
    """Recorre recursivamente las partes MIME y devuelve las que coinciden."""
    results = []
    if payload.get("mimeType", "").lower().startswith(mime_prefix.lower()):
        results.append(payload)
    for part in payload.get("parts", []):
        results.extend(_find_mime_parts(part, mime_prefix))
    return results


def _parse_bounce_reason(payload: dict) -> str:
    """
    Clasifica el motivo de rebote a partir del payload de Gmail API (format=full).

    Estrategia en tres niveles:
    1. RFC 3464 DSN MIME: busca la parte message/delivery-status (fuente autoritativa).
    2. Regex sobre texto plano: Gmail embebe los campos Status/Diagnostic-Code
       directamente en el body text/plain en lugar de una parte MIME separada.
    3. Heurística de frases: cubre inglés y español para servidores no estándar.

    Referencias:
    - RFC 3464: https://www.rfc-editor.org/rfc/rfc3464
    - RFC 3463: https://www.rfc-editor.org/rfc/rfc3463
    """
    status_code = ""
    diagnostic_text = ""

    # Recopilar todo el texto plano del mensaje
    plain_parts = _find_mime_parts(payload, "text/plain")
    all_text = ""
    for part in plain_parts:
        all_text += " " + _decode_part_data(part.get("body", {}).get("data", "")).lower()
    all_text += " " + payload.get("snippet", "").lower()

    # Nivel 1: buscar parte MIME message/delivery-status (RFC 3464)
    dsn_parts = _find_mime_parts(payload, "message/delivery-status")
    for part in dsn_parts:
        raw = _decode_part_data(part.get("body", {}).get("data", ""))
        for line in raw.splitlines():
            key, _, val = line.partition(":")
            key_low = key.strip().lower()
            if key_low == "status" and not status_code:
                status_code = val.strip()
            elif key_low == "diagnostic-code" and not diagnostic_text:
                diagnostic_text = val.strip().lower()

    # Nivel 2: si no hubo parte DSN separada, extraer Status del texto plano.
    # Gmail embebe los campos RFC 3464 directamente en el text/plain body.
    if not status_code:
        m = re.search(r"\bstatus:\s*([45]\.\d+\.\d+)", all_text, re.IGNORECASE)
        if m:
            status_code = m.group(1).strip()
    if not diagnostic_text:
        m = re.search(r"diagnostic-code:\s*smtp;\s*(.+?)(?:\n|$)", all_text, re.IGNORECASE)
        if m:
            diagnostic_text = m.group(1).strip().lower()

    all_text = diagnostic_text + " " + all_text

    # Clasificar por código de status (RFC 3463) — fuente más confiable
    if status_code:
        for prefix, reason in _STATUS_CODE_MAP:
            if status_code.startswith(prefix):
                return reason
        if status_code.startswith("4."):
            return "rebote_temporario"
        if status_code.startswith("5."):
            return "direccion_invalida"

    # Nivel 3: heurística sobre texto (inglés + español)
    for keywords, reason in _HEURISTIC_RULES:
        if any(kw in all_text for kw in keywords):
            return reason

    return "rebote_email"  # fallback genérico


# ── Auto-reply (respuestas automáticas) ───────────────────────────────────────
# Ordenadas de más específico a más genérico para que la primera coincidencia gane.

_AUTOREPLY_REASON_RULES = [
    (["maternity leave", "paternity leave", "parental leave", "on maternity", "on paternity",
      "baby leave", "pregnancy leave",
      "licencia de maternidad", "licencia maternal", "licencia de paternidad",
      "licencia parental", "maternidad", "paternidad", "baja por maternidad",
      "baja maternal", "embarazada", "licencia por maternidad"],
     "licencia_maternidad"),
    (["medical leave", "sick leave", "medical absence", "health reasons",
      "on medical", "health issue", "ill health",
      "licencia médica", "licencia por enfermedad", "baja médica",
      "motivos de salud", "por enfermedad", "baja por enfermedad",
      "enfermedad", "internado", "licencia por salud"],
     "licencia_medica"),
    (["out of office", "on vacation", "away from the office", "on leave",
      "will be back", "currently away", "currently out", "will return",
      "back on", "out of the office until", "off until", "annual leave",
      "ausente", "fuera de la oficina", "de vacaciones", "en vacaciones",
      "regreso el", "estaré de vuelta", "no me encuentro",
      "no estoy disponible", "licencia", "periodo vacacional",
      "en este momento me encuentro fuera"],
     "ausencia_temporal"),
]

_AUTOREPLY_SUBJECT_KEYWORDS = [
    "automatic reply", "out of office", "autoreply", "auto-reply", "auto reply",
    "respuesta automática", "respuesta automatica", "fuera de la oficina",
    "ausencia temporal", "autorespuesta",
]

# Patrones contextuales para extraer email alternativo del cuerpo del mensaje
_ALT_EMAIL_CONTEXT_PATTERNS = [
    r"(?:please\s+)?(?:contact|email|reach)\s+[\w\s]{0,25}?(?:at|en)\s+([a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,})",
    r"(?:please\s+)?(?:contact|email|write\s+to)\s+([a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,})",
    r"forward(?:ing)?\s+(?:to|at)\s+([a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,})",
    r"(?:puede[sn]?\s+)?(?:escribir|contactar|comunicar(?:se)?)\s+(?:a[l]?\s+)?([a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,})",
    r"(?:escriba|escribirme|escribame)\s+(?:a\s+)?([a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,})",
    r"(?:contactar\s+con|comunicarse\s+con)\s+\S+\s+(?:en|a[l]?)\s+([a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,})",
]

_KNOWN_NOREPLY_DOMAINS = {"google.com", "googlemail.com", "microsoft.com", "outlook.com"}


def _is_autoreply_message(header_map: dict, subject: str, body_snippet: str) -> bool:
    """Detecta si un mensaje es una auto-respuesta por headers, asunto y cuerpo."""
    auto_submitted = header_map.get("auto-submitted", "").lower()
    if auto_submitted and auto_submitted != "no":
        return True
    if header_map.get("x-autoreply") or header_map.get("x-autoresponder") or header_map.get("x-auto-response-suppress"):
        return True
    if any(kw in subject.lower() for kw in _AUTOREPLY_SUBJECT_KEYWORDS):
        return True
    autoreply_body_triggers = [
        "out of office", "fuera de la oficina", "this is an automatic",
        "esta es una respuesta automática", "auto-reply", "autorespuesta",
        "respuesta automática",
    ]
    return any(kw in body_snippet.lower() for kw in autoreply_body_triggers)


def _classify_autoreply_reason(text: str) -> str:
    """Clasifica el tipo de ausencia a partir del texto de la auto-respuesta."""
    text_lower = text.lower()
    for keywords, reason in _AUTOREPLY_REASON_RULES:
        if any(kw in text_lower for kw in keywords):
            return reason
    return "ausencia_temporal"


def _extract_alternative_email(body_text: str, original_email: str) -> str | None:
    """Extrae un email alternativo/de reenvío del cuerpo de la auto-respuesta."""
    original_lower = original_email.lower()
    text_lower = body_text.lower()

    # Primero prueba patrones contextuales (más precisos)
    for pattern in _ALT_EMAIL_CONTEXT_PATTERNS:
        m = re.search(pattern, text_lower, re.IGNORECASE)
        if m:
            candidate = m.group(1).lower()
            domain = candidate.split("@")[-1] if "@" in candidate else ""
            if candidate != original_lower and domain not in _KNOWN_NOREPLY_DOMAINS:
                return candidate

    # Fallback: si hay exactamente un email diferente en el cuerpo, es el alternativo
    all_emails = list({e.lower() for e in EMAIL_RE.findall(body_text)})
    others = [
        e for e in all_emails
        if e != original_lower
        and not any(e.endswith(f"@{d}") for d in _KNOWN_NOREPLY_DOMAINS)
        and "noreply" not in e
        and "no-reply" not in e
    ]
    return others[0] if len(others) == 1 else None


def _store_autoreply_detection(job: dict, reason: str, alt_email: str | None, reply_thread_id: str | None = None) -> None:
    """Persiste una auto-respuesta (vacaciones, licencia, ya no trabaja ahí…).

    - Sin otro mail de contacto: el contacto SIGUE en la cola; las reglas de
      envío (send_rules) postergan su próximo mail 14 días desde la
      auto-respuesta. Antes se lo sacaba de la cola para siempre.
    - Con otro mail de contacto ("escribir a …"): pasa a Revisar para que
      Gabriel decida si cambia la dirección.
    - Una auto-respuesta nunca tapa una respuesta real (reply_kind queda 'real').
    """
    now = now_utc()
    msg = f"Auto-respuesta de {job['email']} — motivo: {reason}"
    if alt_email:
        msg += f" — email alternativo: {alt_email}"

    with get_session() as session:
        # replied_at se actualiza igual (aparece en "Respuestas recibidas") y se
        # limpia reply_seen_at para que reaparezca como no revisada.
        session.execute(
            text("""
                UPDATE contacts
                SET autoreply_reason = :reason,
                    alternative_email = COALESCE(:alt_email, alternative_email),
                    reply_kind = CASE WHEN reply_kind = 'real' THEN 'real' ELSE 'auto' END,
                    replied_at = :now, reply_seen_at = NULL, updated_at = :now
                WHERE id = :id
            """),
            {"reason": reason, "alt_email": alt_email, "now": now, "id": job["contact_id"]},
        )
        # Si la auto-respuesta cayó en un thread nuevo (threading roto por el
        # auto-responder), guardamos ESE thread_id para que los links a Gmail
        # lleven a la conversación real.
        if reply_thread_id:
            session.execute(
                text("UPDATE email_jobs SET replied_at = :now, thread_id = :thread_id WHERE id = :job_id AND replied_at IS NULL"),
                {"now": now, "thread_id": reply_thread_id, "job_id": job["id"]},
            )
        else:
            session.execute(
                text("UPDATE email_jobs SET replied_at = :now WHERE id = :job_id AND replied_at IS NULL"),
                {"now": now, "job_id": job["id"]},
            )
        if alt_email:
            session.execute(
                text("""
                    UPDATE contacts SET status = 'revisar', next_action = 'revisar', updated_at = :now
                    WHERE id = :id AND COALESCE(reply_kind, '') <> 'real'
                """),
                {"now": now, "id": job["contact_id"]},
            )
            session.execute(
                text("""
                    UPDATE email_jobs SET status = 'cancelled', error_message = :err
                    WHERE contact_id = :id AND status = 'pending'
                """),
                {"err": f"Auto-respuesta con otro mail: {alt_email}"[:500], "id": job["contact_id"]},
            )
        insert_history(
            session,
            event_type="email.autoreply",
            entity_type="contact",
            entity_id=str(job["contact_id"]),
            message=msg,
            metadata_json=json.dumps(
                {"job_id": job["id"], "autoreply_reason": reason, "alternative_email": alt_email},
                ensure_ascii=True,
            ),
        )
    print(f"[engagement] Auto-respuesta: {job['email']} — {reason}" + (f" → {alt_email}" if alt_email else ""))


# ── Qué hacer con cada tipo de rebote ──────────────────────────────────────────
# Permanente: la dirección no existe o rechaza el correo → Sacar automático.
# Temporal (casilla llena, servidor caído): un solo reintento a los 7 días.
# tamano_excedido: el CV pesa demasiado para ese servidor; reintentar no sirve.
PERMANENT_BOUNCES = frozenset({
    "usuario_inexistente", "dominio_invalido", "direccion_invalida",
    "rechazado_politica", "casilla_desactivada", "rebote_email",
})
TEMPORARY_BOUNCES = frozenset({"casilla_llena", "rebote_temporario"})
REVIEW_BOUNCES = frozenset({"tamano_excedido"})
BOUNCE_RETRY_DAYS = 7


def _mark_last_sent_job_bounced(session, contact_id: int, reason: str) -> None:
    """Solo el ÚLTIMO envío rebotó; los anteriores (si hubo) sí llegaron.
    'bounced' = salió y rebotó (no cuenta como fallido ni para el límite)."""
    session.execute(text("""
        UPDATE email_jobs SET status = 'bounced', error_message = :e
        WHERE id = (
            SELECT id FROM email_jobs WHERE contact_id = :id AND status = 'sent'
            ORDER BY sent_at DESC NULLS LAST LIMIT 1
        )
    """), {"e": f"Rebote: {reason}", "id": contact_id})


def _register_bounce(session, contact: dict, reason: str, msg_id: str | None,
                     now: datetime, final_status: str) -> None:
    """Rebote definitivo: 'sacar' (permanente) o 'revisar' (p. ej. CV muy pesado)."""
    next_action = "descartar" if final_status == "sacar" else "revisar"
    discard = "rebote_email"
    session.execute(text("""
        UPDATE contacts
        SET bounced_at = :now, bounce_reason = :reason, last_bounce_message_id = :mid,
            status = :st, next_action = :na,
            discard_reason = COALESCE(:discard, discard_reason),
            updated_at = :now
        WHERE id = :id
    """), {"now": now, "reason": reason, "mid": msg_id, "st": final_status,
           "na": next_action, "discard": discard, "id": contact["id"]})
    _mark_last_sent_job_bounced(session, contact["id"], reason)
    session.execute(text("""
        UPDATE email_jobs SET status = 'cancelled', error_message = :err
        WHERE contact_id = :id AND status = 'pending'
    """), {"err": f"Rebote: {reason}", "id": contact["id"]})
    destino = "pasa a Sacar" if final_status == "sacar" else "pasa a Revisar"
    insert_history(
        session,
        event_type="email.bounced",
        entity_type="contact",
        entity_id=str(contact["id"]),
        message=f"Rebote detectado para {contact['email']} — motivo: {reason} — {destino}",
        metadata_json=json.dumps(
            {"email": contact["email"], "bounce_reason": reason, "final_status": final_status},
            ensure_ascii=True,
        ),
    )
    print(f"[engagement] Rebote: {contact['email']} — {reason} → {final_status}")


def _register_temporary_bounce(session, contact: dict, reason: str, msg_id: str | None,
                               now: datetime) -> None:
    """Primer rebote temporal: no se marca como rebotado; se reintenta UNA vez
    a los 7 días. Si vuelve a rebotar, el segundo aviso lo manda a Sacar."""
    from modules import send_rules
    from modules.crm_service import _first_slot_at_or_after

    session.execute(text("""
        UPDATE contacts SET bounce_reason = :reason, bounce_retry_count = 1,
               last_bounce_message_id = :mid, updated_at = :now
        WHERE id = :id
    """), {"reason": reason, "mid": msg_id, "now": now, "id": contact["id"]})
    _mark_last_sent_job_bounced(session, contact["id"], reason)

    rules = send_rules.load_rules(session)
    retry_at = _first_slot_at_or_after(now + timedelta(days=BOUNCE_RETRY_DAYS), rules)
    pending = session.execute(text("""
        SELECT id FROM email_jobs WHERE contact_id = :id AND status = 'pending'
        ORDER BY scheduled_at ASC LIMIT 1
    """), {"id": contact["id"]}).fetchone()
    if pending:
        session.execute(text("""
            UPDATE email_jobs SET scheduled_at = GREATEST(scheduled_at, :t) WHERE id = :jid
        """), {"t": retry_at, "jid": pending[0]})
    else:
        # El envío que rebotó no cuenta para el límite: el reintento repite ese
        # mismo mail (1.º o recordatorio, según lo que haya llegado antes).
        sends = session.execute(text("""
            SELECT COUNT(*) FROM email_jobs ej JOIN contacts c ON c.id = ej.contact_id
            WHERE ej.contact_id = :id AND ej.status = 'sent'
              AND (c.send_counter_reset_at IS NULL OR ej.sent_at > c.send_counter_reset_at)
        """), {"id": contact["id"]}).scalar() or 0
        session.execute(text("""
            INSERT INTO email_jobs (contact_id, template_id, cv_file_id, frequency_days,
                schedule_id, scheduled_at, status, created_at, is_reminder)
            VALUES (:cid, NULL, NULL, 0,
                (SELECT id FROM delivery_schedules WHERE is_default = 1 LIMIT 1),
                :t, 'pending', :now, :rem)
        """), {"cid": contact["id"], "t": retry_at, "now": now, "rem": int(sends) >= 1})
    insert_history(
        session,
        event_type="email.bounce_retry",
        entity_type="contact",
        entity_id=str(contact["id"]),
        message=(f"Rebote temporal para {contact['email']} — motivo: {reason} — "
                 f"se reintenta una vez el {retry_at.astimezone(_ART_TZ).strftime('%d/%m')}"),
        metadata_json=json.dumps({"email": contact["email"], "bounce_reason": reason},
                                 ensure_ascii=True),
    )
    print(f"[engagement] Rebote temporal: {contact['email']} — {reason} — reintento en 7 días")


# Ventanas y límites conservadores de cuota:
# threads.get cuesta 10 unidades; 40 threads/ciclo = 400 unidades,
# muy por debajo del límite por usuario de la Gmail API.
# 180 días cubre cómodamente toda una búsqueda laboral: un envío fuera de esta
# ventana nunca se vuelve a revisar (queda excluido de la consulta para
# siempre), así que conviene un margen generoso antes que perder respuestas
# tardías a envíos viejos.
REPLY_WINDOW_DAYS = 180
REPLY_RECENT_LIMIT = 40   # envíos más recientes: se revisan SIEMPRE, sin depender del cursor
REPLY_BACKFILL_LIMIT = 40  # backlog viejo: sigue el cursor rotativo, de a poco
REPLY_CURSOR_KEY = "reply_check_cursor"  # system_settings.key: cursor rotativo (JSON {"sent_at": iso, "id": job_id}) o "" para reiniciar el barrido desde lo más reciente
REPLY_SEARCH_MAX_RESULTS = 5  # candidatos a revisar en el fallback por remitente

# Muchas empresas filtran su correo entrante con un gateway de seguridad
# (Trend Micro, Mimecast, Exchange Online Protection, etc.) que reenvía el
# rebote desde una dirección propia en vez de mailer-daemon/postmaster —
# por eso además de mirar el remitente se matchea por el asunto estándar
# de las notificaciones de no-entrega (RFC 3464 y variantes de uso común).
_BOUNCE_SUBJECT_PATTERNS = [
    "undelivered mail returned to sender",
    "delivery status notification",
    "mail delivery failed",
    "message undeliverable",
    "returned mail to sender",
    "non-delivery report",
    "delivery failure",
]
BOUNCE_QUERY = (
    "(from:(mailer-daemon OR postmaster) OR subject:("
    + " OR ".join(f'"{p}"' for p in _BOUNCE_SUBJECT_PATTERNS)
    + ")) newer_than:90d"
)
BOUNCE_BATCH_LIMIT = 25


def _is_bounce_sender(from_val: str, subject: str = "") -> bool:
    """True si el mensaje es un aviso de rebote (mailer-daemon/postmaster o
    gateway corporativo con asunto estándar de no-entrega)."""
    from_val = from_val.lower()
    if "mailer-daemon" in from_val or "postmaster" in from_val:
        return True
    subject_lower = subject.lower()
    return any(p in subject_lower for p in _BOUNCE_SUBJECT_PATTERNS)

# Evita corridas superpuestas (scheduler cada 2h + botón manual + auto-sync al
# abrir el CRM pueden coincidir) y ráfagas de sync por recargas seguidas (F5)
# o varias pestañas abiertas. Estado simple en system_settings (no hace falta
# un lock real de Postgres para una cuenta de Gmail personal de un solo
# usuario): si "running" es true y arrancó hace menos de SYNC_STALE_SECONDS,
# hay una corrida en curso; si la última corrida arrancó hace menos de
# SYNC_MIN_INTERVAL_SECONDS, todavía no toca repetir. SYNC_STALE_SECONDS
# también evita que una corrida que se cortó a mitad de camino (crash, redeploy)
# deje el sistema bloqueado para siempre.
SYNC_STATE_KEY = "engagement_sync_state"
SYNC_MIN_INTERVAL_SECONDS = 60
SYNC_STALE_SECONDS = 600


def _acquire_sync_slot() -> tuple[bool, str]:
    """Best-effort: evita corridas superpuestas y ráfagas de sync. Ver comentario
    junto a SYNC_STATE_KEY. No es un lock atómico de Postgres — para una cuenta
    de Gmail personal de un solo usuario la ventana de carrera (dos requests
    leyendo el estado casi al mismo tiempo) es un riesgo aceptable y ya
    preexistente; esto reduce drásticamente los casos comunes (F5, pestañas
    múltiples, scheduler + botón + auto-sync coincidiendo)."""
    now = now_utc()
    with get_session() as session:
        row = session.execute(
            text("SELECT value FROM system_settings WHERE key = :k"),
            {"k": SYNC_STATE_KEY},
        ).fetchone()
        state = {}
        if row and row[0]:
            try:
                state = json.loads(row[0])
            except (ValueError, TypeError):
                state = {}
        started_at = None
        if state.get("started_at"):
            try:
                started_at = datetime.fromisoformat(state["started_at"])
            except ValueError:
                started_at = None
        if started_at is not None:
            elapsed = (now - started_at).total_seconds()
            if state.get("running") and elapsed < SYNC_STALE_SECONDS:
                return False, "Ya hay una sincronización en curso."
            if elapsed < SYNC_MIN_INTERVAL_SECONDS:
                return False, "Se sincronizó hace muy poco, todavía no toca repetir."
        session.execute(
            text("""
                INSERT INTO system_settings (key, value) VALUES (:k, :v)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """),
            {"k": SYNC_STATE_KEY, "v": json.dumps({"running": True, "started_at": now.isoformat()})},
        )
    return True, ""


def _release_sync_slot() -> None:
    with get_session() as session:
        session.execute(
            text("""
                INSERT INTO system_settings (key, value) VALUES (:k, :v)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """),
            {"k": SYNC_STATE_KEY, "v": json.dumps({"running": False, "started_at": now_utc().isoformat()})},
        )


def sync_replies_and_bounces() -> dict:
    """Job del scheduler (y endpoint manual): busca respuestas y rebotes."""
    from modules import gmail_service

    allowed, skip_reason = _acquire_sync_slot()
    if not allowed:
        return {"ok": True, "skipped": True, "reason": skip_reason, "replies_found": 0, "bounces_found": 0}

    try:
        if not gmail_service.is_authorized():
            return {"ok": False, "reason": "Gmail no autorizado.", "replies_found": 0, "bounces_found": 0}
        if not gmail_service.has_readonly_scope():
            return {
                "ok": False,
                "reason": "El token actual no tiene permiso de lectura. Re-autorizá Gmail desde Envíos.",
                "replies_found": 0,
                "bounces_found": 0,
            }

        try:
            service = gmail_service._build_service()
        except Exception as exc:
            return {"ok": False, "reason": str(exc), "replies_found": 0, "bounces_found": 0}

        my_email = gmail_service.get_profile_email().lower()
        replies, threads_checked = _check_replies(service, my_email)
        bounces = _check_bounces(service)
        reclassified = _backfill_bounce_reasons(service)
        try:
            backfill_derivations(service, my_email)
        except Exception as exc:
            print(f"[engagement] Backfill de derivaciones falló: {exc}")
        print(
            f"[engagement] Sync — threads revisados: {threads_checked}, "
            f"respuestas: {replies}, rebotes: {bounces}, reclasificados: {reclassified}"
        )
        return {
            "ok": True,
            "replies_found": replies,
            "bounces_found": bounces,
            "threads_checked": threads_checked,
        }
    finally:
        _release_sync_slot()


def _find_reply_in_thread(service, my_email: str, thread_id: str) -> dict | None:
    """Busca en el thread conocido (el que abrió nuestro envío) un mensaje que
    no sea nuestro ni un aviso de rebote. Devuelve
    {"id", "headers", "subject", "thread_id"} o None si no hay coincidencia o
    no se pudo leer el thread.
    """
    try:
        thread = service.users().threads().get(
            userId="me", id=thread_id,
            format="metadata",
            metadataHeaders=["From", "Subject", "Auto-Submitted",
                             "X-Autoreply", "X-Autoresponder", "X-Auto-Response-Suppress"],
        ).execute()
    except Exception as exc:
        print(f"[engagement] No se pudo leer thread {thread_id}: {exc}")
        return None

    messages = thread.get("messages", [])
    if len(messages) < 2:
        return None

    for msg in messages:
        raw_headers = msg.get("payload", {}).get("headers", [])
        hmap = {h.get("name", "").lower(): h.get("value", "") for h in raw_headers}
        from_val = hmap.get("from", "").lower()
        if not from_val:
            continue
        if my_email and my_email in from_val:
            continue
        # Los avisos de rebote llegan al mismo thread: NO son respuestas
        # del contacto (de esos se encarga _check_bounces).
        if _is_bounce_sender(from_val, hmap.get("subject", "")):
            continue
        return {"id": msg["id"], "headers": hmap, "subject": hmap.get("subject", ""), "thread_id": thread_id}
    return None


def _find_reply_by_sender_search(service, contact_email: str, sent_at: datetime) -> dict | None:
    """Respaldo para cuando el thread conocido no tiene respuesta.

    Muchos auto-responders corporativos (ATS, Outlook/Exchange "Automatic
    reply: ...") no arman el reply con las cabeceras References/In-Reply-To
    correctas y a veces cambian el Subject — Gmail exige coincidencia de
    threadId + esas cabeceras + Subject para agrupar en el mismo thread
    (https://developers.google.com/gmail/api/guides/threads), así que la
    respuesta termina en un thread nuevo que threads.get(job.thread_id) jamás
    va a encontrar, sin importar cuántas veces se repita el chequeo. Acá se
    busca directamente por remitente + fecha, sin depender del threading.

    Usa epoch en el query (after:epoch, no fecha) porque el operador
    "after:" de Gmail solo filtra por día (medianoche), no por hora exacta —
    con fecha se podría confundir un mensaje de más temprano ese mismo día
    con una respuesta. Igual se valida internalDate por las dudas.

    Trade-off aceptado: al no exigir coincidencia de asunto/thread, un email
    no relacionado que el contacto mande a esta casilla dentro de la ventana
    (poco probable tratándose de casillas de RRHH/reclutamiento) podría
    marcarse como respuesta. El impacto de un falso positivo es bajo: si se
    clasifica como "respuesta real" no cancela envíos pendientes (solo
    aparece en "Respuestas recibidas", visible y corregible a mano); si se
    clasifica como auto-respuesta sí cancela la cola para ese contacto —
    revisar el caso concreto si esto llegara a pasar.
    """
    epoch = int(sent_at.timestamp())
    query = f"from:{contact_email} after:{epoch} -in:chats -in:sent"
    try:
        listing = service.users().messages().list(
            userId="me", q=query, maxResults=REPLY_SEARCH_MAX_RESULTS
        ).execute()
    except Exception as exc:
        print(f"[engagement] Búsqueda por remitente falló para {contact_email}: {exc}")
        return None

    for item in listing.get("messages", []):
        try:
            msg = service.users().messages().get(
                userId="me", id=item["id"], format="metadata",
                metadataHeaders=["From", "Subject", "Auto-Submitted",
                                 "X-Autoreply", "X-Autoresponder", "X-Auto-Response-Suppress"],
            ).execute()
        except Exception as exc:
            print(f"[engagement] No se pudo leer mensaje {item.get('id')}: {exc}")
            continue

        try:
            internal_ms = int(msg.get("internalDate", "0"))
        except (TypeError, ValueError):
            internal_ms = 0
        # internal_ms <= 0 cubre tanto "0" (Gmail no mandó internalDate) como
        # un valor no parseable: sin fecha confiable no podemos confirmar que
        # es posterior al envío, así que se descarta el candidato en vez de
        # aceptarlo a ciegas.
        if internal_ms <= 0 or internal_ms / 1000 <= epoch:
            continue  # sin fecha confiable, o llegó antes de que mandáramos el email

        raw_headers = msg.get("payload", {}).get("headers", [])
        hmap = {h.get("name", "").lower(): h.get("value", "") for h in raw_headers}
        from_val = hmap.get("from", "").lower()
        if _is_bounce_sender(from_val, hmap.get("subject", "")):
            continue
        return {
            "id": item["id"], "headers": hmap, "subject": hmap.get("subject", ""),
            "thread_id": msg.get("threadId", ""),
        }
    return None


def _resolve_reply_thread_id(reply: dict, job: dict) -> str:
    """Thread a persistir en email_jobs.thread_id.

    Si la respuesta cayó en un thread nuevo (auto-responder que rompió el
    threading), guardamos ESE thread_id para que "Abrir en Gmail" en el
    frontend lleve a la conversación real y no solo a nuestro envío
    original. Si por algún motivo no vino thread_id en la respuesta
    (no debería pasar), mantenemos el thread_id original del job.
    """
    return reply.get("thread_id") or job["thread_id"]


# ── Derivaciones: "postulate en el portal" / "mandá el CV a otra casilla" ──────
# Detección con reglas fijas (modules/reply_derivation.py), sin IA.

# v1 (solo el último hilo con respuesta) se revisó y aplicó a mano el 2026-12-01.
# v2 revisa TODOS los hilos de cada contacto que respondió (caso Secco: la
# derivación estaba en un hilo anterior de la cola vieja).
DERIVATION_BACKFILL_KEY = "derivations_backfill_v2"  # system_settings: ya se revisaron las respuestas viejas
DERIVATION_BACKFILL_DAYS = 180
DERIVATION_BACKFILL_MAX_THREADS = 20  # por contacto, los más recientes
# Modo prueba de la revisión de respuestas viejas: mientras
# system_settings.derivations_backfill_v2_apply no sea '1', NO escribe en
# contactos: guarda en derivations_backfill_preview la lista de lo que cambiaría.
DERIVATION_BACKFILL_APPLY_KEY = "derivations_backfill_v2_apply"
DERIVATION_PREVIEW_KEY = "derivations_backfill_preview"
# Regla "la empresa ya respondió" en el barrido de la cola: activa con '1'.
DERIVATION_APPLY_KEY = "derivations_apply"


def _setting_is_on(session, key: str) -> bool:
    row = session.execute(text("SELECT value FROM system_settings WHERE key = :k"),
                          {"k": key}).fetchone()
    return bool(row) and (row[0] or "").strip() == "1"


def derivations_apply_enabled(session) -> bool:
    """¿Está activa la regla 'la empresa ya respondió' en el barrido de la cola?"""
    return _setting_is_on(session, DERIVATION_APPLY_KEY)


def _first_reply_in_thread(thread: dict, my_email: str) -> tuple[str, str, bool] | None:
    """(cuerpo, remitente, ya_contestó_Gabriel_después) de la primera
    respuesta de la empresa en el hilo, o None si no hay respuesta."""
    reply_seen = False
    body, sender, done = "", "", False
    for msg in thread.get("messages", []):
        hmap = {h.get("name", "").lower(): h.get("value", "")
                for h in msg.get("payload", {}).get("headers", [])}
        from_val = hmap.get("from", "").lower()
        mine = bool(my_email) and my_email in from_val
        if reply_seen and mine:
            done = True
            break
        if reply_seen or mine or _is_bounce_sender(from_val, hmap.get("subject", "")):
            continue
        parts = _find_mime_parts(msg.get("payload", {}), "text/plain")
        body = (" ".join(_decode_part_data(p.get("body", {}).get("data", "")) for p in parts)
                or msg.get("snippet", ""))
        sender = _sender_address(from_val)
        reply_seen = True
    return (body, sender, done) if reply_seen else None


def _plan_derivation(session, contact_id: int, deriv, already_done: bool) -> dict:
    """Qué pasaría con esta derivación, sin escribir nada."""
    plan = {"task_status": "hecha" if already_done else "pendiente",
            "other_id": None, "other_sends": 0}
    if deriv.kind == "email" and not already_done:
        other = session.execute(text("""
            SELECT c.id,
                   (SELECT COUNT(*) FROM email_jobs ej
                    WHERE ej.contact_id = c.id AND ej.status IN ('sent', 'bounced')) AS sends
            FROM contacts c WHERE lower(c.email) = :e AND c.id <> :cid
            ORDER BY sends DESC LIMIT 1
        """), {"e": deriv.target.lower(), "cid": contact_id}).fetchone()
        if other and int(other[1] or 0) > 0:
            plan.update(task_status="ya_contactada", other_id=other[0], other_sends=int(other[1]))
    return plan


def _message_body(service, msg_id: str) -> str:
    full = service.users().messages().get(userId="me", id=msg_id, format="full").execute()
    parts = _find_mime_parts(full.get("payload", {}), "text/plain")
    body = " ".join(_decode_part_data(p.get("body", {}).get("data", "")) for p in parts)
    return body or full.get("snippet", "")


def _sender_address(from_header: str) -> str:
    m = EMAIL_RE.search(from_header or "")
    return m.group(0).lower() if m else ""


def _mark_contact_jobs_replied(session, contact_id: int, at) -> None:
    """Todos los envíos del contacto quedan como respondidos: así el chequeo de
    respuestas no vuelve a leer el mismo hilo desde otro envío."""
    session.execute(text("""
        UPDATE email_jobs SET replied_at = :at
        WHERE contact_id = :id AND status IN ('sent', 'bounced') AND replied_at IS NULL
    """), {"at": at, "id": contact_id})


def _store_derivation(job: dict, deriv, reply_thread_id: str | None, *,
                      replied_at: datetime | None = None, already_done: bool = False,
                      update_status: bool = True) -> str:
    """Guarda una derivación y devuelve el estado de la tarea.

    - Portal → tarea "Postularse en <link>" (status 'portal').
    - Otra casilla → tarea "Escribir a <casilla>" (status 'revisar'), salvo que
      esa casilla ya esté en el CRM y haya recibido mails: entonces NO hay
      tarea, queda "ya contactada, no insistir" (caso TETRA).
    - reply_kind = 'derivacion': no cuenta como respuesta real en las métricas.
    - already_done (revisión de respuestas viejas): Gabriel ya contestó en ese
      hilo después de la derivación → la tarea queda hecha.
    - update_status=False (respuestas viejas): no toca status/next_action, que
      el usuario pudo haber cambiado a mano.
    """
    at = replied_at or now_utc()
    target = deriv.target
    note = None
    with get_session() as session:
        # La misma derivación ya estaba guardada: un contacto con varios mails
        # enviados la volvía a encontrar desde otro envío en la corrida
        # siguiente (Tecpetrol 26/12 y 27/12: dos veces en el historial y la
        # tarea reiniciada). Solo se marcan sus envíos como respondidos.
        prev = session.execute(text("""
            SELECT derivation_kind, derivation_target, derivation_status FROM contacts WHERE id = :id
        """), {"id": job["contact_id"]}).fetchone()
        if prev and prev[0] == deriv.kind and (prev[1] or "") == (target or ""):
            _mark_contact_jobs_replied(session, job["contact_id"], at)
            print(f"[engagement] Derivación de {job['email']} ya registrada: no se repite")
            return prev[2] or "pendiente"
        plan = _plan_derivation(session, job["contact_id"], deriv, already_done)
        task_status = plan["task_status"]
        if task_status == "ya_contactada":
            other_id, n = plan["other_id"], plan["other_sends"]
            note = (f"Derivó a {target}, que ya había recibido {n} mail(s): "
                    "ya contactada, no insistir.")
            session.execute(text("""
                UPDATE contacts
                SET notes = concat_ws(E'\n', NULLIF(notes, ''), CAST(:note AS TEXT)),
                    next_action = CASE WHEN next_action IN ('enviar', 'seguir')
                                       THEN 'revisar_manual' ELSE next_action END,
                    updated_at = :now
                WHERE id = :id
            """), {"note": f"Ya contactada ({n} mails): no insistir.", "now": now_utc(), "id": other_id})
            session.execute(text("""
                UPDATE email_jobs SET status = 'cancelled', error_message = 'Ya contactada: no insistir'
                WHERE contact_id = :id AND status = 'pending'
            """), {"id": other_id})

        if deriv.kind == "portal":
            st, na = "portal", "portal"
        elif task_status == "ya_contactada":
            st, na = "sacar", "revisar_manual"
        else:
            st, na = "revisar", "revisar"
        # La tarea es para ahora: el seguimiento pasa al día de la derivación
        # (si no, quedaba una fecha vieja vencida, ej. 2/12).
        status_sql = ("status = :st, next_action = :na, "
                      "follow_up_date = CAST((CAST(:at AS TIMESTAMPTZ) AT TIME ZONE 'America/Argentina/Buenos_Aires') AS DATE),"
                      if update_status else "")
        session.execute(text(f"""
            UPDATE contacts
            SET reply_kind = 'derivacion', replied_at = :at, reply_seen_at = NULL,
                derivation_kind = :kind, derivation_target = :target,
                derivation_status = :tstatus, derivation_at = :at,
                alternative_email = CASE WHEN :kind = 'email' THEN :target ELSE alternative_email END,
                portal_url = CASE WHEN :kind = 'portal' THEN :target ELSE portal_url END,
                portal_status = CASE WHEN :kind = 'portal'
                                     THEN CASE WHEN :tstatus = 'hecha' THEN 'aplicado' ELSE 'pendiente' END
                                     ELSE portal_status END,
                notes = CASE WHEN CAST(:note AS TEXT) IS NULL THEN notes
                             ELSE concat_ws(E'\n', NULLIF(notes, ''), CAST(:note AS TEXT)) END,
                {status_sql}
                updated_at = :now
            WHERE id = :id
        """), {"at": at, "kind": deriv.kind, "target": target, "tstatus": task_status,
               "note": note, "st": st, "na": na, "now": now_utc(), "id": job["contact_id"]})
        session.execute(text("""
            UPDATE email_jobs SET replied_at = COALESCE(replied_at, :at),
                   thread_id = COALESCE(CAST(:thread_id AS TEXT), thread_id)
            WHERE id = :id
        """), {"at": at, "thread_id": reply_thread_id, "id": job["id"]})
        _mark_contact_jobs_replied(session, job["contact_id"], at)
        session.execute(text("""
            UPDATE email_jobs SET status = 'cancelled', error_message = 'Derivó'
            WHERE contact_id = :id AND status = 'pending'
        """), {"id": job["contact_id"]})
        que = ("al portal " if deriv.kind == "portal" else "a la casilla ") + target
        insert_history(
            session, event_type="email.derivation", entity_type="contact",
            entity_id=str(job["contact_id"]),
            message=f"{job['email']} derivó {que} — tarea: {task_status}",
            metadata_json=json.dumps({"job_id": job["id"], "kind": deriv.kind, "target": target,
                                      "task_status": task_status}, ensure_ascii=True),
        )
    print(f"[engagement] Derivación: {job['email']} → {deriv.kind} {target} ({task_status})")
    return task_status


def _review_company_after_reply() -> None:
    """La empresa respondió: frena ya mismo a sus otras casillas en cola."""
    try:
        from modules.crm_service import review_contacts_of_blocked_companies
        review_contacts_of_blocked_companies()
    except Exception as exc:
        print(f"[engagement] No se pudo frenar a la empresa tras la respuesta: {exc}")


def backfill_derivations(service, my_email: str) -> int:
    """Una sola vez: revisa las respuestas ya registradas (reales y automáticas
    de los últimos DERIVATION_BACKFILL_DAYS días) buscando derivaciones, en
    TODOS los hilos de cada contacto (hasta DERIVATION_BACKFILL_MAX_THREADS,
    del más nuevo al más viejo; gana la primera derivación encontrada).
    En modo prueba solo deja la lista en DERIVATION_PREVIEW_KEY."""
    from modules.reply_derivation import detect_derivation

    with get_session() as session:
        if session.execute(text("SELECT 1 FROM system_settings WHERE key = :k"),
                           {"k": DERIVATION_BACKFILL_KEY}).fetchone():
            return 0
        apply = _setting_is_on(session, DERIVATION_BACKFILL_APPLY_KEY)
        contacts = session.execute(text("""
            SELECT c.id, c.email, c.replied_at FROM contacts c
            WHERE c.reply_kind IN ('real', 'auto') AND c.derivation_kind IS NULL
              AND c.replied_at >= :since
            ORDER BY c.id
        """), {"since": now_utc() - timedelta(days=DERIVATION_BACKFILL_DAYS)}).fetchall()
        threads_by_contact: dict[int, list[tuple[int, str]]] = {}
        for cid, _, _ in contacts:
            threads_by_contact[cid] = [(r[0], r[1]) for r in session.execute(text("""
                SELECT id, thread_id FROM (
                    SELECT DISTINCT ON (thread_id) id, thread_id, sent_at FROM email_jobs
                    WHERE contact_id = :cid AND status IN ('sent', 'bounced')
                      AND thread_id IS NOT NULL AND thread_id <> ''
                    ORDER BY thread_id, sent_at DESC NULLS LAST
                ) t ORDER BY sent_at DESC NULLS LAST
            """), {"cid": cid}).fetchall()][:DERIVATION_BACKFILL_MAX_THREADS]

    found = 0
    threads_read = 0
    preview: list[dict] = []
    for cid, email, replied_at in contacts:
        for job_id, thread_id in threads_by_contact.get(cid, []):
            try:
                thread = service.users().threads().get(userId="me", id=thread_id, format="full").execute()
            except Exception as exc:
                print(f"[engagement] Backfill derivaciones: no se pudo leer {thread_id}: {exc}")
                continue
            threads_read += 1
            reply = _first_reply_in_thread(thread, my_email)
            if reply is None:
                continue
            body, sender, done = reply
            deriv = detect_derivation(body, sender_email=sender, contact_email=email, own_email=my_email)
            if not deriv:
                continue
            job = {"id": job_id, "contact_id": cid, "thread_id": thread_id, "email": email}
            if apply:
                _store_derivation(job, deriv, None, replied_at=replied_at, already_done=done,
                                  update_status=False)
            else:
                with get_session() as session:
                    plan = _plan_derivation(session, cid, deriv, done)
                preview.append({"contact_id": cid, "email": email, "thread_id": thread_id,
                                "replied_at": replied_at.isoformat() if replied_at else None,
                                "kind": deriv.kind, "target": deriv.target,
                                "task_status": plan["task_status"],
                                "other_contact_id": plan["other_id"], "other_sends": plan["other_sends"]})
            found += 1
            break  # una derivación por contacto alcanza

    with get_session() as session:
        if not apply:
            session.execute(text("""
                INSERT INTO system_settings (key, value) VALUES (:k, :v)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """), {"k": DERIVATION_PREVIEW_KEY,
                   "v": json.dumps({"at": now_utc().isoformat(), "version": DERIVATION_BACKFILL_KEY,
                                    "contactos": len(contacts), "hilos": threads_read,
                                    "items": preview}, ensure_ascii=False)})
            print(f"[engagement] Backfill derivaciones (MODO PRUEBA): {found} en {len(contacts)} "
                  f"contactos / {threads_read} hilos — no se escribió nada")
            return 0
        session.execute(text("""
            INSERT INTO system_settings (key, value) VALUES (:k, :v)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
        """), {"k": DERIVATION_BACKFILL_KEY, "v": json.dumps({"at": now_utc().isoformat(), "found": found})})
    if found:
        _review_company_after_reply()
    print(f"[engagement] Backfill derivaciones: {found} en {len(contacts)} contactos / {threads_read} hilos")
    return found


def _check_replies(service, my_email: str) -> tuple[int, int]:
    """Revisa los threads de jobs enviados sin respuesta registrada.

    Distingue entre respuesta real y auto-respuesta (vacaciones, enfermedad,
    maternidad, etc.). Las auto-respuestas actualizan autoreply_reason y
    alternative_email en el contacto sin marcarlo como seguimiento respondido.

    Dos pasadas por corrida:
    1. Prioridad — los REPLY_RECENT_LIMIT envíos sin respuesta más recientes
       se revisan SIEMPRE, sin depender del cursor. Así una respuesta nueva
       se detecta en la próxima corrida del scheduler (cada 2hs), sin importar
       cuánto backlog viejo quede por barrer.
    2. Backfill rotativo — el resto del historial (más allá de los recientes)
       se va completando de a poco con un cursor keyset (sent_at, id) del
       envío más viejo visto en la última corrida; cada corrida sigue
       barriendo hacia atrás en el tiempo desde ahí. Se usa (sent_at, id) en
       vez de solo sent_at para no perder jobs empatados en el mismo segundo
       justo en el borde de una tanda (el id, autoincremental, desempata de
       forma estable). Al llegar al fondo de la ventana de REPLY_WINDOW_DAYS
       días (tanda incompleta), el cursor se reinicia para volver a arrancar
       desde lo más reciente — así el backlog completo rota con el tiempo en
       vez de quedar siempre atascado en el mismo lote.

    Antes había una sola pasada con cursor rotativo: mientras el cursor
    estaba a mitad de un barrido del backlog viejo, cualquier envío nuevo
    (con sent_at más reciente que la posición del cursor) quedaba excluido
    de la consulta hasta que el barrido completo terminara y el cursor
    reiniciara — lo que podía tardar varios días si el volumen de envíos
    superaba el ritmo de revisión. Eso hacía que respuestas a envíos
    recientes (bien dentro de la ventana de 30 días) no se detectaran.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=REPLY_WINDOW_DAYS)
    with get_session() as session:
        recent_rows = session.execute(
            text("""
                SELECT ej.id, ej.contact_id, ej.thread_id, c.email, ej.sent_at
                FROM email_jobs ej
                JOIN contacts c ON ej.contact_id = c.id
                WHERE ej.status = 'sent'
                  AND ej.thread_id IS NOT NULL AND ej.thread_id != ''
                  AND ej.replied_at IS NULL
                  AND ej.sent_at >= :cutoff
                ORDER BY ej.sent_at DESC, ej.id DESC
                LIMIT :limit
            """),
            {"cutoff": cutoff, "limit": REPLY_RECENT_LIMIT},
        ).fetchall()
        recent_jobs = [row_to_dict(r) for r in recent_rows]
        recent_ids = [j["id"] for j in recent_jobs]

        cursor_row = session.execute(
            text("SELECT value FROM system_settings WHERE key = :k"),
            {"k": REPLY_CURSOR_KEY},
        ).fetchone()
        cursor = None
        if cursor_row and cursor_row[0]:
            try:
                raw = json.loads(cursor_row[0])
                cursor = (datetime.fromisoformat(raw["sent_at"]), int(raw["id"]))
            except (ValueError, TypeError, KeyError):
                cursor = None  # valor corrupto: arrancamos de nuevo desde lo más reciente

        sql = """
            SELECT ej.id, ej.contact_id, ej.thread_id, c.email, ej.sent_at
            FROM email_jobs ej
            JOIN contacts c ON ej.contact_id = c.id
            WHERE ej.status = 'sent'
              AND ej.thread_id IS NOT NULL AND ej.thread_id != ''
              AND ej.replied_at IS NULL
              AND ej.sent_at >= :cutoff
        """
        params: dict = {"cutoff": cutoff, "limit": REPLY_BACKFILL_LIMIT}
        if cursor is not None:
            sql += " AND (ej.sent_at, ej.id) < (:cursor_sent_at, :cursor_id)"
            params["cursor_sent_at"] = cursor[0]
            params["cursor_id"] = cursor[1]
        if recent_ids:
            # Evita revisar dos veces lo que ya cubrió la pasada de "recientes".
            sql += " AND ej.id NOT IN :recent_ids"
            params["recent_ids"] = recent_ids
        sql += " ORDER BY ej.sent_at DESC, ej.id DESC LIMIT :limit"

        stmt = text(sql)
        if recent_ids:
            stmt = stmt.bindparams(bindparam("recent_ids", expanding=True))
        backfill_rows = session.execute(stmt, params).fetchall()
        backfill_jobs = [row_to_dict(r) for r in backfill_rows]

        # Tanda completa (== LIMIT filas): puede haber más envíos viejos por
        # revisar, guardamos (sent_at, id) de la última fila de esta tanda
        # (la más vieja, porque el ORDER BY es DESC) como próximo punto de
        # partida. Tanda incompleta: llegamos al fondo de la ventana de
        # REPLY_WINDOW_DAYS días — reiniciamos el cursor para que la próxima
        # corrida vuelva a arrancar desde lo más reciente (barrido circular).
        if len(backfill_jobs) == REPLY_BACKFILL_LIMIT:
            last = backfill_jobs[-1]
            next_cursor = json.dumps({"sent_at": last["sent_at"].isoformat(), "id": last["id"]})
        else:
            next_cursor = ""
        session.execute(
            text("""
                INSERT INTO system_settings (key, value) VALUES (:k, :v)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """),
            {"k": REPLY_CURSOR_KEY, "v": next_cursor},
        )

        jobs = recent_jobs + backfill_jobs

    found = 0
    checked = 0
    for job in jobs:
        reply = _find_reply_in_thread(service, my_email, job["thread_id"])
        checked += 1
        if reply is None:
            # El thread conocido no tiene respuesta: puede que el auto-responder
            # del contacto haya roto el threading de Gmail (ver docstring de
            # _find_reply_by_sender_search). Buscamos por remitente como respaldo.
            reply = _find_reply_by_sender_search(service, job["email"], job["sent_at"])
        if reply is None:
            continue

        reply_msg_id = reply["id"]
        reply_header_map = reply["headers"]
        reply_subject = reply["subject"]
        reply_thread_id = _resolve_reply_thread_id(reply, job)

        # ¿Nos manda a un portal o a otra casilla? Eso es una tarea, no una
        # respuesta real (vale tanto para personas como para automáticas).
        try:
            from modules.reply_derivation import detect_derivation
            deriv = detect_derivation(
                _message_body(service, reply_msg_id),
                sender_email=_sender_address(reply_header_map.get("from", "")),
                contact_email=job["email"], own_email=my_email,
            )
        except Exception as exc:
            print(f"[engagement] No se pudo revisar derivación en {reply_msg_id}: {exc}")
            deriv = None
        if deriv:
            _store_derivation(job, deriv, reply_thread_id)
            _review_company_after_reply()
            found += 1
            continue

        # Detectar auto-respuesta por headers y asunto (sin consumir cuota extra)
        auto_submitted = reply_header_map.get("auto-submitted", "").lower()
        has_autoreply_header = (
            (auto_submitted and auto_submitted != "no")
            or bool(reply_header_map.get("x-autoreply"))
            or bool(reply_header_map.get("x-autoresponder"))
            or bool(reply_header_map.get("x-auto-response-suppress"))
        )
        subject_signals_autoreply = any(
            kw in reply_subject.lower() for kw in _AUTOREPLY_SUBJECT_KEYWORDS
        )

        if has_autoreply_header or subject_signals_autoreply:
            # Fetch completo del cuerpo para clasificar motivo y extraer email alternativo
            try:
                full_msg = service.users().messages().get(
                    userId="me", id=reply_msg_id, format="full"
                ).execute()
                body_parts = _find_mime_parts(full_msg.get("payload", {}), "text/plain")
                body_text = " ".join(
                    _decode_part_data(p.get("body", {}).get("data", "")) for p in body_parts
                )
                snippet = full_msg.get("snippet", "")
                if _is_autoreply_message(reply_header_map, reply_subject, snippet):
                    combined = f"{reply_subject} {body_text} {snippet}"
                    reason = _classify_autoreply_reason(combined)
                    alt_email = _extract_alternative_email(body_text, job["email"])
                    _store_autoreply_detection(job, reason, alt_email, reply_thread_id)
                    found += 1
                    continue
            except Exception as exc:
                print(f"[engagement] Error procesando auto-respuesta {reply_msg_id}: {exc}")
                # Si falla el fetch, cae al registro como respuesta normal

        # Respuesta real
        now = now_utc()
        with get_session() as session:
            session.execute(
                text("UPDATE email_jobs SET replied_at = :now, thread_id = :thread_id WHERE id = :id"),
                {"now": now, "thread_id": reply_thread_id, "id": job["id"]},
            )
            # Sin el guard "replied_at IS NULL": la cola circular vuelve a
            # contactar a la misma empresa en cada vuelta, y si ya habia una
            # respuesta anterior marcada como vista (reply_seen_at), una
            # respuesta nueva quedaba invisible para siempre (el contacto
            # nunca volvia a aparecer en "Respuestas recibidas"). Ahora se
            # actualiza replied_at a la respuesta mas reciente y se limpia
            # reply_seen_at para que reaparezca como no revisada.
            session.execute(
                text("""
                    UPDATE contacts SET replied_at = :now, reply_seen_at = NULL,
                        reply_kind = 'real', updated_at = :now
                    WHERE id = :id
                """),
                {"now": now, "id": job["contact_id"]},
            )
            # Contestó de verdad: no se le escribe más. Sale de la cola y queda
            # en Seguimiento para que Gabriel le responda a mano.
            session.execute(
                text("""
                    UPDATE contacts SET status = 'seguimiento', next_action = 'revisar'
                    WHERE id = :id AND next_action IN ('enviar', 'seguir')
                """),
                {"id": job["contact_id"]},
            )
            session.execute(
                text("""
                    UPDATE email_jobs SET status = 'cancelled', error_message = 'Respondió'
                    WHERE contact_id = :id AND status = 'pending'
                """),
                {"id": job["contact_id"]},
            )
            insert_history(
                session,
                event_type="email.replied",
                entity_type="contact",
                entity_id=str(job["contact_id"]),
                message=f"Respuesta detectada de {job['email']}",
                metadata_json=json.dumps(
                    {"job_id": job["id"], "thread_id": reply_thread_id},
                    ensure_ascii=True,
                ),
            )
        found += 1
        _review_company_after_reply()
        print(f"[engagement] Respuesta detectada: {job['email']} (job {job['id']})")
    return found, checked


def _check_bounces(service) -> int:
    """Busca avisos de rebote (mailer-daemon/postmaster o gateways
    corporativos como Trend Micro) y marca contactos rebotados.

    Cambio respecto a la versión anterior: usa format='full' (mismo costo de
    quota que 'metadata': 5 unidades/llamada según la Gmail API) para obtener
    el cuerpo MIME completo y así clasificar el motivo del rebote via RFC 3464
    DSN o heurística de texto.

    Construye un dict {email_lower: reason} en vez de un set, para asociar
    cada dirección con el motivo específico de su bounce message.

    Idempotente: sólo actúa sobre contactos con bounced_at IS NULL.

    Referencias:
    - Gmail API quota: https://developers.google.com/gmail/api/reference/quota
    - RFC 3464 (DSN): https://www.rfc-editor.org/rfc/rfc3464
    """
    try:
        listing = service.users().messages().list(
            userId="me", q=BOUNCE_QUERY, maxResults=BOUNCE_BATCH_LIMIT
        ).execute()
    except Exception as exc:
        print(f"[engagement] No se pudieron listar rebotes: {exc}")
        return 0

    # Dict email_lower → (reason, id del aviso). Si hay dos avisos para el mismo
    # email, gana el último. El id evita procesar dos veces el mismo aviso
    # (los avisos viejos siguen apareciendo en cada sincronización).
    candidates: dict[str, tuple[str, str | None]] = {}

    for item in listing.get("messages", []):
        try:
            msg = service.users().messages().get(
                userId="me", id=item["id"],
                format="full",
            ).execute()
        except Exception as exc:
            print(f"[engagement] No se pudo leer aviso {item.get('id')}: {exc}")
            continue

        payload = msg.get("payload", {})
        headers = payload.get("headers", [])

        # Extraer emails candidatos: primero X-Failed-Recipients (más preciso),
        # luego snippet del mensaje (fallback).
        failed_header = next(
            (h.get("value", "") for h in headers
             if h.get("name", "").lower() == "x-failed-recipients"),
            "",
        )
        text_sources = f"{failed_header} {msg.get('snippet', '')}"
        emails_in_msg = [e.lower() for e in EMAIL_RE.findall(text_sources)]

        if not emails_in_msg:
            continue

        # Clasificar el motivo usando el payload completo
        reason = _parse_bounce_reason(payload)

        for email in emails_in_msg:
            candidates[email] = (reason, msg.get("id") or item.get("id"))

    if not candidates:
        return 0

    now = now_utc()
    bounced = 0
    emails_sorted = sorted(candidates.keys())

    with get_session() as session:
        # ── Caso 1: nuevos rebotes (bounced_at IS NULL) ──
        new_rows = session.execute(
            text("""
                SELECT id, email, bounce_retry_count, last_bounce_message_id
                FROM contacts
                WHERE lower(email) IN :emails AND bounced_at IS NULL
            """).bindparams(bindparam("emails", expanding=True)),
            {"emails": emails_sorted},
        ).fetchall()

        for row in new_rows:
            contact = row_to_dict(row)
            reason, msg_id = candidates.get(contact["email"].lower(), ("rebote_email", None))
            if msg_id and msg_id == contact.get("last_bounce_message_id"):
                continue  # este aviso ya se procesó en una sincronización anterior
            retries = int(contact.get("bounce_retry_count") or 0)
            if reason in TEMPORARY_BOUNCES and retries == 0:
                _register_temporary_bounce(session, contact, reason, msg_id, now)
            elif reason in REVIEW_BOUNCES:
                _register_bounce(session, contact, reason, msg_id, now, final_status="revisar")
            else:
                _register_bounce(session, contact, reason, msg_id, now, final_status="sacar")
            bounced += 1

        # ── Caso 2: rebotes ya registrados sin razón específica ──
        # Cubre: bounce_reason IS NULL (anteriores a la feature) y
        # bounce_reason = 'rebote_email' (clasificados con el fallback genérico
        # antes del fix del parser). Solo se actualiza bounce_reason.
        stale_rows = session.execute(
            text("""
                SELECT id, email FROM contacts
                WHERE lower(email) IN :emails
                  AND bounced_at IS NOT NULL
                  AND (bounce_reason IS NULL OR bounce_reason = 'rebote_email')
            """).bindparams(bindparam("emails", expanding=True)),
            {"emails": emails_sorted},
        ).fetchall()

        for row in stale_rows:
            contact = row_to_dict(row)
            reason = candidates.get(contact["email"].lower(), ("rebote_email", None))[0]
            session.execute(
                text("UPDATE contacts SET bounce_reason = :reason WHERE id = :id"),
                {"reason": reason, "id": contact["id"]},
            )
            print(f"[engagement] Razón actualizada: {contact['email']} — {reason}")

    return bounced


def _backfill_bounce_reasons(service) -> int:
    """Busca en Gmail el bounce email específico de cada contacto sin clasificar.

    A diferencia de _check_bounces (que toma los 25 más recientes), este
    método busca por dirección de email individual, garantizando que contactos
    con bounces antiguos también se reclasifiquen.

    Procesa hasta 20 contactos por Sync para no exceder cuota de Gmail API.
    Cada iteración usa ~6 unidades (1 list + 5 get); 20 × 6 = 120 unidades.
    """
    import time

    with get_session() as session:
        rows = session.execute(
            text("""
                SELECT id, email FROM contacts
                WHERE bounced_at IS NOT NULL
                  AND (bounce_reason IS NULL OR bounce_reason = 'rebote_email')
                ORDER BY bounced_at DESC
                LIMIT 20
            """)
        ).fetchall()

    if not rows:
        return 0

    updated = 0
    for row in rows:
        contact = row_to_dict(row)
        email = contact["email"]
        try:
            listing = service.users().messages().list(
                userId="me",
                q=f"{BOUNCE_QUERY} {email}",
                maxResults=1,
            ).execute()
            msgs = listing.get("messages", [])
            if not msgs:
                continue
            msg = service.users().messages().get(
                userId="me", id=msgs[0]["id"], format="full"
            ).execute()
            reason = _parse_bounce_reason(msg.get("payload", {}))
            if reason == "rebote_email":
                continue  # sin mejora, mantener para el próximo intento
            with get_session() as session:
                session.execute(
                    text("UPDATE contacts SET bounce_reason = :reason WHERE id = :id"),
                    {"reason": reason, "id": contact["id"]},
                )
            updated += 1
            print(f"[engagement] Razón actualizada (backfill): {email} — {reason}")
            time.sleep(0.3)  # evitar rate limiting de la API
        except Exception as exc:
            print(f"[engagement] Error en backfill para {email}: {exc}")

    return updated


REMINDER_LIST_MAX = 30
_REMINDER_ACTION_TEXT = {"seguir": "seguimiento", "portal": "postular en el portal", "enviar": "enviar mail"}


def reminder_text(due: list[dict], total: int, today) -> tuple[str, str]:
    """Asunto y cuerpo del recordatorio (función pura, para los tests).
    total = todos los vencidos; due = los primeros REMINDER_LIST_MAX."""
    lines = [
        f"- {c.get('company') or c.get('name') or c.get('email')} ({c.get('email')}) — "
        f"{_REMINDER_ACTION_TEXT.get(c.get('next_action'), c.get('next_action'))} — vencía {c.get('follow_up_date')}"
        for c in due
    ]
    more = total - len(due)
    body = (
        f"Tenés {total} seguimiento(s) vencido(s) o para hoy en el CRM:\n\n"
        + "\n".join(lines)
        + (f"\n… y {more} más (se ven todos en Operaciones)." if more > 0 else "")
        + "\n\nEntrá a la bandeja de Operaciones para resolverlos."
    )
    return f"CRM: {total} seguimiento(s) pendiente(s) — {today.isoformat()}", body


def send_daily_reminder() -> dict:
    """Envía a la propia casilla un resumen de seguimientos vencidos o del día."""
    from modules import gmail_service

    # Domingo (weekday 6) = no se manda recordatorio, igual que los envíos masivos
    if datetime.now(_ART_TZ).weekday() == 6:
        return {"sent": False, "reason": "Domingo — recordatorio suspendido."}

    if not gmail_service.is_authorized():
        return {"sent": False, "reason": "Gmail no autorizado."}

    today = datetime.now(_ART_TZ).date()  # el día de Argentina, no el de UTC
    with get_session() as session:
        # Evitar duplicados si el proceso se reinicia el mismo día
        last = session.execute(
            text("SELECT value FROM system_settings WHERE key = 'last_reminder_date'")
        ).fetchone()
        if last and last[0] == today.isoformat():
            return {"sent": False, "reason": "Recordatorio de hoy ya enviado."}

        # 'descartar' NO es un seguimiento (antes aparecían 76 viejos y el mail
        # siempre decía 30: era el tope de la lista, no el total).
        where = """
            WHERE next_action IN ('enviar', 'seguir', 'portal')
              AND COALESCE(lower(status), '') <> 'sacar'
              AND follow_up_date IS NOT NULL
              AND follow_up_date <= :today
        """
        total = session.execute(text(f"SELECT count(*) FROM contacts {where}"), {"today": today}).scalar() or 0
        rows = session.execute(
            text(f"""
                SELECT name, email, company, next_action, follow_up_date
                FROM contacts {where}
                ORDER BY follow_up_date ASC
                LIMIT :limit
            """),
            {"today": today, "limit": REMINDER_LIST_MAX},
        ).fetchall()
        due = [row_to_dict(r) for r in rows]

    if not due:
        return {"sent": False, "reason": "Sin seguimientos vencidos para hoy."}

    to = gmail_service.get_profile_email()
    if not to:
        return {"sent": False, "reason": "No se pudo determinar la casilla propia."}

    subject, body = reminder_text(due, total, today)
    try:
        gmail_service.send_email(
            to=to,
            subject=subject,
            body=body,
        )
    except Exception as exc:
        print(f"[engagement] No se pudo enviar recordatorio: {exc}")
        return {"sent": False, "reason": str(exc)}

    with get_session() as session:
        session.execute(
            text("""
                INSERT INTO system_settings (key, value) VALUES ('last_reminder_date', :v)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """),
            {"v": today.isoformat()},
        )
        insert_history(
            session,
            event_type="reminder.sent",
            entity_type="system",
            entity_id=None,
            message=f"Recordatorio diario enviado ({total} seguimientos)",
        )
    print(f"[engagement] Recordatorio diario enviado ({total} seguimientos).")
    return {"sent": True, "count": total}


def get_template_stats() -> dict:
    """Conversión por plantilla, contando PERSONAS (no mails) y solo respuestas
    reales. Los totales salen de crm_service.calcular_metricas, la misma
    función que usa la pantalla Hoy: los números coinciden en todos lados."""
    from modules.crm_service import calcular_metricas

    with get_session() as session:
        rows = session.execute(text("""
            SELECT mt.id, mt.name,
                   COUNT(DISTINCT ej.contact_id)
                       FILTER (WHERE ej.status IN ('sent', 'bounced')) AS sent_count,
                   COUNT(DISTINCT ej.contact_id)
                       FILTER (WHERE ej.replied_at IS NOT NULL
                               AND c.reply_kind = 'real')            AS replied_count
            FROM email_jobs ej
            JOIN message_templates mt ON ej.template_id = mt.id
            LEFT JOIN contacts c ON c.id = ej.contact_id
            GROUP BY mt.id, mt.name
            ORDER BY sent_count DESC
        """)).fetchall()
        m = calcular_metricas(session)

    templates = []
    for row in rows:
        t = row_to_dict(row)
        sent = int(t["sent_count"] or 0)
        replied = int(t["replied_count"] or 0)
        templates.append({
            "template_id": t["id"],
            "name": t["name"],
            "sent": sent,
            "replied": replied,
            "response_rate": round(replied / sent * 100, 1) if sent else 0.0,
        })

    contactados = m["contactados"]
    return {
        "templates": templates,
        "totals": {
            "sent": contactados,
            "replied": m["respuestas"],
            "response_rate": round(m["respuestas"] / contactados * 100, 1) if contactados else 0.0,
            "bounced_contacts": m["contactos_rebotados"],
            "autoreplies": m["autorespuestas"],
        },
    }
