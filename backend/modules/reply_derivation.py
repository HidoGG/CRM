"""¿La respuesta de una empresa nos manda a otro lado?

Muchas "respuestas" no son una persona interesada sino una derivación:
- a un portal: "postulate a través del siguiente enlace: https://…/talento"
  (SACDE), "te envío el enlace donde debes cargar el CV https://…" (Secco);
- a otra casilla: "Por favor, enviar su CV a rrhh@onetetra.com" (TETRA),
  "compartinos tu CV a la siguiente casilla: trabajaconnosotros@…" (San Antonio).

Eso no es una respuesta real (no cuenta en las métricas) y pide una acción
concreta, que se muestra como tarea en "Hoy".

Todo con reglas fijas, SIN IA: el contenido de un mail nunca se manda a una IA
(Uso Limitado de la API de Gmail, ver /privacidad). Funciones puras, con tests.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

EMAIL_RE = re.compile(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}", re.IGNORECASE)
URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"'()\[\]]+", re.IGNORECASE)

# Dónde empieza el mail citado (lo nuestro, que viene debajo de la respuesta).
_QUOTE_MARKERS = [
    re.compile(r"^-{2,}\s*(original message|mensaje original)\s*-{2,}", re.I),
    re.compile(r"^_{8,}\s*$"),
    re.compile(r"^(from|de|enviado el|sent):\s", re.I),
    re.compile(r"^el .{0,120}(escribió|escribio)\s*:?\s*$", re.I),
    re.compile(r"^on .{0,120}wrote\s*:?\s*$", re.I),
]

# Palabras que, justo antes de un link, indican "postulate / cargá el CV acá".
_PORTAL_TRIGGERS = re.compile(
    r"postul|carg(a|á|ar|ues)|sub(i|í|ir)|registr|ingres|complet|enlace|link|portal|"
    r"sitio|p[aá]gina|plataforma|trabaj[aá] con nosotros|b[uú]squedas|talento|"
    r"careers|jobs|empleo",
    re.I,
)
# Palabras que, justo antes de una dirección, indican "mandá el CV a esta casilla".
_EMAIL_TRIGGERS = re.compile(
    r"\bcv\b|curr[ií]cul|antecedentes|casilla|enviar|envi[aá]|envíe|mand[aá]|"
    r"compart|dirig|remit|escrib|hac[eé](nos|lo|los)? llegar|derivar|reenvi",
    re.I,
)
_TRIGGER_WINDOW = 160  # caracteres antes del link / la dirección

# Links que nunca son un portal de empleo.
_IGNORED_HOSTS = (
    "facebook.com", "instagram.com", "twitter.com", "x.com", "youtube.com",
    "wa.me", "whatsapp.com", "google.com", "goo.gl", "maps.app", "aka.ms",
    "microsoft.com", "office.com", "outlook.com", "safelinks.protection.outlook.com",
)
_NOREPLY = ("noreply", "no-reply", "no_reply", "mailer-daemon", "postmaster")


@dataclass(frozen=True)
class Derivation:
    kind: str    # 'portal' | 'email'
    target: str  # URL o dirección de mail


def strip_quoted(text: str) -> str:
    """Se queda solo con lo que escribió la empresa: corta en el mail citado
    y saca las líneas que empiezan con '>'."""
    out = []
    for line in (text or "").splitlines():
        s = line.strip()
        if any(p.search(s) for p in _QUOTE_MARKERS):
            break
        if s.startswith(">"):
            continue
        out.append(line)
    return "\n".join(out)


def _host(url: str) -> str:
    u = url if url.lower().startswith("http") else "http://" + url
    return (urlparse(u).hostname or "").lower()


def _clean_url(url: str) -> str:
    url = url.rstrip(".,;:!?»”")
    return url if url.lower().startswith("http") else "https://" + url


def _has_trigger_before(text: str, pos: int, pattern: re.Pattern) -> bool:
    return bool(pattern.search(text[max(0, pos - _TRIGGER_WINDOW):pos]))


def find_portal(text: str) -> str | None:
    for m in URL_RE.finditer(text):
        host = _host(m.group(0))
        if not host or any(host == h or host.endswith("." + h) for h in _IGNORED_HOSTS):
            continue
        if _has_trigger_before(text, m.start(), _PORTAL_TRIGGERS):
            return _clean_url(m.group(0))
    return None


def find_other_email(text: str, exclude: set[str]) -> str | None:
    for m in EMAIL_RE.finditer(text):
        addr = m.group(0).lower().rstrip(".")
        if addr in exclude or any(n in addr for n in _NOREPLY):
            continue
        if _has_trigger_before(text, m.start(), _EMAIL_TRIGGERS):
            return addr
    return None


def detect_derivation(body: str, *, sender_email: str = "", contact_email: str = "",
                      own_email: str = "") -> Derivation | None:
    """Devuelve la derivación que pide la respuesta, o None si no pide nada.

    Si trae las dos cosas (link y casilla), gana el portal: suele ser el canal
    oficial y la casilla es la de quien contesta o la firma."""
    text = strip_quoted(body)
    url = find_portal(text)
    if url:
        return Derivation("portal", url)
    exclude = {e.lower() for e in (sender_email, contact_email, own_email) if e}
    addr = find_other_email(text, exclude)
    if addr:
        return Derivation("email", addr)
    return None
