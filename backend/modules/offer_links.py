"""¿El link de una oferta de internet lleva al aviso? (sin IA).

Estados (`job_offers.link_status`):
  confirmado     el link figura entre las fuentes reales de Google, o la página
                 respondió, no dice "vencido" y su título habla del puesto.
  sin_confirmar  no se pudo verificar (portal que bloquea consultas, página
                 que se arma en el navegador como Bumeran/ZonaJobs, título que
                 no coincide) o el link era una portada/listado y se quitó.
  vencido        el portal dijo que no existe: 404/410, redirige a un listado
                 o a la portada, o la página dice "ya no está disponible".

Con 'vencido' o un link genérico (portada/listado) el link se saca del botón
"Ver aviso" y se guarda en `url_previous` (nunca se pierde).

Los links de los mails de Gmail NO pasan por acá: el servidor no los abre.
"""
from __future__ import annotations

import html as _html
import ipaddress
import re
import socket
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl, unquote, urlparse

CONFIRMADO = "confirmado"
SIN_CONFIRMAR = "sin_confirmar"
VENCIDO = "vencido"

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
_MAX_BYTES = 600_000
_BLOCKED_NETS = [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
    "169.254.0.0/16", "0.0.0.0/8", "100.64.0.0/10", "::1/128", "fc00::/7", "fe80::/10",
)]

# Textos de "aviso vencido / página inexistente" (sin acentos, minúsculas).
# Se buscan en el texto VISIBLE (sin <script>/<style>).
EXPIRED_PHRASES = (
    "no encontramos la pagina", "no pudimos encontrar la pagina", "la pagina que buscas no existe",
    "pagina no encontrada", "esta oferta ya no esta disponible", "la oferta ya no esta disponible",
    "este aviso ya no esta disponible", "el aviso ya no esta disponible", "el aviso que buscas",
    "aviso finalizado", "este aviso ha finalizado", "esta oferta ha finalizado", "oferta finalizada",
    "la oferta ha caducado", "esta oferta ha caducado", "oferta vencida", "aviso vencido",
    "ya no acepta postulaciones", "ya no recibe postulaciones",
    "this job is no longer available", "job is no longer available", "this job has expired",
    "no longer accepting applications", "position has been filled", "page not found",
)

_STOPWORDS = {
    "para", "como", "con", "del", "los", "las", "una", "uno", "por", "sin", "the", "and", "for",
    "empleo", "empleos", "trabajo", "trabajos", "oferta", "ofertas", "busqueda", "neuquen",
    "negro", "argentina", "anelo", "senior", "junior", "semi", "sr", "jr", "with", "job", "jobs",
}


def plain(value: str | None) -> str:
    text = unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", text.lower()).strip()


# ── Clasificación por la forma del link (sin red) ───────────────────────────

_ID_TOKEN = re.compile(r"^(?=.*\d)(?=.*[a-z])[a-z0-9]{7,}$|^\d{6,}$", re.I)
_LISTING_PATH = re.compile(r"/cmp/[^/]+/jobs/?$|^/?(jobs|empleos|trabajos?|ofertas?)/?$", re.I)


def _tokens(url: str) -> list[str]:
    parsed = urlparse(url)
    path_tokens = re.split(r"[/\-_.,#]+", unquote(parsed.path))
    query_tokens = [v for _, v in parse_qsl(parsed.query)]
    return [t for t in path_tokens + query_tokens if t]


def link_kind(url: str | None) -> str:
    """'portada' (solo el sitio), 'listado' (sin número/código de aviso) o 'aviso'."""
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return "portada"
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return "portada"
    if not parsed.path.strip("/") and not parsed.query:
        return "portada"
    if _LISTING_PATH.search(parsed.path):
        return "listado"
    if any(_ID_TOKEN.match(t) for t in _tokens(url)):
        return "aviso"
    return "listado"


# ── Chequeo en vivo ──────────────────────────────────────────────────────────

def _is_public_host(host: str) -> bool:
    """Evita que un link raro haga que el servidor consulte direcciones internas."""
    try:
        for info in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP):
            ip = ipaddress.ip_address(info[4][0])
            if any(ip in net for net in _BLOCKED_NETS):
                return False
        return True
    except (socket.gaierror, ValueError):
        return False


def visible_text(page: str) -> str:
    page = re.sub(r"(?is)<(script|style|noscript|template)\b.*?</\1>", " ", page)
    page = re.sub(r"(?s)<!--.*?-->", " ", page)
    return plain(_html.unescape(re.sub(r"<[^>]+>", " ", page)))


def page_title(page: str) -> str:
    """<title>, og:title o el primer <h1> (lo que haya)."""
    for pattern in (
        r"(?is)<title[^>]*>(.*?)</title>",
        r"(?is)<meta[^>]+property=[\"']og:title[\"'][^>]+content=[\"'](.*?)[\"']",
        r"(?is)<h1[^>]*>(.*?)</h1>",
    ):
        m = re.search(pattern, page)
        if m:
            text = plain(_html.unescape(re.sub(r"<[^>]+>", " ", m.group(1))))
            if text:
                return text
    return ""


def _keywords(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", plain(text)) if len(w) >= 4 and w not in _STOPWORDS}


def title_matches(offer_title: str, page: str) -> bool | None:
    """True/False si la página habla del puesto; None si no tiene título."""
    title = page_title(page)
    if not title:
        return None
    return bool(_keywords(offer_title) & _keywords(title))


def judge_response(url: str, offer_title: str, status: int, final_url: str,
                   redirected: bool, page: str) -> tuple[str, str]:
    """Decide el estado a partir de la respuesta (función pura, testeable)."""
    if status in (404, 410):
        return VENCIDO, f"El portal responde {status}: el aviso no existe."
    if not 200 <= status < 300:
        return SIN_CONFIRMAR, f"El portal no deja verificar el link (responde {status})."
    if redirected and urlparse(final_url).path.rstrip("/") != urlparse(url).path.rstrip("/"):
        kind = link_kind(final_url)
        if kind in ("portada", "listado"):
            return VENCIDO, "El portal redirige a un listado general: el aviso venció."
    text = visible_text(page)
    for phrase in EXPIRED_PHRASES:
        if phrase in text:
            return VENCIDO, f"La página dice \"{phrase}\"."
    match = title_matches(offer_title, page)
    if match is None:
        return SIN_CONFIRMAR, "La página no se puede leer sin navegador: no se pudo verificar."
    if not match:
        return SIN_CONFIRMAR, "La página que abre no habla de este puesto."
    return CONFIRMADO, "La página existe y habla del puesto."


def check_live(url: str, offer_title: str) -> tuple[str, str]:
    import requests

    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return VENCIDO, "El link no es una dirección web válida."
        if not _is_public_host(parsed.hostname):
            return SIN_CONFIRMAR, "No se pudo consultar el sitio."
        resp = requests.get(
            url, timeout=8, allow_redirects=True, stream=True,
            headers={"User-Agent": _BROWSER_UA, "Accept-Language": "es-AR,es;q=0.9"},
        )
        try:
            raw = resp.raw.read(_MAX_BYTES, decode_content=True) or b""
        finally:
            resp.close()
        page = raw.decode(resp.encoding or "utf-8", errors="replace")
        return judge_response(url, offer_title, resp.status_code, resp.url,
                              bool(resp.history), page)
    except Exception:
        return SIN_CONFIRMAR, "El sitio no respondió a tiempo: no se pudo verificar."


def assess(url: str | None, offer_title: str, google_verified: bool = False,
           live: bool = True) -> dict:
    """Estado del link de una oferta de internet.

    Devuelve {"url", "url_previous", "link_status", "link_note"}: con 'vencido'
    o un link genérico, "url" queda vacío y el link va a "url_previous".
    """
    if not url:
        return {"url": None, "url_previous": None, "link_status": SIN_CONFIRMAR,
                "link_note": "La búsqueda no trajo link del aviso."}
    kind = link_kind(url)
    if kind == "portada":
        return {"url": None, "url_previous": url, "link_status": SIN_CONFIRMAR,
                "link_note": "El link era la portada del portal, no el aviso."}
    if kind == "listado" and not google_verified:
        return {"url": None, "url_previous": url, "link_status": SIN_CONFIRMAR,
                "link_note": "El link era un listado del portal, no un aviso puntual."}
    if google_verified:
        return {"url": url, "url_previous": None, "link_status": CONFIRMADO,
                "link_note": "Google usó esta página en la búsqueda."}
    if not live:
        return {"url": url, "url_previous": None, "link_status": SIN_CONFIRMAR,
                "link_note": "Todavía no se verificó."}
    status, note = check_live(url, offer_title)
    if status == VENCIDO:
        return {"url": None, "url_previous": url, "link_status": VENCIDO, "link_note": note}
    if status != CONFIRMADO and is_unverifiable_portal(url):
        # Bumeran / ZonaJobs / Jooble bloquean la verificación (403, página vacía o
        # Cloudflare) y la IA suele "armar" links con números que no existen (dic.
        # 2026: …-1116827047.html daba 404). Si Google tampoco usó esa página, no se
        # guarda: solo "Buscar en Google".
        return {"url": None, "url_previous": url, "link_status": SIN_CONFIRMAR,
                "link_note": unverifiable_note(url)}
    return {"url": url, "url_previous": None, "link_status": status, "link_note": note}


# dominio → nombre para el aviso de la tarjeta
_UNVERIFIABLE_PORTALS = {
    "bumeran.com.ar": "Bumeran", "bumeran.com": "Bumeran", "zonajobs.com.ar": "ZonaJobs",
    "jooble.org": "Jooble",
}


def _unverifiable_name(url: str | None) -> str | None:
    try:
        host = (urlparse(url or "").hostname or "").lower()
    except ValueError:
        return None
    return next((name for d, name in _UNVERIFIABLE_PORTALS.items()
                 if host == d or host.endswith("." + d)), None)


def is_unverifiable_portal(url: str | None) -> bool:
    """Portales que bloquean la verificación (página armada en el navegador,
    API cerrada o Cloudflare)."""
    return _unverifiable_name(url) is not None


def unverifiable_note(url: str | None) -> str:
    name = _unverifiable_name(url) or "Este portal"
    return (f"{name} no deja verificar el link y Google no usó esa página: "
            "puede no existir. Buscalo en Google.")


def assess_many(items: list[tuple[str | None, str, bool]]) -> list[dict]:
    """[(url, título, google_verified)] → [assess(...)] en paralelo, mismo orden."""
    with ThreadPoolExecutor(max_workers=10) as pool:
        return list(pool.map(lambda it: assess(it[0], it[1], it[2]), items))
