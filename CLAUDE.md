# CRM Laboral — Contexto del proyecto

CRM personal de Gabriel Hidalgo para su búsqueda laboral en Oil & Gas / industria (Neuquén / Río Negro). Gestiona contactos de empresas, envía emails con CV adaptado por rubro, y hace seguimiento del pipeline.

**Idioma: responder SIEMPRE en español.**

## Stack y arquitectura

- **Backend**: FastAPI + uvicorn + SQLModel + psycopg3 + APScheduler. Carpeta `backend/`.
- **Frontend**: React + Vite + TanStack Query. Carpeta `frontend/`.
- **DB**: Supabase PostgreSQL vía pgBouncer puerto **6543 (transaction mode)**. Migraciones con Alembic (`backend/migrations/versions/`, cadena lineal, última: `0019_lock_public_tables.py`).
- **Env vars** en `backend/.env`: `DATABASE_URL`, `OPENAI_API_KEY`, `OPENAI_MODEL`, `PORT`. dotenv se carga al tope de `server.py`.
- Correr local: backend `python server.py` dentro de `backend/` (venv activo); frontend `npm run dev` dentro de `frontend/` (puerto 5173).

## Deploy — MUY IMPORTANTE

| Servicio | Qué | Rama |
|---|---|---|
| **Render** | Backend (https://crm-backend-e0n4.onrender.com) | `antigravity-dev` |
| **Vercel** | Frontend | `main` |

**Flujo de trabajo**: se trabaja y commitea en `antigravity-dev`, se pushea (eso despliega el backend en Render). Para que los cambios de frontend se vean en producción hay que **mergear `antigravity-dev` → `main` y pushear main** (eso dispara Vercel). Si el usuario dice "no se ven las actualizaciones", casi siempre es que falta ese merge a main.

Otras advertencias operativas:
- Render tiene **filesystem efímero**, pero los CVs NO dependen de él: están en **Supabase Storage** (`modules/supabase_storage.py`, claves `SUPABASE_URL` / `SUPABASE_SERVICE_KEY`) y sobreviven a los redeploys.
- **Probar en local**: `backend/.env` apunta a la base y al Storage de PRODUCCIÓN. Con `DISABLE_SCHEDULER=1` el backend local no arranca las tareas automáticas (no manda mails), pero las migraciones igual corren contra la base a la que apunte `DATABASE_URL`, y subir/borrar CVs toca el Storage real. Para probar migraciones, usar una base de copia (y sus propias claves de Storage). **Nunca usar `gmail_service` desde local** (`_build_service`, `auth_check`…): sin el `CRM_API_KEY` de producción el permiso no se descifra (desde nov-2026 ya no se borra, pero igual no anda). Para ver mails de ejemplo, usar el conector de Gmail de Claude.
- **Consultas a la base desde local**: el puerto 6543 es un pool en modo transacción compartido con Render. **Nunca** usar `SET SESSION …` (ej. `SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY`): queda pegado a la conexión y el pool se la presta al backend, que falla con "read-only transaction" (el 8/12/2026 tumbó el deploy y el arranque ~25 min). Para solo lectura usar `conn.read_only = True` en psycopg (= `BEGIN READ ONLY` por transacción).
- Nunca romper la cadena de migraciones Alembic (una sola head; los deploys fallan con exit status 3 si hay heads múltiples).
- Si una ruta FastAPI usa `UploadFile` o `Form`, `python-multipart` debe estar en `requirements.txt`.
- **Seguridad** (`modules/auth.py`): la web entra SOLO con sesión de Supabase (login) de un mail de `ALLOWED_EMAILS`; sin esa lista no entra ninguna sesión. `X-API-Key` = `CRM_API_KEY` es SOLO para pg_cron (servidor a servidor, secreto en Supabase Vault `crm_api_key`): **nunca** en el frontend ni en una variable `VITE_` (todo lo `VITE_` queda público). El permiso de Gmail se cifra con `GMAIL_TOKEN_KEY` (si falta, con `CRM_API_KEY`, como antes): cambiar `CRM_API_KEY` no desconecta Gmail siempre que `GMAIL_TOKEN_KEY` esté definida. Desde 0019 todas las tablas de `public` tienen RLS sin políticas y sin permisos para `anon`/`authenticated` (la anon key de la web no lee nada); el backend entra como `postgres` (BYPASSRLS). Tabla nueva → no darle permisos a anon. CORS restringido a Vercel.
- **Respaldo**: `backend/.venv/Scripts/python.exe tools/backup_db.py` (solo lectura) → `respaldos/<fecha>/` (en .gitignore, tiene datos personales). Hacerlo antes de migraciones o limpiezas de datos.

## Dominio / lógica de negocio

- **Envíos (desde 0015 ya NO hay cola circular)**: tabla `email_jobs`. Las reglas viven en `modules/send_rules.py` (`evaluate_send`, función pura con tests) y se configuran en el cronograma por defecto (`delivery_schedules`): máximo `max_sends_per_contact` mails por contacto (2: el primero y un recordatorio `is_reminder` a los `min_days_between_sends` = 30 días), tope `daily_limit` por día en hora ART (NULL = lo que entra en la ventana), `send_weekdays` (convención **Python, 0 = lunes**; el frontend usa `lib/weekdays.js`, nunca `getDay()`), 1 mail por día por empresa (dominio no público) y como mucho 2 por empresa cada 30 días (`empresa_30_dias`, `COMPANY_MAX_SENDS`/`COMPANY_WINDOW_DAYS`). El worker manda **como mucho 1 mail por corrida** y nunca dos a menos de `interval_minutes`. Llegar al máximo sin respuesta → `status='seguimiento'`, `next_action='revisar_manual'`. Respuesta real (`reply_kind='real'`) → sale de la cola. Auto-respuesta (`reply_kind='auto'`) → sigue en la cola y espera 14 días; si trae otro mail → Revisar. Reanudar / volver a cola → `send_counter_reset_at` (el contador empieza de cero). Rebote permanente → Sacar; temporal → un reintento a los 7 días. **Empresa que ya rebotó** (`empresa_rebota`): si otra casilla del mismo dominio rebotó de forma permanente (`DOMAIN_BLOCKING_BOUNCES`), una casilla nueva no sale y va a Revisar (salvo que ya haya recibido un mail sin rebotar o se la reactive a mano); **Empresa que ya respondió** (`empresa_respondio`): si otra casilla de la empresa respondió de verdad o derivó, las demás van a Revisar. "Empresa" = dominio, o el grupo de dominios de la tabla `company_domains` (Configuración → Cronogramas → "Empresas con varios dominios"; `send_rules.company_key_sql`). `review_contacts_of_blocked_companies()` corre con el backfill y el importador deja destildadas las casillas de empresas que rebotaron. **Pausa manual**: `app_settings.sending_paused` (texto = motivo; vacío = activo), `GET/PUT /sending-pause`, frena la cola y los reenvíos del Asistente. Job `bounced` = salió y rebotó (no es fallido). Gmail sin permiso → la cola se PAUSA (no genera `failed`), `gmail_service.auth_check()`, franja roja `GmailBanner`. `backfill_missing_email_jobs()` (startup + cada hora) crea el job que falta respetando estas reglas.
- **Derivaciones** (`modules/reply_derivation.py`, reglas fijas SIN IA): una respuesta que manda a un portal ("postulate en este enlace") o a otra casilla ("enviá el CV a rrhh@…") se guarda con `reply_kind='derivacion'` (NO cuenta como respuesta real) y `derivation_kind/target/status/at`. Tarea en Hoy ("Te derivaron"), acciones `POST /contacts/{id}/derivation` (hecha / descartada / usar_mail). Si la casilla a la que derivan ya recibió mails → `derivation_status='ya_contactada'`, sin tarea ("no insistir"). `backfill_derivations()` revisa una vez las respuestas viejas (6 meses); **modo prueba** mientras `system_settings.derivations_apply` ≠ '1': no escribe contactos, deja la lista en `system_settings.derivations_backfill_preview` (y la regla `empresa_respondio` del barrido deja la suya en `company_reply_preview`). Al terminar queda `derivations_backfill_v1`.
- **Métricas**: una sola fuente, `crm_service.calcular_metricas()` (`GET /metrics`, total y hoy). Enviados = jobs `sent`+`bounced`; entregados = enviados − rebotados; fallidos aparte; respuestas = solo `reply_kind='real'`; tasa = respuestas / personas contactadas. Hoy, Estadísticas por plantilla (cuentan personas, no mails) y el contador del menú usan esa definición. La cola muestra la hora estimada real (`estimate_send_times`, campo `estimated_at` / `next_job_estimated_at`).
- **Plantillas**: variables `{saludo}` ("Buenos días, Juan," / "Buenas tardes," sin nombre), `{nombre}`, `{empresa_o_su_empresa}` (y `{company}`, `{name}` por compatibilidad). `render_template` + `first_name`.
- **Importador**: `modules/email_validation.py` revisa MX con dnspython, sugiere dominios parecidos (Levenshtein ≤ 2) y marca casi-duplicados; con sugerencia o dominio sin correo el candidato queda `pending` (destildado). Dominios públicos nunca son empresa.
- **Rubros**: `contacts.industry` (oilgas, industria, generalista, tecnologia). Tabla `sector_defaults` mapea rubro → `template_id` + `cv_file_id`. El preview de email (`get_email_preview()` en `crm_service.py`) cae a sector_defaults si el job no tiene template.
- **Ciclo de envío**: un ciclo = una pasada completa por todos los contactos con `next_action='enviar'`. `contacts.last_sent_at` marca el envío; `app_settings.cycle_started_at` marca el inicio del ciclo; `_check_and_advance_cycle()` arranca ciclo nuevo cuando no queda nadie sin enviar. Endpoint `GET /cycle`. En el frontend, el filtro "Enviados" de Operaciones usa `last_sent_at >= cycle_started_at`.
- **Navegación** (Sidebar): Hoy · Operaciones (Bandeja/Pipeline/Agenda) · **Búsquedas** (Resultados / Mis postulaciones) · Contactos · Importaciones · **Configuración** (antes "Envíos"; sub-pestaña "Conexión y CVs") · Asistente IA.
- **Búsquedas** (`backend/modules/job_search.py`, tabla `job_offers`, vista `BusquedasView.jsx`): botón "Buscar" → 3 búsquedas cortas en paralelo con Gemini + Google Search (SDK nuevo `google-genai`; el Asistente sigue con el viejo `google-generativeai`, que no soporta Google Search) → otra llamada sin buscador evalúa A–F con `GABRIEL_PROFILE`. Solo Neuquén / Río Negro; solo se muestran A/B/C. Si Gemini no usó Google (grounding vacío) NO se guarda nada (evita ofertas inventadas). `url_verified` = el link figura entre las fuentes reales de Google; Bumeran/Computrabajo/ZonaJobs responden 200 aunque el aviso no exista, así que un 200 no confirma. Deduplicación por `url_key` y `dedupe_key` (1ra palabra de la empresa + puesto sin acentos). Seguimiento: postulado/en_proceso con 7+ días sin contacto → aviso en Hoy y contador en el menú. Tarda ~1,5–2 min.
- **Búsquedas desde alertas de Gmail** (`backend/modules/gmail_alerts.py`, endpoints `/gmail-alerts`): en paralelo con internet, "Buscar" lee SOLO las etiquetas elegidas que empiezan con `Búsqueda laboral/Alertas` y, dentro de ellas, solo mails de portales conocidos (`PORTALS`: búsqueda de Gmail por remitente/asunto). Un parser por portal (Bumeran, Halliburton, SLB, Baker Hughes, Computrabajo, Indeed) — **nada de un mail va a una IA** (regla de Uso Limitado + `/privacidad`): sin nota A–F, `keyword_score` por palabras clave, `ai_evaluated=false`, `origin='gmail'`; sin botón "Analizar en Asistente" (`canUseAssistant`) y fuera de la lista de "ofertas conocidas" que va a Gemini. Si internet y Gmail encuentran la misma oferta → una tarjeta `origin='both'` con los datos de internet. El servidor NO abre links de los mails. No se guarda el cuerpo; `gmail_alert_messages` guarda solo IDs procesados. 1ra vez 15 días, después desde la última lectura completa; tope 30 mails por búsqueda.

## Archivos clave

- `backend/server.py` — endpoints + lifespan + scheduler jobs.
- `backend/modules/crm_service.py` — casi toda la lógica (cola, ciclo, preview, backfill).
- `frontend/src/AppShell.jsx` — shell, rutas, carga de datos.
- `frontend/src/components/views/Worktray.jsx` — bandeja de trabajo de Operaciones.
- `frontend/src/lib/utils.js` — filtros de pestañas (`matchesTabFilter`, recibe `{ cycleStartedAt }`).
- `frontend/src/lib/api.js` + `queries.js` — fetchers y hooks de TanStack Query.

## Restricciones y metodología de trabajo con el usuario

1. **NO tocar el panel lateral** de Operaciones (el `aside` con historial/info del contacto que aparece al lado del cuadro) salvo pedido explícito.
2. **Hablar antes de implementar**: cuando el pedido es de diseño/UX o un cambio de comportamiento, el usuario quiere primero una explicación de qué se entendió y cómo se haría ("primero lo hablamos"). Recién implementar cuando confirma ("dale", "hacelo").
3. Cuando el usuario reporta un problema con captura de pantalla, diagnosticar la causa raíz antes de tocar código.
4. Explicar en lenguaje simple, sin jerga innecesaria — el usuario no es programador.
5. Al terminar cambios de frontend, recordar el merge a `main` para que se vean en Vercel, y avisar que recargue con Ctrl+Shift+R.
6. Commits en español con formato convencional (`feat(...)`, `fix(...)`, `refactor(...)`).
