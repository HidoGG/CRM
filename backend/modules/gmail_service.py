from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

from cryptography.fernet import Fernet


# ---------------------------------------------------------------------------
# Cifrado Fernet del token OAuth — deriva la clave con SHA-256 de GMAIL_TOKEN_KEY.
# GMAIL_TOKEN_KEY es independiente de CRM_API_KEY: así la clave de la API se
# puede cambiar sin perder el permiso de Gmail. Si no está definida se usa
# CRM_API_KEY (comportamiento anterior; el token guardado hoy está cifrado así).
# ---------------------------------------------------------------------------

def _token_key_source() -> str:
    # Sin .strip(): el valor tiene que ser idéntico al que cifró el token.
    own = os.environ.get("GMAIL_TOKEN_KEY", "")
    if own.strip():
        return own
    return os.environ.get("CRM_API_KEY", "dev-insecure-key")


def _get_fernet() -> Fernet:
    """Deriva una clave Fernet de 32 bytes a partir de GMAIL_TOKEN_KEY."""
    key_source = _token_key_source()
    derived = hashlib.sha256(key_source.encode()).digest()
    fernet_key = base64.urlsafe_b64encode(derived)
    return Fernet(fernet_key)


def _encrypt_token(token_dict: dict) -> str:
    """Serializa y cifra el dict del token OAuth."""
    f = _get_fernet()
    return f.encrypt(json.dumps(token_dict).encode()).decode()


def _decrypt_token(encrypted: str) -> dict:
    """Descifra y deserializa el token OAuth."""
    f = _get_fernet()
    return json.loads(f.decrypt(encrypted.encode()).decode())


def _load_token(raw_value: str) -> dict:
    """Intenta descifrar el token. Si falla, asume formato legado (JSON plano).

    Esto garantiza migración transparente: el primer ciclo lee el token en
    texto plano, y la próxima vez que se guarda queda cifrado.
    """
    try:
        return _decrypt_token(raw_value)
    except Exception:
        # Token legado en texto plano JSON — retornar tal cual
        try:
            return json.loads(raw_value)
        except Exception:
            return {}

# gmail.send: envío de correos. gmail.readonly: detección de respuestas y
# rebotes. gmail.compose: crear y enviar borradores (requerido para /draft).
# Un token viejo sin gmail.compose muestra error 403 al crear borradores —
# solución: revocar y re-autorizar desde Envíos para obtener los 3 scopes.
SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
]
CREDENTIALS_FILE = Path(__file__).parent.parent / "credentials.json"
TOKEN_FILE = Path(__file__).parent.parent / "token.json"
_VERIFIER_FILE = Path(__file__).parent.parent / ".oauth_verifier"


def _backend_url() -> str:
    return os.getenv("BACKEND_URL", "http://localhost:8000").rstrip("/")


def _get_client_config() -> dict:
    """Lee credenciales desde credentials.json o desde variables de entorno."""
    if CREDENTIALS_FILE.exists():
        with open(CREDENTIALS_FILE) as f:
            return json.load(f)

    client_id = os.getenv("GOOGLE_CLIENT_ID", "")
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET", "")
    if not client_id or not client_secret:
        raise RuntimeError(
            "Gmail no configurado: falta credentials.json o las variables "
            "GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET"
        )
    return {
        "web": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://accounts.google.com/o/oauth2/token",
            "redirect_uris": [f"{_backend_url()}/gmail/callback"],
        }
    }


# ---------------------------------------------------------------------------
# Token persistido en DB (produccion) o en archivo (local)
# ---------------------------------------------------------------------------

def _load_token_str() -> str | None:
    try:
        from modules.database import get_session
        from sqlalchemy import text
        with get_session() as session:
            row = session.execute(
                text("SELECT value FROM system_settings WHERE key = 'gmail_token'")
            ).fetchone()
            if row:
                return row[0]
    except Exception:
        pass
    if TOKEN_FILE.exists():
        return TOKEN_FILE.read_text()
    return None


def _save_token_str(token_json: str) -> None:
    # Cifrar antes de persistir
    try:
        token_dict = json.loads(token_json)
        encrypted = _encrypt_token(token_dict)
    except Exception as exc:
        print(f"[gmail_service] No se pudo cifrar token: {exc}")
        encrypted = token_json  # fallback: guardar sin cifrar antes de perder el token

    db_ok = False
    try:
        from modules.database import get_session
        from sqlalchemy import text
        with get_session() as session:
            session.execute(text("""
                INSERT INTO system_settings (key, value) VALUES ('gmail_token', :v)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """), {"v": encrypted})
        db_ok = True
    except Exception as exc:
        print(f"[gmail_service] No se pudo guardar token en DB: {exc}")
    try:
        TOKEN_FILE.write_text(encrypted)
    except Exception as exc:
        # Si tampoco se pudo en DB, el token se perdería: dejar registro claro.
        level = "CRÍTICO" if not db_ok else "aviso"
        print(f"[gmail_service] ({level}) No se pudo guardar token en archivo: {exc}")


def _clear_token() -> None:
    """Elimina el token de la DB y del archivo local. Fuerza re-autorización."""
    try:
        from modules.database import get_session
        from sqlalchemy import text
        with get_session() as session:
            session.execute(
                text("DELETE FROM system_settings WHERE key = 'gmail_token'")
            )
    except Exception:
        pass
    if TOKEN_FILE.exists():
        try:
            TOKEN_FILE.unlink()
        except Exception:
            pass


def _generate_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(96)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).rstrip(b"=").decode()
    return verifier, challenge


def _load_verifier() -> str | None:
    try:
        from modules.database import get_session
        from sqlalchemy import text
        with get_session() as session:
            row = session.execute(
                text("SELECT value FROM system_settings WHERE key = 'oauth_verifier'")
            ).fetchone()
            if row:
                return row[0]
    except Exception:
        pass
    if _VERIFIER_FILE.exists():
        return _VERIFIER_FILE.read_text().strip()
    return None


def _save_verifier(verifier: str) -> None:
    try:
        from modules.database import get_session
        from sqlalchemy import text
        with get_session() as session:
            session.execute(text("""
                INSERT INTO system_settings (key, value) VALUES ('oauth_verifier', :v)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """), {"v": verifier})
    except Exception:
        pass
    try:
        _VERIFIER_FILE.write_text(verifier)
    except Exception:
        pass


def _delete_verifier() -> None:
    try:
        from modules.database import get_session
        from sqlalchemy import text
        with get_session() as session:
            session.execute(
                text("DELETE FROM system_settings WHERE key = 'oauth_verifier'")
            )
    except Exception:
        pass
    if _VERIFIER_FILE.exists():
        try:
            _VERIFIER_FILE.unlink()
        except Exception:
            pass


class GmailAuthError(RuntimeError):
    """Permiso de Gmail ausente, vencido o revocado: hay que reconectar."""


class GmailTemporaryError(RuntimeError):
    """Falla pasajera (red, error 5xx o cuota de Google). Se reintenta más
    tarde y el permiso guardado NO se borra."""


def set_auth_state(ok: bool, error: str | None = None) -> None:
    """Guarda si Gmail está utilizable, para mostrarlo en la app."""
    try:
        from modules.database import get_session
        from sqlalchemy import text
        with get_session() as session:
            for key, value in (("gmail_auth_ok", "1" if ok else "0"),
                               ("gmail_auth_error", (error or "")[:300])):
                session.execute(text("""
                    INSERT INTO system_settings (key, value) VALUES (:k, :v)
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                """), {"k": key, "v": value})
    except Exception as exc:
        print(f"[gmail_service] No se pudo guardar el estado de Gmail: {exc}")


def _get_auth_error() -> str:
    try:
        from modules.database import get_session
        from sqlalchemy import text
        with get_session() as session:
            row = session.execute(
                text("SELECT value FROM system_settings WHERE key = 'gmail_auth_error'")
            ).fetchone()
            return row[0] if row and row[0] else ""
    except Exception:
        return ""


def _get_credentials():
    """Carga y refresca credenciales.

    - Permiso revocado o vencido (invalid_grant): se borra el token y se marca
      Gmail como desconectado → la cola se pausa y la app muestra el aviso.
    - Falla pasajera (sin internet, Google caído): se CONSERVA el token y se
      lanza GmailTemporaryError. Antes se borraba el token en este caso, y una
      sola falla de red dejaba a Gmail desconectado hasta reautorizar a mano.
    """
    from google.oauth2.credentials import Credentials
    from google.auth.exceptions import RefreshError, TransportError
    from google.auth.transport.requests import Request

    token_str = _load_token_str()
    if not token_str:
        return None

    # Si el token no se puede leer NO se borra: casi siempre es una clave
    # GMAIL_TOKEN_KEY/CRM_API_KEY distinta (ej. backend local apuntando a la base de producción
    # sin esa clave). Borrarlo desconectaba Gmail en producción. Reconectar
    # desde Configuración pisa el token igual.
    try:
        token_dict = _load_token(token_str)
        if not token_dict:
            print("[gmail_service] No se pudo descifrar el permiso de Gmail "
                  "(¿GMAIL_TOKEN_KEY distinta?). No se borra.")
            return None
        creds = Credentials.from_authorized_user_info(token_dict, SCOPES)
    except Exception as exc:
        print(f"[gmail_service] Permiso de Gmail ilegible (no se borra): {exc}")
        return None

    if creds and creds.valid:
        return creds

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError as exc:
            if getattr(exc, "retryable", False):
                raise GmailTemporaryError(str(exc)) from exc
            print(f"[gmail_service] Permiso de Gmail vencido o revocado: {exc}")
            set_auth_state(False, "Google rechazó el permiso guardado. Hay que reconectar Gmail.")
            _clear_token()
            return None
        except (TransportError, OSError) as exc:
            print(f"[gmail_service] Falla temporal al renovar el permiso (se conserva): {exc}")
            raise GmailTemporaryError(str(exc)) from exc
        _save_token_str(creds.to_json())
        return creds

    return None


def get_auth_url() -> str:
    from google_auth_oauthlib.flow import Flow

    verifier, challenge = _generate_pkce()
    _save_verifier(verifier)

    flow = Flow.from_client_config(
        _get_client_config(),
        scopes=SCOPES,
        redirect_uri=f"{_backend_url()}/gmail/callback",
    )
    auth_url, _ = flow.authorization_url(
        access_type="offline",
        prompt="consent",
        code_challenge=challenge,
        code_challenge_method="S256",
    )
    return auth_url


def exchange_code(code: str) -> None:
    from google_auth_oauthlib.flow import Flow

    verifier = _load_verifier()

    flow = Flow.from_client_config(
        _get_client_config(),
        scopes=SCOPES,
        redirect_uri=f"{_backend_url()}/gmail/callback",
    )
    kwargs: dict = {"code": code}
    if verifier:
        kwargs["code_verifier"] = verifier
    flow.fetch_token(**kwargs)
    _save_token_str(flow.credentials.to_json())
    _delete_verifier()
    set_auth_state(True)
    _live_check_cache["ok"] = None  # olvidar un "rechazado" anterior


def auth_check() -> str:
    """'ok' | 'temporal' | 'desconectado'. El envío lo consulta antes de tomar jobs."""
    try:
        return "ok" if _get_credentials() else "desconectado"
    except GmailTemporaryError:
        return "temporal"


def is_authorized() -> bool:
    return auth_check() == "ok"


def _build_service():
    """Construye el cliente de la Gmail API. Lanza GmailAuthError si no hay
    permiso (subclase de RuntimeError: los llamadores viejos siguen andando)."""
    from googleapiclient.discovery import build

    creds = _get_credentials()
    if not creds:
        raise GmailAuthError(
            "Gmail no está autorizado. Reconectalo desde Configuración."
        )
    return build("gmail", "v1", credentials=creds)


def get_profile_email() -> str:
    """Email de la cuenta autorizada (vacío si no se pudo obtener)."""
    try:
        service = _build_service()
        profile = service.users().getProfile(userId="me").execute()
        return profile.get("emailAddress", "")
    except Exception as exc:
        print(f"[gmail_service] No se pudo obtener perfil: {exc}")
        return ""


def has_readonly_scope() -> bool:
    """¿El token ya otorgado incluye gmail.readonly?

    Se lee del token guardado (scopes realmente otorgados), no de SCOPES
    (scopes solicitados): un token viejo puede tener sólo gmail.send.
    """
    token_str = _load_token_str()
    if not token_str:
        return False
    try:
        granted = _load_token(token_str).get("scopes") or []
    except Exception:
        return False
    return "https://www.googleapis.com/auth/gmail.readonly" in granted


def send_email(
    *,
    to: str,
    subject: str,
    body: str,
    cv_bytes: bytes | None = None,
    cv_filename: str | None = None,
) -> dict:
    """Envía un email via Gmail API.

    Lanza RuntimeError si no hay credenciales.
    cv_bytes: contenido binario del PDF adjunto, descargado previamente de Supabase Storage.
    Retorna {"id": <gmail message id>, "thread_id": <gmail thread id>}.
    """
    service = _build_service()

    # Obtener email del remitente para el header From
    sender_email = ""
    try:
        profile = service.users().getProfile(userId="me").execute()
        sender_email = profile.get("emailAddress", "")
    except Exception as exc:
        print(f"[gmail_service] No se pudo obtener perfil del remitente: {exc}")

    msg = MIMEMultipart()
    msg.attach(MIMEText(body, "plain", "utf-8"))

    if cv_bytes:
        name = cv_filename or "cv.pdf"
        msg.attach(_cv_attachment(cv_bytes, name))

    if sender_email:
        msg["From"] = sender_email
    msg["To"] = to
    msg["Subject"] = subject

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    from googleapiclient.errors import HttpError
    try:
        result = service.users().messages().send(
            userId="me", body={"raw": raw}
        ).execute()
    except HttpError as exc:
        status = getattr(getattr(exc, "resp", None), "status", 0)
        detail = str(exc).lower()
        if status == 429 or "ratelimitexceeded" in detail or "dailylimitexceeded" in detail:
            raise GmailTemporaryError(f"Límite de envíos de Gmail alcanzado: {exc}") from exc
        if status in (401, 403):
            raise GmailAuthError(f"Gmail rechazó el permiso: {exc}") from exc
        if status >= 500:
            raise GmailTemporaryError(f"Gmail no respondió bien ({status}): {exc}") from exc
        raise
    except (OSError, TimeoutError) as exc:
        raise GmailTemporaryError(f"Sin conexión con Gmail: {exc}") from exc
    return {"id": result.get("id", ""), "thread_id": result.get("threadId", "")}


def _cv_attachment(cv_bytes: bytes, name: str) -> MIMEApplication:
    """Adjunto del CV con el tipo correcto. Sin subtipo, MIMEApplication lo
    manda como application/octet-stream ("archivo binario"), que algunos
    filtros de correo miran con desconfianza; un PDF tiene que ir como PDF."""
    subtype = "pdf" if name.lower().endswith(".pdf") else "octet-stream"
    part = MIMEApplication(cv_bytes, _subtype=subtype, Name=name)
    part.add_header("Content-Disposition", "attachment", filename=name)
    return part


def create_draft(
    *,
    subject: str,
    body: str,
    to: str | None = None,
    cv_bytes: bytes | None = None,
    cv_filename: str | None = None,
) -> dict:
    """Crea un borrador en Gmail con asunto, cuerpo y CV adjunto opcional.

    Retorna {"draft_id": ..., "url": "https://mail.google.com/mail/u/0/#drafts/<id>"}.
    """
    service = _build_service()

    msg = MIMEMultipart()
    msg.attach(MIMEText(body, "plain", "utf-8"))

    if cv_bytes:
        name = cv_filename or "cv.pdf"
        msg.attach(_cv_attachment(cv_bytes, name))

    msg["Subject"] = subject
    if to:
        msg["To"] = to

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    result = service.users().drafts().create(
        userId="me",
        body={"message": {"raw": raw}},
    ).execute()
    draft_id = result.get("id", "")
    return {
        "draft_id": draft_id,
        "url": f"https://mail.google.com/mail/u/0/#drafts/{draft_id}",
    }


_live_check_cache: dict = {"ok": None, "ts": 0.0}
_LIVE_CHECK_TTL = 300  # 5 minutos


def _live_check(creds) -> bool | None:
    """Prueba el permiso de verdad (users.getProfile), con caché de 5 min.
    True = funciona; False = Google lo rechazó; None = no se pudo comprobar."""
    import time
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    if _live_check_cache["ok"] is not None and time.monotonic() - _live_check_cache["ts"] < _LIVE_CHECK_TTL:
        return _live_check_cache["ok"]
    try:
        build("gmail", "v1", credentials=creds).users().getProfile(userId="me").execute()
        ok = True
    except HttpError as exc:
        status = getattr(getattr(exc, "resp", None), "status", 0)
        if status in (401, 403):
            ok = False
        else:
            return None
    except Exception:
        return None
    _live_check_cache["ok"], _live_check_cache["ts"] = ok, time.monotonic()
    return ok


def _paused_jobs_count() -> int:
    try:
        from modules.database import get_session
        from sqlalchemy import text
        with get_session() as session:
            return int(session.execute(text(
                "SELECT COUNT(*) FROM email_jobs WHERE status = 'pending' AND scheduled_at <= now()"
            )).scalar() or 0)
    except Exception:
        return 0


def get_status() -> dict:
    """Estado REAL de Gmail para la app (banner rojo y pantalla de Configuración)."""
    try:
        _get_client_config()
    except RuntimeError as e:
        return {"authorized": False, "has_readonly": False, "reason": str(e),
                "needs_reauth": False, "paused_jobs": 0, "last_error": ""}

    # Detectar token ilegible ANTES de que _get_credentials() lo borre.
    # Ocurre cuando la clave de cifrado (GMAIL_TOKEN_KEY) cambió y el token Fernet ya no se puede descifrar.
    needs_reauth = False
    raw = _load_token_str()
    if raw and not _load_token(raw):
        needs_reauth = True

    try:
        creds = _get_credentials()
    except GmailTemporaryError as exc:
        # Falla pasajera: el permiso sigue guardado, no mostrar "desconectado".
        return {"authorized": True, "has_readonly": has_readonly_scope(),
                "reason": "Gmail no responde en este momento; se reintenta solo.",
                "needs_reauth": False, "temporary_error": str(exc)[:200],
                "paused_jobs": 0, "last_error": ""}

    if creds and _live_check(creds) is False:
        set_auth_state(False, "Google rechazó el permiso guardado. Hay que reconectar Gmail.")
        creds = None

    if not creds:
        last_error = _get_auth_error()
        if needs_reauth:
            reason = "Tu sesión de Gmail venció por un cambio de configuración. Reconectá Gmail."
        elif last_error:
            reason = last_error
        else:
            reason = "Gmail no está conectado. Conectalo para que salgan los mails."
        return {
            "authorized": False,
            "has_readonly": False,
            "reason": reason,
            "needs_reauth": needs_reauth,
            "paused_jobs": _paused_jobs_count(),
            "last_error": last_error,
        }
    readonly = has_readonly_scope()
    reason = "Listo para enviar" if readonly else (
        "Listo para enviar. Para detectar respuestas y rebotes, "
        "volvé a autorizar Gmail (falta el permiso de lectura)."
    )
    return {"authorized": True, "has_readonly": readonly, "reason": reason,
            "needs_reauth": False, "paused_jobs": 0, "last_error": ""}
