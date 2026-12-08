"""Quién puede usar la API.

Dos formas de entrar:
1. Sesión de Supabase (la web): token "Bearer" firmado por Supabase Y cuyo mail
   está en ALLOWED_EMAILS. Sin ALLOWED_EMAILS no se acepta ninguna sesión
   (así una cuenta creada por un desconocido nunca entra).
2. X-API-Key = CRM_API_KEY: SOLO para llamadas servidor a servidor (la tarea de
   pg_cron de Supabase que despierta al backend). Nunca va en la web.

Supabase firma los tokens de dos maneras según el proyecto:
- HS256 con el "JWT Secret" (proyectos viejos) → SUPABASE_JWT_SECRET.
- ES256/RS256 con claves públicas (JWT Signing Keys) → se leen del JWKS de
  SUPABASE_URL/auth/v1/.well-known/jwks.json.
"""
from __future__ import annotations

import os
import secrets

import jwt as pyjwt

_AUDIENCE = "authenticated"
_ASYMMETRIC_ALGS = ["ES256", "RS256", "EdDSA"]


def _env(name: str) -> str:
    return os.getenv(name, "").strip()


def api_key() -> str:
    return _env("CRM_API_KEY")


def jwt_secret() -> str:
    return _env("SUPABASE_JWT_SECRET")


def allowed_emails() -> frozenset[str]:
    return frozenset(e.strip().lower() for e in _env("ALLOWED_EMAILS").split(",") if e.strip())


def sessions_enabled() -> bool:
    """Se aceptan sesiones de Supabase solo si hay mails permitidos y forma de verificarlas."""
    return bool(allowed_emails()) and bool(jwt_secret() or _env("SUPABASE_URL"))


def auth_configured() -> bool:
    """False = backend local sin ninguna credencial configurada (auth apagada)."""
    return bool(api_key() or jwt_secret() or allowed_emails())


_jwks_client: pyjwt.PyJWKClient | None = None


def _jwks() -> pyjwt.PyJWKClient | None:
    global _jwks_client
    base = _env("SUPABASE_URL").rstrip("/")
    if not base:
        return None
    if _jwks_client is None:
        _jwks_client = pyjwt.PyJWKClient(f"{base}/auth/v1/.well-known/jwks.json",
                                         cache_keys=True, lifespan=3600)
    return _jwks_client


def decode_session(token: str) -> dict | None:
    """Claims del token si la firma, la audiencia y el vencimiento son válidos."""
    try:
        alg = pyjwt.get_unverified_header(token).get("alg")
        if alg == "HS256":
            secret = jwt_secret()
            if not secret:
                return None
            return pyjwt.decode(token, secret, algorithms=["HS256"], audience=_AUDIENCE)
        if alg in _ASYMMETRIC_ALGS:
            client = _jwks()
            if client is None:
                return None
            key = client.get_signing_key_from_jwt(token).key
            return pyjwt.decode(token, key, algorithms=_ASYMMETRIC_ALGS, audience=_AUDIENCE)
    except Exception:
        return None
    return None


def session_allowed(token: str) -> bool:
    """Token válido de Supabase y de un mail permitido."""
    emails = allowed_emails()
    if not emails:
        return False
    claims = decode_session(token)
    if not claims:
        return False
    email = str(claims.get("email") or "").strip().lower()
    return bool(email) and email in emails


def api_key_ok(provided: str) -> bool:
    key = api_key()
    return bool(key and provided) and secrets.compare_digest(provided, key)
