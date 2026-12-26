from __future__ import annotations

# Load .env before any module import that reads os.environ at module level
from dotenv import load_dotenv
load_dotenv()

import io
import json
import os
import re
import secrets
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded

MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB

import modules.crm_service as crm_service
import modules.engagement_service as engagement_service
import modules.ocr_service as ocr_service
from modules import auth, schemas
from modules.crm_service import ServiceError
from sqlalchemy import text
from sqlmodel import Session
from modules.database import engine, init_db, run_migrations

_scheduler = BackgroundScheduler()

# Paths that bypass auth (Google OAuth callback + health check)
_AUTH_EXEMPT = {"/health", "/gmail/callback"}

# Quién puede entrar: ver modules/auth.py (sesión de Supabase con mail permitido
# para la web; X-API-Key solo para la tarea de pg_cron, servidor a servidor).
if not auth.auth_configured():
    print("⚠️  ADVERTENCIA DE SEGURIDAD: No hay autenticación configurada.")
    print("    Todos los endpoints son accesibles sin credenciales.")
    print("    Configurá CRM_API_KEY y ALLOWED_EMAILS (+ SUPABASE_URL) en producción.")
elif not auth.sessions_enabled():
    print("⚠️  Login de la web apagado: falta ALLOWED_EMAILS o SUPABASE_URL/SUPABASE_JWT_SECRET.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        run_migrations()
    except Exception as exc:
        print(f"[startup] Error en migraciones Alembic: {exc} — continuando igualmente")
    # Ajustes de arranque (cronograma por defecto, jobs trabados): si la base
    # falla un momento (ej. una conexión del pool en solo lectura) el servidor
    # igual arranca; las tareas periódicas reintentan solas.
    try:
        init_db()
    except Exception as exc:
        print(f"[startup] Error en init_db: {exc} — continuando igualmente")
    _scheduler.add_job(
        crm_service.process_pending_email_jobs,
        trigger="interval",
        minutes=10,
        id="email_sender",
        replace_existing=True,
    )
    # Snapshot de reporting: idempotente (upsert por fecha), cada 6 horas.
    _scheduler.add_job(
        crm_service.persist_daily_snapshot_job,
        trigger="interval",
        hours=6,
        id="reporting_snapshot",
        replace_existing=True,
    )
    # Detección de respuestas y rebotes vía Gmail (requiere scope readonly).
    _scheduler.add_job(
        engagement_service.sync_replies_and_bounces,
        trigger="interval",
        hours=2,
        id="gmail_engagement_sync",
        replace_existing=True,
    )
    # Recordatorio diario de seguimientos vencidos/del día (08:30 ART = 11:30 UTC).
    _scheduler.add_job(
        engagement_service.send_daily_reminder,
        trigger="cron",
        hour=11,
        minute=30,
        id="daily_reminder",
        replace_existing=True,
    )
    # Re-encolar jobs vencidos cada hora (también se llama en cada ciclo de envío).
    _scheduler.add_job(
        crm_service.reschedule_overdue_jobs,
        trigger="interval",
        hours=1,
        id="reschedule_overdue",
        replace_existing=True,
    )
    # Crear jobs para contactos sin job pendiente (cada hora, cubre cold starts).
    _scheduler.add_job(
        crm_service.backfill_missing_email_jobs,
        trigger="interval",
        hours=1,
        id="backfill_jobs",
        replace_existing=True,
    )
    # Reenvíos automáticos programados del Asistente de RRHH (por chat/sesión).
    # Cada 10 min para que los horarios elegidos (ej. "08:00") no se atrasen mucho.
    from modules import career_resend
    _scheduler.add_job(
        career_resend.send_due_resends,
        trigger="interval",
        minutes=10,
        id="career_resends",
        replace_existing=True,
    )
    # Búsquedas: resultados sin tocar en 30 días → archivados (una vez por día, 06:00 ART).
    from modules import job_search
    _scheduler.add_job(
        job_search.archive_stale_results,
        trigger="cron",
        hour=9,
        minute=0,
        id="archive_stale_job_offers",
        replace_existing=True,
    )
    # DISABLE_SCHEDULER=1 (solo para pruebas en la compu, nunca en Render): no
    # arranca ninguna tarea automática, así un backend local no manda mails
    # reales ni reprograma la cola en paralelo con producción.
    if os.getenv("DISABLE_SCHEDULER", "").strip() == "1":
        print("[startup] DISABLE_SCHEDULER=1 — tareas automáticas apagadas (modo prueba)")
        yield
        return
    _scheduler.start()
    # Snapshot y re-encolar al arrancar (cubre cold starts de Render)
    try:
        crm_service.persist_daily_snapshot_job()
    except Exception as exc:
        print(f"[startup] No se pudo persistir snapshot inicial: {exc}")
    try:
        crm_service.reschedule_overdue_jobs()
    except Exception as exc:
        print(f"[startup] No se pudo re-encolar jobs vencidos: {exc}")
    try:
        crm_service.backfill_missing_email_jobs()
    except Exception as exc:
        print(f"[startup] No se pudo hacer backfill de jobs: {exc}")
    try:
        career_resend.send_due_resends()
    except Exception as exc:
        print(f"[startup] No se pudo procesar reenvíos del Asistente: {exc}")
    yield
    _scheduler.shutdown(wait=False)


app = FastAPI(lifespan=lifespan)

# ---------------------------------------------------------------------------
# Rate limiter (slowapi) — se configura antes de los middlewares
# ---------------------------------------------------------------------------
limiter = Limiter(key_func=get_remote_address)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# ---------------------------------------------------------------------------
# CORS: en producción sólo permite el frontend de Vercel.
# En desarrollo (sin FRONTEND_URL) permite localhost.
# ---------------------------------------------------------------------------
_frontend_url = os.getenv("FRONTEND_URL", "").strip()
_origins = [_frontend_url] if _frontend_url else [
    "http://localhost:5173",
    "http://localhost:3000",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:3000",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-API-Key", "Authorization"],
)


# ---------------------------------------------------------------------------
# Middleware de headers de seguridad HTTP.
# Se registra DESPUÉS de CORSMiddleware (en FastAPI los @app.middleware se
# ejecutan en orden LIFO, como capas de cebolla — el último registrado es
# el primero en procesar la request y el último en tocar la response).
# Esto garantiza que los headers se inyectan en todas las responses,
# incluyendo errores, sin interferir con el preflight OPTIONS de CORS.
# ---------------------------------------------------------------------------
@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["X-XSS-Protection"] = "0"
    return response


# ---------------------------------------------------------------------------
# Middleware de autenticación: sesión de Supabase de un mail permitido (Bearer)
# o X-API-Key (solo pg_cron).
# Se agrega DESPUÉS de CORSMiddleware, por lo que corre como capa exterior.
# OPTIONS (preflight CORS) y las rutas exentas pasan sin validación.
# ---------------------------------------------------------------------------
@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    if request.method == "OPTIONS" or request.url.path in _AUTH_EXEMPT:
        return await call_next(request)

    # Sin ninguna credencial configurada (entorno local sin .env): auth desactivada
    if not auth.auth_configured():
        return await call_next(request)

    if auth.api_key_ok(request.headers.get("X-API-Key", "")):
        return await call_next(request)

    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer ") and auth.session_allowed(auth_header[7:]):
        return await call_next(request)

    return JSONResponse(
        status_code=401,
        content={"detail": "Unauthorized: credenciales inválidas o ausentes."},
    )


# ---------------------------------------------------------------------------
# Errores de validación Pydantic → detail string legible (el frontend
# muestra errorBody.detail directamente).
# ---------------------------------------------------------------------------
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    errors = exc.errors()
    if errors:
        first = errors[0]
        loc = ".".join(str(p) for p in first.get("loc", []) if p != "body")
        msg = str(first.get("msg", "datos inválidos")).removeprefix("Value error, ")
        detail = f"Datos inválidos en '{loc}': {msg}" if loc else f"Datos inválidos: {msg}"
    else:
        detail = "Datos inválidos."
    return JSONResponse(status_code=422, content={"detail": detail})


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/health")
def health():
    return {"status": "ok", "service": "crm-api"}


@app.get("/contacts")
def list_contacts(
    limit: int = Query(default=500, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    return crm_service.get_contacts(limit, offset)


@app.get("/contacts/{contact_id}/history")
def contact_history(contact_id: int):
    try:
        return crm_service.get_contact_history(contact_id)
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.post("/contacts", status_code=201)
def create_contact(payload: schemas.ContactCreate):
    try:
        return crm_service.create_contact(payload.model_dump())
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.patch("/contacts/{contact_id}")
def update_contact(contact_id: int, payload: schemas.ContactUpdate):
    try:
        return crm_service.update_contact(contact_id, payload.model_dump(exclude_unset=True))
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


class DerivationActionPayload(BaseModel):
    action: str  # hecha | descartada | usar_mail


@app.post("/contacts/{contact_id}/derivation")
def derivation_action(contact_id: int, payload: DerivationActionPayload):
    try:
        return crm_service.derivation_action(contact_id, payload.action)
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


class CompanyDomainPayload(BaseModel):
    domain: str
    company_name: str


@app.get("/company-domains")
def list_company_domains():
    return crm_service.list_company_domains()


@app.post("/company-domains")
def add_company_domain(payload: CompanyDomainPayload):
    try:
        return crm_service.add_company_domain(payload.domain, payload.company_name)
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.delete("/company-domains/{domain}")
def delete_company_domain(domain: str):
    return crm_service.delete_company_domain(domain)


# ── Empresas excluidas (no se les manda nada y sus ofertas no se muestran) ──

class ExcludedCompanyPayload(BaseModel):
    kind: str
    value: str


def _apply_exclusions_in_background() -> None:
    """Saca de la cola a los contactos y de Resultados a las ofertas de las
    empresas excluidas. En segundo plano: la revisión DNS puede tardar."""
    import threading
    from modules import job_search

    def run():
        for fn in (crm_service.review_excluded_and_dead_domains, job_search.auto_clean_results):
            try:
                fn()
            except Exception as exc:
                print(f"[exclusions] Error aplicando exclusiones ({fn.__name__}): {exc!r}")

    threading.Thread(target=run, daemon=True).start()


@app.get("/excluded-companies")
def list_excluded_companies():
    from modules import exclusions
    from modules.database import get_session
    with get_session() as s:
        return exclusions.list_entries(s)


@app.post("/excluded-companies")
def add_excluded_company(payload: ExcludedCompanyPayload):
    from modules import exclusions
    from modules.database import get_session
    try:
        with get_session() as s:
            exclusions.add_entry(s, payload.kind, payload.value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    _apply_exclusions_in_background()
    with get_session() as s:
        return exclusions.list_entries(s)


@app.delete("/excluded-companies/{entry_id}")
def delete_excluded_company(entry_id: int):
    from modules import exclusions
    from modules.database import get_session
    with get_session() as s:
        exclusions.delete_entry(s, entry_id)
    with get_session() as s:
        return exclusions.list_entries(s)


@app.post("/contacts/{contact_id}/use-alternative-email")
def use_alternative_email(contact_id: int):
    try:
        return crm_service.use_alternative_email(contact_id)
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.post("/contacts/{contact_id}/reply-seen")
def mark_reply_seen(contact_id: int):
    try:
        return crm_service.mark_reply_seen(contact_id)
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.delete("/contacts/{contact_id}")
def delete_contact(contact_id: int):
    try:
        return crm_service.delete_contact(contact_id)
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


class SendingPausePayload(BaseModel):
    paused: bool
    reason: str | None = None


@app.get("/sending-pause")
def get_sending_pause():
    return crm_service.get_sending_pause()


@app.put("/sending-pause")
def put_sending_pause(payload: SendingPausePayload):
    return crm_service.set_sending_pause(payload.paused, payload.reason)


@app.get("/cycle")
def get_cycle():
    return crm_service.get_cycle_info()


@app.post("/contacts/{contact_id}/execute")
def execute_action(contact_id: int, payload: schemas.ContactAction):
    try:
        return crm_service.execute_contact_action(contact_id, payload.model_dump())
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.post("/jobs/reschedule-overdue")
def reschedule_overdue():
    rescheduled = crm_service.reschedule_overdue_jobs()
    return {"rescheduled": rescheduled}


@app.get("/contacts/{contact_id}/email-preview")
def get_email_preview(contact_id: int):
    try:
        return crm_service.get_email_preview(contact_id)
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.get("/summary")
def summary():
    return crm_service.get_summary()


@app.get("/metrics")
def metrics():
    """Métricas únicas de envío (total e hoy): las usan Hoy, Estadísticas y el menú."""
    return crm_service.get_metrics()


@app.get("/reporting/overview")
def reporting_overview():
    return crm_service.get_reporting_overview()


@app.get("/reporting/export.csv")
def export_csv(
    type: str = Query(default="snapshots", pattern="^(snapshots|overview)$"),
    limit: int = Query(default=30, ge=1, le=365),
):
    content, filename = crm_service.export_reporting_csv(type, limit)
    return StreamingResponse(
        io.BytesIO(content.encode("utf-8")),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/capabilities")
def capabilities():
    return ocr_service.get_runtime_capabilities()


@app.get("/imports")
def list_imports(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    return crm_service.get_imports(limit, offset)


@app.post("/imports/mock", status_code=201)
def mock_import(payload: schemas.MockImport):
    try:
        return crm_service.create_mock_import(payload.model_dump())
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.post("/imports/preview", status_code=201)
@limiter.limit("10/minute")
async def preview_import(
    request: Request,
    file: UploadFile = File(...),
    source: str = Form("upload_ui"),
):
    raw_bytes = await file.read()
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Archivo demasiado grande. Máximo permitido: 15 MB.")
    filename = file.filename or "archivo.txt"
    mime_type = file.content_type or "application/octet-stream"
    try:
        return crm_service.preview_import(filename, mime_type, raw_bytes, source)
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.post("/imports/{import_id}/confirm")
def confirm_import(import_id: int, payload: schemas.ImportConfirm):
    try:
        return crm_service.confirm_import(import_id, payload.model_dump())
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.get("/imports/{import_id}")
def import_detail(import_id: int):
    try:
        return crm_service.get_import_detail(import_id)
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------

@app.get("/templates")
def list_templates():
    return crm_service.get_templates()


@app.post("/templates", status_code=201)
def create_template(payload: schemas.TemplateCreate):
    try:
        return crm_service.create_template(payload.model_dump())
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.put("/templates/{template_id}")
def update_template(template_id: int, payload: schemas.TemplateUpdate):
    try:
        return crm_service.update_template(template_id, payload.model_dump(exclude_unset=True))
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.delete("/templates/{template_id}")
def delete_template(template_id: int):
    try:
        return crm_service.delete_template(template_id)
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.put("/templates/{template_id}/default")
def set_default_template(template_id: int):
    try:
        return crm_service.set_default_template(template_id)
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


# ---------------------------------------------------------------------------
# CV files
# ---------------------------------------------------------------------------

@app.get("/cv-files")
def list_cv_files():
    return crm_service.get_cv_files()


@app.post("/cv-files", status_code=201)
async def upload_cv(file: UploadFile = File(...), comment: str = Form("")):
    from modules import supabase_storage
    ext = Path(file.filename or "cv.pdf").suffix or ".pdf"
    object_key = f"{uuid.uuid4().hex}{ext}"
    file_bytes = await file.read()
    if len(file_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Archivo demasiado grande. Máximo permitido: 15 MB.")
    supabase_storage.upload(file_bytes, object_key)
    return crm_service.save_cv_file(file.filename or object_key, object_key, comment)


@app.patch("/cv-files/{cv_id}")
def update_cv_comment(cv_id: int, payload: schemas.CvComment):
    try:
        return crm_service.update_cv_comment(cv_id, payload.comment.strip())
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)



@app.get("/cv-files/{cv_id}/download")
def download_cv_file(cv_id: int):
    from modules import supabase_storage
    with Session(engine) as db:
        row = db.execute(
            text("SELECT original_name, file_path FROM cv_files WHERE id = :id"),
            {"id": cv_id},
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="CV no encontrado.")
    cv_bytes = supabase_storage.download(row[1])
    filename = row[0] or f"cv_{cv_id}.pdf"
    return StreamingResponse(
        iter([cv_bytes]),
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


@app.delete("/cv-files/{cv_id}")
def delete_cv_file(cv_id: int):
    try:
        return crm_service.delete_cv_file(cv_id)
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


# ---------------------------------------------------------------------------
# Email jobs
# ---------------------------------------------------------------------------

@app.get("/email-jobs")
def list_email_jobs():
    return crm_service.get_email_jobs()


@app.post("/email-jobs", status_code=201)
def create_email_job(payload: schemas.EmailJobCreate):
    try:
        return crm_service.create_email_job(payload.model_dump())
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.delete("/email-jobs/{job_id}")
def delete_email_job(job_id: int):
    try:
        return crm_service.delete_email_job(job_id)
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.post("/email-jobs/run-now")
@limiter.limit("5/minute")
def run_email_jobs_now(request: Request):
    return crm_service.process_pending_email_jobs()


@app.post("/email-jobs/retry-failed")
def retry_failed_email_jobs():
    return crm_service.retry_failed_email_jobs()



# ---------------------------------------------------------------------------
# Engagement: respuestas, rebotes y métricas por plantilla
# ---------------------------------------------------------------------------

@app.post("/engagement/sync")
def engagement_sync():
    """Corre la detección de respuestas y rebotes bajo demanda."""
    return engagement_service.sync_replies_and_bounces()


@app.get("/engagement/template-stats")
def template_stats():
    return engagement_service.get_template_stats()


# ---------------------------------------------------------------------------
# Delivery schedules
# ---------------------------------------------------------------------------

@app.get("/schedules")
def list_schedules():
    return crm_service.get_schedules()


@app.post("/schedules", status_code=201)
def create_schedule(payload: schemas.ScheduleCreate):
    try:
        return crm_service.create_schedule(payload.model_dump())
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.put("/schedules/{schedule_id}")
def update_schedule(schedule_id: int, payload: schemas.ScheduleUpdate):
    try:
        return crm_service.update_schedule(schedule_id, payload.model_dump(exclude_unset=True))
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.get("/settings/reminder-template")
def get_reminder_template():
    return crm_service.get_reminder_template_setting()


@app.put("/settings/reminder-template")
def update_reminder_template(payload: schemas.ReminderTemplateUpdate):
    try:
        return crm_service.set_reminder_template(payload.template_id)
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.put("/schedules/{schedule_id}/default")
def set_default_schedule(schedule_id: int):
    try:
        return crm_service.set_default_schedule(schedule_id)
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


@app.delete("/schedules/{schedule_id}")
def delete_schedule(schedule_id: int):
    try:
        return crm_service.delete_schedule(schedule_id)
    except ServiceError as exc:
        raise HTTPException(status_code=exc.status.value, detail=exc.message)


# ---------------------------------------------------------------------------
# Gmail OAuth — los errores internos se capturan aquí para no exponer trazas
# ---------------------------------------------------------------------------

@app.get("/gmail/status")
def gmail_status():
    try:
        from modules import gmail_service
        return gmail_service.get_status()
    except Exception as exc:
        print(f"[gmail] error al obtener estado: {exc}")
        raise HTTPException(status_code=500, detail="Error al obtener estado de Gmail. Intentá reconectar.")


@app.get("/gmail/auth-url")
def gmail_auth_url():
    try:
        from modules import gmail_service
        return {"url": gmail_service.get_auth_url()}
    except RuntimeError as exc:
        print(f"[gmail] error de configuración al generar URL: {exc}")
        raise HTTPException(status_code=500, detail="Gmail no está configurado. Verificá las credenciales en el servidor.")
    except Exception as exc:
        print(f"[gmail] error interno al generar URL de autorización: {exc}")
        raise HTTPException(status_code=500, detail="Error al generar URL de autorización. Intentá nuevamente.")


@app.get("/gmail/callback")
def gmail_callback(code: str):
    try:
        from modules import gmail_service
        gmail_service.exchange_code(code)
    except Exception as exc:
        print(f"[gmail] error en callback OAuth: {exc}")
        frontend_url = os.getenv("FRONTEND_URL", "http://localhost:5173")
        return RedirectResponse(url=f"{frontend_url}?gmail=error&reason=auth_failed")
    frontend_url = os.getenv("FRONTEND_URL", "http://localhost:5173")
    return RedirectResponse(url=f"{frontend_url}?gmail=authorized")


# ---------------------------------------------------------------------------
# Agente de RRHH — Career Assistant
# ---------------------------------------------------------------------------

@app.get("/career/sessions")
def list_career_sessions():
    """Lista todas las sesiones guardadas, orden cronológico inverso."""
    from modules.database import get_session as db_session, row_to_dict
    with db_session() as db:
        rows = db.execute(text("""
            SELECT id, title, company, role, summary, created_at, updated_at
            FROM career_sessions
            ORDER BY updated_at DESC
            LIMIT 100
        """)).fetchall()
    return [row_to_dict(r) for r in rows]


@app.post("/career/sessions")
def create_career_session():
    """Crea una nueva sesión de chat vacía y devuelve su id."""
    from modules.database import get_session as db_session
    with db_session() as db:
        result = db.execute(
            text("INSERT INTO career_sessions (title) VALUES ('Nueva búsqueda') RETURNING id")
        )
        session_id = result.fetchone()[0]
        db.commit()
    return {"id": session_id}


@app.get("/career/sessions/{session_id}")
def get_career_session(session_id: int):
    """Devuelve una sesión con todos sus mensajes y el estado de su tanda de reenvíos."""
    from modules.database import get_session as db_session, row_to_dict
    from modules import career_resend
    with db_session() as db:
        session_row = db.execute(
            text("SELECT * FROM career_sessions WHERE id = :id"),
            {"id": session_id},
        ).fetchone()
        if not session_row:
            raise HTTPException(status_code=404, detail="Sesión no encontrada")
        messages = db.execute(
            text("""
                SELECT id, role, content, has_image, created_at, agent,
                       (image_path IS NOT NULL OR images IS NOT NULL) AS has_stored_image,
                       COALESCE(jsonb_array_length(images),
                                CASE WHEN image_path IS NOT NULL THEN 1 ELSE 0 END) AS image_count
                FROM career_messages WHERE session_id = :id ORDER BY id ASC
            """),
            {"id": session_id},
        ).fetchall()
    return {
        **row_to_dict(session_row),
        "messages": [row_to_dict(m) for m in messages],
        "resend_schedule": career_resend.get_schedule_status(session_id),
    }


@app.post("/career/sessions/{session_id}/resend-schedule")
def create_career_resend_schedule(session_id: int, payload: schemas.CareerResendScheduleRequest):
    """Programa una tanda de reenvíos automáticos (mismo email/CV) para esta sesión.

    Reemplaza cualquier tanda pendiente anterior de la misma sesión.
    """
    from modules import career_resend
    try:
        result = career_resend.create_schedule(session_id, payload.to, payload.days, payload.hours)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {**result, "status": career_resend.get_schedule_status(session_id)}


@app.delete("/career/sessions/{session_id}/resend-schedule")
def cancel_career_resend_schedule(session_id: int):
    """Cancela los envíos automáticos pendientes de esta sesión (los ya enviados quedan como historial)."""
    from modules import career_resend
    cancelled = career_resend.cancel_schedule(session_id)
    return {"cancelled": cancelled, "status": career_resend.get_schedule_status(session_id)}


@app.get("/career/sessions/{session_id}/messages/{message_id}/image")
def download_career_message_image(session_id: int, message_id: int, index: int = 0):
    """Devuelve una imagen adjuntada en un mensaje del chat (miniatura y descarga).

    index: posición de la imagen dentro del mensaje (puede tener varias).
    """
    from modules import supabase_storage
    with Session(engine) as db:
        row = db.execute(
            text("SELECT image_path, image_mime, images FROM career_messages WHERE id = :id AND session_id = :sid"),
            {"id": message_id, "sid": session_id},
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Este mensaje no tiene una imagen guardada.")
    image_path, image_mime, images = row
    if images:
        if index < 0 or index >= len(images):
            raise HTTPException(status_code=404, detail="Esa imagen no existe en este mensaje.")
        image_path, image_mime = images[index].get("path"), images[index].get("mime")
    elif index != 0:
        image_path = None
    if not image_path:
        raise HTTPException(status_code=404, detail="Este mensaje no tiene una imagen guardada.")
    image_bytes = supabase_storage.download(image_path)
    return StreamingResponse(
        iter([image_bytes]),
        media_type=image_mime or "image/jpeg",
        headers={"Content-Disposition": f'inline; filename="imagen_{message_id}_{index + 1}{Path(image_path).suffix}"'},
    )


@app.delete("/career/sessions/{session_id}")
def delete_career_session(session_id: int):
    """Elimina una sesión y todos sus mensajes."""
    from modules.database import get_session as db_session
    with db_session() as db:
        db.execute(text("DELETE FROM career_sessions WHERE id = :id"), {"id": session_id})
        db.commit()
    return {"ok": True}


MAX_CHAT_IMAGES = 5
_CV_HISTORY_MAX = 15
_GROQ_PREFIX_RE = re.compile(r"^\s*/groq\b[\s:,-]*", re.IGNORECASE)


def _push_cv_history(db, session_id: int, previous_cv: str | None) -> None:
    """Guarda la versión anterior del CV (para "/groq deshacer"), máx. _CV_HISTORY_MAX."""
    if not previous_cv:
        return
    db.execute(
        text("""
            UPDATE career_sessions
            SET cv_history = (
                SELECT COALESCE(jsonb_agg(v ORDER BY ord), '[]'::jsonb) FROM (
                    SELECT v, ord FROM jsonb_array_elements(
                        COALESCE(cv_history, '[]'::jsonb) || jsonb_build_array(CAST(:prev AS TEXT))
                    ) WITH ORDINALITY AS t(v, ord)
                    ORDER BY ord DESC LIMIT :max
                ) last_versions
            )
            WHERE id = :id
        """),
        {"prev": previous_cv, "max": _CV_HISTORY_MAX, "id": session_id},
    )


async def _handle_groq_command(session_id: int, instruction: str, had_images: bool) -> dict:
    """Procesa un mensaje "/groq ...": corrige el CV de la sesión con Groq
    (o lo vuelve a la versión anterior con "/groq deshacer").

    Devuelve {"reply", "cv_updated", "cv_html"}. No toca a Gemini.
    """
    import modules.career_cv as career_cv

    with Session(engine) as db:
        row = db.execute(
            text("""
                SELECT cv_content, company, role, cv_user_notes,
                       jsonb_array_length(COALESCE(cv_history, '[]'::jsonb))
                FROM career_sessions WHERE id = :id
            """),
            {"id": session_id},
        ).fetchone()
    cv_text, empresa, cargo, notas, history_len = row
    notas = notas or ""

    def html_for(cv: str) -> str:
        return career_cv.cv_content_to_html(cv, cargo=cargo or "", empresa=empresa or "")

    if not instruction:
        return {
            "reply": (
                "Escribí después de /groq qué querés cambiar del CV. Ejemplos:\n"
                "/groq cambiá \"flowback\" por \"pruebas de pozo\" en el perfil\n"
                "/groq sacá el trabajo del hotel\n"
                "/groq deshacer  (vuelve a la versión anterior)"
            ),
            "cv_updated": False,
            "cv_html": None,
        }

    if instruction.strip().lower().rstrip(".!") in ("deshacer", "undo", "volver", "volver atrás", "volver atras"):
        if not history_len:
            return {"reply": "No hay una versión anterior del CV para volver.", "cv_updated": False, "cv_html": None}
        with Session(engine) as db:
            previous = db.execute(
                text("""
                    UPDATE career_sessions
                    SET cv_content = cv_history ->> (jsonb_array_length(cv_history) - 1),
                        cv_history = cv_history - (jsonb_array_length(cv_history) - 1)
                    WHERE id = :id
                    RETURNING cv_content
                """),
                {"id": session_id},
            ).scalar()
            db.commit()
        left = history_len - 1
        extra = f" Podés deshacer {left} vez{'es' if left != 1 else ''} más." if left else ""
        return {
            "reply": f"Listo, volví el CV a la versión anterior.{extra}",
            "cv_updated": True,
            "cv_html": html_for(previous),
        }

    if not cv_text:
        return {
            "reply": "Todavía no hay un CV generado en esta búsqueda. Tocá \"Generar CV ATS\" primero y después pedime los cambios.",
            "cv_updated": False,
            "cv_html": None,
        }

    try:
        new_cv, message = await career_cv.edit_cv(
            cv_text, instruction, empresa=empresa or "", cargo=cargo or "", notas=notas,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"No se pudo corregir el CV con Groq: {exc}")

    if had_images:
        message += "\n(Nota: Groq no puede ver imágenes, así que ignoré las que adjuntaste.)"
    if new_cv is None:
        return {"reply": message, "cv_updated": False, "cv_html": None}

    # Los pedidos quedan anotados: se respetan si se regenera el CV, y la
    # revisión automática toma como reales los datos que Gabriel aporta.
    new_notes = f"{notas}\n- {instruction}".strip()[-2000:]
    with Session(engine) as db:
        _push_cv_history(db, session_id, cv_text)
        db.execute(
            text("UPDATE career_sessions SET cv_content = :cv, cv_user_notes = :notes WHERE id = :id"),
            {"cv": new_cv, "notes": new_notes, "id": session_id},
        )
        db.commit()
    return {
        "reply": f"{message}\n\nSi no te gusta, escribí /groq deshacer.",
        "cv_updated": True,
        "cv_html": html_for(new_cv),
    }


@app.post("/career/sessions/{session_id}/chat")
@limiter.limit("20/minute")
async def career_chat(session_id: int, request: Request):
    """
    Envía un mensaje al agente de RRHH y devuelve su respuesta.
    Body (multipart/form o JSON):
      - message: texto del usuario
      - images: una o más imágenes (multipart, hasta MAX_CHAT_IMAGES).
        También acepta el campo viejo "image" (una sola).
    Si el mensaje empieza con "/groq", no va a Gemini: corrige el CV con Groq.
    """
    import modules.career_agent as career_agent
    from modules.database import now_utc

    # Parsear body — acepta multipart (con imágenes) o JSON (solo texto)
    content_type = request.headers.get("content-type", "")
    user_text = ""
    images: list[tuple[bytes, str]] = []

    if "multipart/form-data" in content_type:
        form = await request.form()
        user_text = str(form.get("message", "")).strip()
        files = [f for f in [*form.getlist("images"), *form.getlist("image")] if hasattr(f, "read")]
        if len(files) > MAX_CHAT_IMAGES:
            raise HTTPException(status_code=400, detail=f"Podés adjuntar hasta {MAX_CHAT_IMAGES} imágenes por mensaje.")
        for f in files:
            raw = await f.read()
            if len(raw) > MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail="Imagen demasiado grande. Máximo permitido: 15 MB por imagen.")
            if raw:
                images.append((raw, f.content_type or "image/jpeg"))
    else:
        body = await request.json()
        user_text = str(body.get("message", "")).strip()

    if not user_text and not images:
        raise HTTPException(status_code=400, detail="Mensaje vacío")

    # Verificar que la sesión existe
    with Session(engine) as db:
        exists = db.execute(
            text("SELECT 1 FROM career_sessions WHERE id = :id"), {"id": session_id}
        ).fetchone()
        if not exists:
            raise HTTPException(status_code=404, detail="Sesión no encontrada")

    is_groq = bool(_GROQ_PREFIX_RE.match(user_text))
    groq_result = None
    if is_groq:
        groq_result = await _handle_groq_command(
            session_id, _GROQ_PREFIX_RE.sub("", user_text, count=1).strip(), had_images=bool(images),
        )
        reply = groq_result["reply"]
        images = []  # Groq no ve imágenes: no se guardan en este mensaje
    else:
        # Historial previo para Gemini (sin los mensajes de /groq, que son de otra IA)
        with Session(engine) as db:
            rows = db.execute(
                text("""
                    SELECT role, content FROM career_messages
                    WHERE session_id = :id AND agent IS DISTINCT FROM 'groq'
                    ORDER BY id ASC
                """),
                {"id": session_id},
            ).fetchall()
        history = [{"role": r[0], "content": r[1]} for r in rows]

        try:
            reply = await career_agent.run_chat(
                session_id=session_id,
                history=history,
                user_text=user_text,
                images=images,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Error del agente: {exc}")

    # Guardar mensajes en DB
    now = now_utc()
    agent = "groq" if is_groq else None
    if images:
        label = "[imagen]" if len(images) == 1 else f"[{len(images)} imágenes]"
        user_content_stored = f"{label} {user_text}" if user_text else (
            "[imagen adjunta]" if len(images) == 1 else f"[{len(images)} imágenes adjuntas]"
        )
    else:
        user_content_stored = user_text

    with Session(engine) as db:
        user_msg_id = db.execute(
            text("""
                INSERT INTO career_messages (session_id, role, content, has_image, agent, created_at)
                VALUES (:sid, 'user', :content, :has_img, :agent, :now)
                RETURNING id
            """),
            {"sid": session_id, "content": user_content_stored, "has_img": bool(images), "agent": agent, "now": now},
        ).scalar()
        db.execute(
            text("""
                INSERT INTO career_messages (session_id, role, content, has_image, agent, created_at)
                VALUES (:sid, 'assistant', :content, false, :agent, :now)
            """),
            {"sid": session_id, "content": reply, "agent": agent, "now": now},
        )
        db.execute(
            text("UPDATE career_sessions SET updated_at = :now WHERE id = :id"),
            {"now": now, "id": session_id},
        )
        db.commit()

    # Guardar las imágenes en Storage (best-effort: si falla alguna, el mensaje
    # queda igual con has_image=true — no bloquea el chat).
    if images:
        from modules import supabase_storage
        stored = []
        for raw, mime in images:
            ext = {"image/png": ".png", "image/webp": ".webp", "image/gif": ".gif", "application/pdf": ".pdf"}.get(mime, ".jpg")
            object_key = f"career-chat/{session_id}/{uuid.uuid4().hex}{ext}"
            try:
                supabase_storage.upload(raw, object_key, content_type=mime)
                stored.append({"path": object_key, "mime": mime})
            except Exception as exc:
                print(f"[career_chat] No se pudo guardar una imagen adjunta (mensaje {user_msg_id}): {exc}")
        if stored:
            with Session(engine) as db:
                db.execute(
                    text("""
                        UPDATE career_messages
                        SET images = CAST(:images AS JSONB), image_path = :path, image_mime = :mime
                        WHERE id = :id
                    """),
                    {"images": json.dumps(stored), "path": stored[0]["path"], "mime": stored[0]["mime"], "id": user_msg_id},
                )
                db.commit()

    return {
        "reply": reply,
        "agent": agent,
        "cv_updated": bool(groq_result and groq_result["cv_updated"]),
        "cv_html": groq_result["cv_html"] if groq_result else None,
    }


@app.post("/career/sessions/{session_id}/cv")
async def generate_career_cv(session_id: int):
    """Genera un CV ATS personalizado basado en el análisis de la sesión."""
    import modules.career_cv as career_cv

    with Session(engine) as db:
        row = db.execute(
            text("""
                SELECT company, role, summary, keywords_ats, aviso_detail, cv_user_notes, cv_content
                FROM career_sessions WHERE id = :id
            """),
            {"id": session_id},
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Sesión no encontrada")
        empresa, cargo, resumen, keywords_ats, aviso_detail, notas, previous_cv = row
        # Análisis completo de Gemini (el último mensaje con el formato de análisis)
        analisis = db.execute(
            text("""
                SELECT content FROM career_messages
                WHERE session_id = :id AND role = 'assistant' AND agent IS DISTINCT FROM 'groq'
                  AND content LIKE '%ANÁLISIS DEL PUESTO%'
                ORDER BY id DESC LIMIT 1
            """),
            {"id": session_id},
        ).scalar()

    if not cargo and not empresa:
        raise HTTPException(status_code=400, detail="Todavía no se analizó ningún aviso en esta sesión.")

    # keywords_ats es la lista real detectada por el chat; si la sesión es vieja
    # (guardada antes de que existiera esta columna) cae al resumen como antes.
    keywords = keywords_ats or resumen or ""

    try:
        cv_text = await career_cv.generate_cv_content(
            empresa=empresa or "",
            cargo=cargo or "",
            resumen=resumen or "",
            keywords=keywords,
            detalle=aviso_detail or "",
            analisis=analisis or "",
            notas=notas or "",
        )
    except Exception as exc:
        # Sin este try/except, un error de Groq (cuota, auth, rate limit, timeout)
        # no atajado hacía que Starlette devuelva un 500 crudo sin headers CORS,
        # y el navegador lo reporta como "Failed to fetch" en vez de un mensaje
        # real -- convertimos cualquier falla acá en un error legible.
        raise HTTPException(status_code=502, detail=f"No se pudo generar el CV: {exc}")

    with Session(engine) as db:
        _push_cv_history(db, session_id, previous_cv)  # "Actualizar CV" también se puede deshacer
        db.execute(
            text("UPDATE career_sessions SET cv_content = :cv WHERE id = :id"),
            {"cv": cv_text, "id": session_id},
        )
        db.commit()

    html = career_cv.cv_content_to_html(cv_text, cargo=cargo or "", empresa=empresa or "")
    return {"html": html}


@app.get("/career/sessions/{session_id}/cv")
def get_career_cv_html(session_id: int):
    """Devuelve el HTML del CV ya generado (sin regenerar). None si no existe."""
    import modules.career_cv as career_cv

    try:
        with Session(engine) as db:
            row = db.execute(
                text("SELECT cv_content, company, role FROM career_sessions WHERE id = :id"),
                {"id": session_id},
            ).fetchone()
    except Exception:
        return {"html": None}

    if not row or not row[0]:
        return {"html": None}

    cv_text, empresa, cargo = row
    html = career_cv.cv_content_to_html(cv_text, cargo=cargo or "", empresa=empresa or "")
    return {"html": html}


@app.get("/career/sessions/{session_id}/cv.pdf")
def download_career_cv_pdf(session_id: int):
    """Descarga el CV generado como PDF."""
    import modules.career_cv as career_cv

    with Session(engine) as db:
        row = db.execute(
            text("SELECT cv_content, company, role FROM career_sessions WHERE id = :id"),
            {"id": session_id},
        ).fetchone()
        if not row or not row[0]:
            raise HTTPException(status_code=404, detail="CV no generado todavía.")

    cv_text, empresa, cargo = row
    pdf_bytes = career_cv.cv_content_to_pdf(cv_text, cargo=cargo or "", empresa=empresa or "")
    filename = f"CV_Gabriel_Hidalgo_{(cargo or 'puesto').replace(' ', '_')}.pdf"
    return StreamingResponse(
        iter([pdf_bytes]),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/career/sessions/{session_id}/draft")
async def create_career_draft(session_id: int, payload: schemas.CareerDraftRequest):
    """Crea un borrador en Gmail con el email generado y el CV adjunto."""
    from modules import gmail_service

    # ── Leer sesión ──────────────────────────────────────────────────────────
    try:
        with Session(engine) as db:
            session_row = db.execute(
                text("SELECT email_subject, email_body, cv_content, company, role FROM career_sessions WHERE id = :id"),
                {"id": session_id},
            ).fetchone()
    except Exception:
        # Fallback: migración 0006 pendiente → cv_content no existe todavía
        with Session(engine) as db:
            session_row = db.execute(
                text("SELECT email_subject, email_body, NULL as cv_content, company, role FROM career_sessions WHERE id = :id"),
                {"id": session_id},
            ).fetchone()

    if not session_row:
        raise HTTPException(status_code=404, detail="Sesión no encontrada")

    subject = session_row[0] or ""
    body = session_row[1] or ""
    cv_content = session_row[2]
    empresa = session_row[3] or ""
    cargo = session_row[4] or ""

    if not subject and not body:
        raise HTTPException(
            status_code=400,
            detail="Todavía no se generó el email para esta sesión. Pegá un aviso primero.",
        )

    # ── Preparar CV adjunto ──────────────────────────────────────────────────
    cv_bytes = None
    cv_filename = None

    # Prioridad 1: CV generado por el agente (convierte a PDF)
    if cv_content:
        try:
            import modules.career_cv as career_cv
            cv_bytes = career_cv.cv_content_to_pdf(cv_content, cargo=cargo, empresa=empresa)
            cv_filename = f"CV_Gabriel_Hidalgo_{(cargo or 'puesto').replace(' ', '_')}.pdf"
        except Exception as exc:
            print(f"[draft] Error generando PDF del CV: {exc} — se crea borrador sin adjunto")

    # Prioridad 2: CV subido manualmente (si no hay CV generado)
    elif payload.cv_id:
        try:
            from modules import supabase_storage
            with Session(engine) as db:
                cv_row = db.execute(
                    text("SELECT original_name, file_path FROM cv_files WHERE id = :id"),
                    {"id": payload.cv_id},
                ).fetchone()
            if cv_row:
                cv_filename = cv_row[0]
                cv_bytes = supabase_storage.download(cv_row[1])
        except Exception as exc:
            print(f"[draft] Error descargando CV subido: {exc} — se crea borrador sin adjunto")

    # ── Crear borrador Gmail ─────────────────────────────────────────────────
    try:
        result = gmail_service.create_draft(
            subject=subject,
            body=body,
            to=payload.to or None,
            cv_bytes=cv_bytes,
            cv_filename=cv_filename,
        )
        return result
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error creando borrador: {exc}")


@app.patch("/career/sessions/{session_id}/email")
def update_career_email(session_id: int, payload: schemas.CareerEmailUpdateRequest):
    """Actualiza el asunto/cuerpo del email de una sesión (edición manual del usuario).

    Es lo mismo que guarda guardar_resumen desde el chat -- el próximo envío
    (POST /career/sessions/{id}/send) usa estos valores tal cual queden acá.
    """
    from modules.database import get_session as db_session, now_utc

    with db_session() as db:
        exists = db.execute(
            text("SELECT 1 FROM career_sessions WHERE id = :id"), {"id": session_id}
        ).fetchone()
        if not exists:
            raise HTTPException(status_code=404, detail="Sesión no encontrada")
        db.execute(
            text("""
                UPDATE career_sessions
                SET email_subject = :subject, email_body = :body, updated_at = :now
                WHERE id = :id
            """),
            {"subject": payload.subject, "body": payload.body, "now": now_utc(), "id": session_id},
        )
        db.commit()
    return {"ok": True}


@app.post("/career/sessions/{session_id}/send")
async def send_career_email(session_id: int, payload: schemas.CareerDraftRequest):
    """Envía directamente el email generado por el asistente con el CV adjunto."""
    from modules import gmail_service

    if not payload.to:
        raise HTTPException(status_code=400, detail="Se requiere el email del destinatario para enviar.")

    # ── Leer sesión (misma lógica que /draft) ────────────────────────────────
    try:
        with Session(engine) as db:
            session_row = db.execute(
                text("SELECT email_subject, email_body, cv_content, company, role FROM career_sessions WHERE id = :id"),
                {"id": session_id},
            ).fetchone()
    except Exception:
        with Session(engine) as db:
            session_row = db.execute(
                text("SELECT email_subject, email_body, NULL as cv_content, company, role FROM career_sessions WHERE id = :id"),
                {"id": session_id},
            ).fetchone()

    if not session_row:
        raise HTTPException(status_code=404, detail="Sesión no encontrada.")

    subject = session_row[0] or ""
    body = session_row[1] or ""
    cv_content = session_row[2]
    empresa = session_row[3] or ""
    cargo = session_row[4] or ""

    if not subject and not body:
        raise HTTPException(
            status_code=400,
            detail="Todavía no se generó el email para esta sesión. Pegá un aviso primero.",
        )

    # ── Preparar CV adjunto (misma lógica que /draft) ────────────────────────
    cv_bytes = None
    cv_filename = None

    if cv_content:
        try:
            import modules.career_cv as career_cv
            cv_bytes = career_cv.cv_content_to_pdf(cv_content, cargo=cargo, empresa=empresa)
            cv_filename = f"CV_Gabriel_Hidalgo_{(cargo or 'puesto').replace(' ', '_')}.pdf"
        except Exception as exc:
            print(f"[career_send] Error generando PDF del CV: {exc} — se envía sin adjunto")
    elif payload.cv_id:
        try:
            from modules import supabase_storage
            with Session(engine) as db:
                cv_row = db.execute(
                    text("SELECT original_name, file_path FROM cv_files WHERE id = :id"),
                    {"id": payload.cv_id},
                ).fetchone()
            if cv_row:
                cv_filename = cv_row[0]
                cv_bytes = supabase_storage.download(cv_row[1])
        except Exception as exc:
            print(f"[career_send] Error descargando CV subido: {exc} — se envía sin adjunto")

    # ── Enviar directo ────────────────────────────────────────────────────────
    try:
        result = gmail_service.send_email(
            to=payload.to,
            subject=subject,
            body=body,
            cv_bytes=cv_bytes,
            cv_filename=cv_filename,
        )
        return {"sent": True, "message_id": result.get("id", "")}
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        print(f"[career_send] Error al enviar: {exc}")
        raise HTTPException(status_code=500, detail="Error al enviar el email. Verificá que Gmail esté autorizado.")


# ---------------------------------------------------------------------------
# Rubros / Sectores industriales
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Búsquedas — ofertas laborales (Gemini + Google Search) y postulaciones
# ---------------------------------------------------------------------------

@app.get("/job-offers")
def list_job_offers(status: str = Query("result")):
    """Lista ofertas por estado: result (resultados), saved (mis postulaciones)."""
    from modules import job_search
    if status not in schemas.JOB_OFFER_STATUSES:
        raise HTTPException(status_code=400, detail="Estado inválido.")
    return job_search.list_offers(status)


@app.get("/job-offers/last-search")
def last_job_search():
    """Resumen de la última búsqueda (para mostrarlo aunque se recargue la página)."""
    from modules import job_search
    return {"summary": job_search.get_last_summary()}


@app.post("/job-offers/search")
@limiter.limit("6/hour")
async def search_job_offers(request: Request):
    """Busca ofertas nuevas en Google (solo Neuquén / Río Negro) y en las alertas
    de Gmail elegidas (sin IA), y las guarda como resultados."""
    from modules import job_search
    try:
        return await job_search.run_search()
    except job_search.SearchBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        print(f"[job_search] Error en la búsqueda: {exc!r}")
        raise HTTPException(status_code=502, detail=f"No se pudo completar la búsqueda: {exc}")


@app.get("/gmail-alerts")
def get_gmail_alerts():
    """Panel "Etiquetas de Gmail": etiquetas de alertas disponibles, elegidas y
    fecha de la última alerta por portal (sin abrir mails)."""
    from modules import gmail_alerts, gmail_service
    try:
        return gmail_alerts.get_status()
    except gmail_service.GmailTemporaryError:
        raise HTTPException(status_code=503, detail="Gmail no respondió. Probá de nuevo en un rato.")
    except Exception as exc:
        print(f"[gmail_alerts] Error leyendo el estado: {exc!r}")
        raise HTTPException(status_code=502, detail="No se pudieron leer las etiquetas de Gmail.")


@app.put("/gmail-alerts/labels")
def save_gmail_alert_labels(payload: schemas.GmailAlertLabels):
    """Guarda qué etiquetas leer. Solo acepta las que empiezan con "Búsqueda laboral/Alertas"."""
    from modules import gmail_alerts, gmail_service
    try:
        return {"selected": gmail_alerts.save_selected_labels(payload.label_ids)}
    except gmail_service.GmailAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except gmail_service.GmailTemporaryError:
        raise HTTPException(status_code=503, detail="Gmail no respondió. Probá de nuevo en un rato.")


@app.patch("/job-offers/{offer_id}")
def update_job_offer(offer_id: int, payload: schemas.JobOfferUpdate):
    """Guardar / descartar una oferta, cambiar el estado de la postulación, notas, seguimiento."""
    from modules import job_search
    updated = job_search.update_offer(offer_id, payload)
    if not updated:
        raise HTTPException(status_code=404, detail="Oferta no encontrada.")
    return updated


class ReevaluatePayload(BaseModel):
    text: str | None = None  # texto del aviso pegado por el usuario (opcional)


@app.post("/job-offers/{offer_id}/reevaluate")
@limiter.limit("20/hour")
async def reevaluate_job_offer(request: Request, offer_id: int, payload: ReevaluatePayload | None = None):
    """Busca de nuevo el aviso en Google (o evalúa el texto pegado) y lo evalúa.
    NO guarda: devuelve antes → después."""
    from modules import job_search
    try:
        return await job_search.reevaluate_offer(offer_id, (payload.text if payload else None))
    except job_search.ReevaluateError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:
        print(f"[job_search] Error reevaluando #{offer_id}: {exc!r}")
        raise HTTPException(status_code=502, detail="No se pudo volver a evaluar el aviso. Probá de nuevo en un rato.")


@app.post("/job-offers/{offer_id}/reevaluate/apply")
def apply_job_offer_reevaluation(offer_id: int):
    """Aplica la última propuesta de «Volver a evaluar» (vale 30 minutos)."""
    from modules import job_search
    updated = job_search.apply_reevaluation(offer_id)
    if not updated:
        raise HTTPException(status_code=410, detail="La propuesta venció. Tocá «Volver a evaluar» de nuevo.")
    return updated


@app.get("/sector-defaults")
def list_sector_defaults():
    from modules.industry_service import get_sector_defaults
    from modules.database import get_session
    with get_session() as session:
        return get_sector_defaults(session)


@app.patch("/sector-defaults/{sector}")
def update_sector_default(sector: str, payload: schemas.SectorDefaultUpdate):
    from modules.industry_service import update_sector_default, VALID_SECTORS
    from modules.database import get_session
    if sector not in VALID_SECTORS:
        raise HTTPException(status_code=422, detail=f"Sector inválido: {sector}")
    with get_session() as session:
        return update_sector_default(session, sector, payload.template_id, payload.cv_file_id)


@app.get("/company-sectors")
def list_company_sectors():
    from modules.database import get_session
    from sqlalchemy import text as sql_text
    with get_session() as session:
        rows = session.execute(
            sql_text("SELECT company_name, industry, updated_at FROM company_sectors ORDER BY company_name")
        ).fetchall()
        return [dict(r._mapping) for r in rows]


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    uvicorn.run("server:app", host="0.0.0.0", port=port, reload=False)
