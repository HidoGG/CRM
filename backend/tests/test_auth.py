"""Control de acceso (modules/auth.py): sesión de Supabase solo para mails
permitidos y X-API-Key solo con la clave exacta. Sin red ni base."""
import time

import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from modules import auth, gmail_service

SECRET = "secreto-de-prueba-0123456789-abcdefghij"


def _token(email="yo@example.com", secret=SECRET, aud="authenticated", exp_offset=3600, alg="HS256", key=None):
    claims = {"sub": "u1", "email": email, "aud": aud, "exp": int(time.time()) + exp_offset}
    return pyjwt.encode(claims, key or secret, algorithm=alg)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_SECRET", SECRET)
    monkeypatch.setenv("ALLOWED_EMAILS", "Yo@Example.com")
    monkeypatch.setenv("CRM_API_KEY", "clave-servidor")
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.setattr(auth, "_jwks_client", None)


def test_mail_permitido_entra():
    assert auth.session_allowed(_token("yo@example.com"))


def test_mail_no_permitido_no_entra():
    assert not auth.session_allowed(_token("otro@example.com"))


def test_sin_lista_de_mails_no_entra_nadie(monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAILS", "")
    assert not auth.session_allowed(_token("yo@example.com"))
    assert not auth.sessions_enabled()


def test_firma_falsa_vencido_o_audiencia_mala():
    assert not auth.session_allowed(_token(secret="otra-clave-de-prueba-0123456789-xyz"))
    assert not auth.session_allowed(_token(exp_offset=-10))
    assert not auth.session_allowed(_token(aud="anon"))
    assert not auth.session_allowed("no-es-un-token")


def test_token_sin_firma_no_entra():
    unsigned = pyjwt.encode({"email": "yo@example.com", "aud": "authenticated",
                             "exp": int(time.time()) + 60}, None, algorithm="none")
    assert not auth.session_allowed(unsigned)


def test_token_asimetrico_sin_supabase_url_no_entra():
    key = ec.generate_private_key(ec.SECP256R1())
    assert not auth.session_allowed(_token(alg="ES256", key=key))


def test_token_asimetrico_con_jwks(monkeypatch):
    key = ec.generate_private_key(ec.SECP256R1())

    class FakeJwks:
        def get_signing_key_from_jwt(self, _token):
            return type("K", (), {"key": key.public_key()})()

    monkeypatch.setattr(auth, "_jwks", lambda: FakeJwks())
    assert auth.session_allowed(_token(alg="ES256", key=key))
    assert not auth.session_allowed(_token("otro@example.com", alg="ES256", key=key))


def test_api_key():
    assert auth.api_key_ok("clave-servidor")
    assert not auth.api_key_ok("clave-servidor-mal")
    assert not auth.api_key_ok("")


def test_api_key_vacia_no_abre(monkeypatch):
    monkeypatch.setenv("CRM_API_KEY", "")
    assert not auth.api_key_ok("")


def test_clave_de_gmail_independiente(monkeypatch):
    """Cambiar CRM_API_KEY no cambia el cifrado si GMAIL_TOKEN_KEY está definida."""
    monkeypatch.setenv("GMAIL_TOKEN_KEY", "clave-vieja")
    monkeypatch.setenv("CRM_API_KEY", "clave-vieja")
    cifrado = gmail_service._encrypt_token({"token": "x"})
    monkeypatch.setenv("CRM_API_KEY", "clave-nueva")
    assert gmail_service._load_token(cifrado) == {"token": "x"}


def test_clave_de_gmail_cae_a_la_vieja(monkeypatch):
    """Sin GMAIL_TOKEN_KEY se usa CRM_API_KEY tal cual (como antes)."""
    monkeypatch.delenv("GMAIL_TOKEN_KEY", raising=False)
    monkeypatch.setenv("CRM_API_KEY", "clave-vieja")
    assert gmail_service._token_key_source() == "clave-vieja"
