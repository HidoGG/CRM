"""Búsquedas: ofertas leídas de las alertas de empleo que llegan a Gmail.

REGLA PRINCIPAL: nada que salga de un mail (texto, asunto, puesto, empresa,
links) se manda a una IA. Todo se procesa acá, con reglas fijas:

- Solo se leen las etiquetas que el dueño eligió y que empiezan con
  "Búsqueda laboral/Alertas" (nunca la bandeja completa, ni "Respuestas" ni
  "Postulaciones"). Y dentro de ellas, solo los mails de los portales
  conocidos (búsqueda de Gmail por remitente/asunto): los códigos de acceso o
  los "ya recibieron tu postulación" ni siquiera se descargan. De los demás
  mails de esas etiquetas solo se piden remitente y asunto, para avisar en el
  resumen que se ignoraron (y por qué).
- Ventana fija de 30 días + IDs ya procesados: un mail etiquetado tarde se lee igual.
- Un parser por portal saca puesto, empresa, lugar y link del HTML.
- El servidor NO abre ningún link: en Bumeran e Indeed los links de rastreo son
  opacos (podrían ser "darse de baja"); se guarda tal cual el del aviso. SLB y
  Computrabajo traen el link real dentro del de rastreo y se saca sin abrirlo.
- No se guarda el cuerpo del mail: solo lo extraído + el ID del mensaje.
- Puntaje sin IA: palabras clave del perfil + la regla Neuquén / Río Negro.
- Solo lectura: nunca se marca como leído, ni se mueve ni se borra nada.
"""
from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from html.parser import HTMLParser
from typing import Callable
from urllib.parse import parse_qs, unquote, urlparse

from sqlalchemy import text
from sqlmodel import Session

from modules import exclusions, offer_text
from modules.database import engine, now_utc

ALERT_LABEL_PREFIX = "Búsqueda laboral/Alertas"
MAX_MAILS_PER_SEARCH = 50
# Ventana FIJA: cada búsqueda mira los mails de los últimos 30 días y saltea por
# ID los ya procesados. Antes se cortaba desde la última lectura, y un mail
# viejo que se etiquetaba después no se leía nunca (Gmail filtra por la fecha
# de llegada, no por la de la etiqueta).
WINDOW_DAYS = 30
MAX_IGNORED_DETAILS = 10   # cuántos mails ignorados se detallan (remitente + asunto)
STALE_ALERT_DAYS = 14

_SETTING_LABELS = "gmail_alert_labels"            # JSON [{"id": ..., "name": ...}]
_SETTING_LAST_COMPLETE = "gmail_alerts_last_complete"  # ISO: última lectura completa


# ── Texto ────────────────────────────────────────────────────────────────────

_INVISIBLE = re.compile("[­͏​‌‍⁠﻿]")


def _clean(value: str | None) -> str:
    return re.sub(r"\s+", " ", _INVISIBLE.sub("", value or "")).strip()


def _plain(value: str | None) -> str:
    return offer_text.plain(value)  # misma normalización que la deduplicación


# ── HTML → lista de piezas (links y textos) ──────────────────────────────────

@dataclass
class Anchor:
    href: str
    attrs: dict
    texts: list[str]
    end: int  # posición en la lista de textos donde termina el link


class _Tokenizer(HTMLParser):
    """Recorre el HTML y arma: textos visibles (en orden) y links con sus textos.

    Los comentarios (<!--[if mso]> …) se ignoran: Outlook duplica ahí los links.
    """

    _SKIP = {"style", "script", "title", "head"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.texts: list[str] = []
        self.anchors: list[Anchor] = []
        self._open: Anchor | None = None
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skip += 1
        elif tag == "a":
            a = dict(attrs)
            self._open = Anchor(href=(a.get("href") or "").strip(), attrs=a, texts=[], end=0)

    def handle_endtag(self, tag):
        if tag in self._SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag == "a" and self._open is not None:
            self._open.end = len(self.texts)
            self.anchors.append(self._open)
            self._open = None

    def handle_data(self, data):
        if self._skip:
            return
        value = _clean(data)
        if not value:
            return
        self.texts.append(value)
        if self._open is not None:
            self._open.texts.append(value)


def _tokenize(html: str) -> _Tokenizer:
    tok = _Tokenizer()
    tok.feed(html or "")
    tok.close()
    return tok


def _query_param(url: str, name: str) -> str | None:
    try:
        values = parse_qs(urlparse(url).query).get(name)
    except ValueError:
        return None
    return unquote(values[0]) if values else None


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def _host_is(url: str, *domains: str) -> bool:
    host = _host(url)
    return any(host == d or host.endswith("." + d) for d in domains)


_LOCATION_RE = re.compile(r"^[^,]{2,60}, [^,]{2,60}$")


def _looks_location(value: str) -> bool:
    return bool(_LOCATION_RE.match(value or ""))


# ── Parsers por portal (funciones puras: HTML → ofertas) ────────────────────
# Cada oferta: {"title", "company", "location", "url", "posted_text"}

def clean_location(value: str | None) -> str:
    """"YPF · Neuquén, Neuquén" → "Neuquén, Neuquén" (Indeed pega la empresa adelante)."""
    return re.split(r"\s+[·•|]\s+", _clean(value))[-1].strip()


def _offer(title, company="", location="", url=None, posted_text="") -> dict:
    return {
        "title": _clean(title)[:300],
        "company": (_clean(company) or "Confidencial")[:200],
        "location": clean_location(location)[:200],
        "url": url or None,
        "posted_text": _clean(posted_text)[:100],
    }


_BUMERAN_CTA = {"postularme", "postulación rápida", "postulacion rapida"}
# Etiquetas que Bumeran pone ARRIBA de "Publicado…" (no son el puesto).
_BUMERAN_BADGES = {"nuevo", "nueva", "destacado", "destacada", "urgente", "patrocinado",
                   "recomendado", "postulado", "visto"}


def parse_bumeran(html: str, subject: str = "") -> list[dict]:
    """Cada aviso es un link que envuelve: [Nuevo], Publicado…, puesto, empresa,
    lugar, jornada, modalidad… y el botón "Postularme" / "Postulación rápida".

    El puesto es lo primero DESPUÉS de "Publicado…": las etiquetas como "Nuevo"
    van antes y no se toman como puesto."""
    offers = []
    for a in _tokenize(html).anchors:
        if not any(t.lower() in _BUMERAN_CTA for t in a.texts):
            continue
        posted_idx = next((i for i, t in enumerate(a.texts) if t.lower().startswith("publicado")), None)
        posted = a.texts[posted_idx] if posted_idx is not None else ""
        after = a.texts[posted_idx + 1:] if posted_idx is not None else a.texts
        rest = [t for t in after
                if t.lower() not in _BUMERAN_CTA and _plain(t) not in _BUMERAN_BADGES]
        if not rest:
            continue
        title = rest[0]
        if len(rest) >= 2 and _looks_location(rest[1]) and not (len(rest) >= 3 and _looks_location(rest[2])):
            company, location = "", rest[1]  # aviso confidencial (sin empresa)
        else:
            company = rest[1] if len(rest) >= 2 else ""
            location = rest[2] if len(rest) >= 3 and _looks_location(rest[2]) else ""
        offers.append(_offer(title, company, location, a.href or None, posted))
    return offers


# Código de provincia de los avisos de Halliburton ("Neuquen, Q, AR, 8300").
_AR_PROVINCE_CODE = {
    "Q": "Neuquén", "R": "Río Negro", "U": "Chubut", "Z": "Santa Cruz", "M": "Mendoza",
    "L": "La Pampa", "B": "Buenos Aires", "C": "Capital Federal", "X": "Córdoba",
    "S": "Santa Fe", "A": "Salta", "V": "Tierra del Fuego",
}


_HAL_TAIL = re.compile(r"^(?P<city>[^,]+),\s*(?P<prov>[A-Z]{1,2}),\s*AR\b")


def _split_halliburton(label: str) -> tuple[str, str]:
    """Texto del link → (puesto, lugar). Formatos vistos (dic. 2026):

    "Argentina - Neuquén - Wireline Engineer Sr - Wireline and Perforating - Neuquen, Q, AR, 8300"
    "Argentina - Neuquen: Field Professional II MWD - Sperry Drilling - Neuquen, Q, AR, 8300"
    "BD10-ESG-Fld Svc Rep-Fluid Perf III - Neuquen, Q, AR, 8300"   (sin "Argentina -")
    """
    parts = [p.strip() for p in label.split(" - ") if p.strip()]
    city, province = "", None
    tail = _HAL_TAIL.match(parts[-1]) if parts else None
    if tail and len(parts) >= 2:
        parts = parts[:-1]
        city = tail.group("city").strip()
        province = _AR_PROVINCE_CODE.get(tail.group("prov").upper())
    if parts and parts[0].lower() == "argentina":
        parts = parts[1:]
        if parts and ":" in parts[0]:
            # "Neuquen: Field Professional II MWD" → ciudad + comienzo del puesto
            head_city, head_title = (x.strip() for x in parts[0].split(":", 1))
            city = head_city or city
            parts = ([head_title] if head_title else []) + parts[1:]
        elif len(parts) >= 2 and (not city or _plain(parts[0]) == _plain(city)):
            city = parts[0]  # tiene los acentos bien puestos ("Neuquén")
            parts = parts[1:]
    title = " - ".join(parts) or label
    location = f"{city}, {province}" if city and province else city
    return title, location


def parse_halliburton(html: str, subject: str = "") -> list[dict]:
    """Links con class "agentjoblink" (formatos en _split_halliburton)."""
    offers = []
    for a in _tokenize(html).anchors:
        if "agentjoblink" not in (a.attrs.get("class") or "") or not a.texts:
            continue
        title, location = _split_halliburton(" ".join(a.texts))
        url = a.href if a.href.startswith("http") else None
        offers.append(_offer(title, "Halliburton", location, url))
    return offers


def parse_slb(html: str, subject: str = "") -> list[dict]:
    """Tarjeta: puesto, lugar, "Relevant Skills"…, botón "Apply Now". El link real
    viene en el parámetro `n` del link de rastreo (se lee, no se abre)."""
    tok = _tokenize(html)
    offers = []
    prev_end = 0
    for a in tok.anchors:
        if " ".join(a.texts).lower() != "apply now":
            continue
        start = a.end - len(a.texts)
        card = tok.texts[prev_end:start]
        prev_end = a.end
        cut = next((i for i, t in enumerate(card) if t.lower() == "relevant skills"), len(card))
        head = [t for t in card[:cut] if not t.lower().startswith(("this job is a", "based on your", "slb careers"))]
        if not head:
            continue
        title = head[-2] if len(head) >= 2 else head[-1]
        location = head[-1] if len(head) >= 2 else ""
        real = _query_param(a.href, "n")
        url = real if real and _host_is(real, "eightfold.ai", "slb.com") else (a.href or None)
        offers.append(_offer(title, "SLB", location, url))
    return offers


def _baker_location(raw: str) -> str:
    # "(AR-COMODORO RIVADAVIA-AV HIPÓLITO IRIGOYEN 5551)" → "Comodoro Rivadavia"
    value = raw.strip().strip("()").strip()
    value = re.sub(r"^[A-Z]{2}-", "", value)
    return value.split("-")[0].strip().title()


def parse_baker(html: str, subject: str = "") -> list[dict]:
    """Links directos a Workday con el puesto; el lugar va después, entre paréntesis."""
    tok = _tokenize(html)
    offers = []
    for a in tok.anchors:
        if not (_host_is(a.href, "myworkdayjobs.com") and "/job/" in a.href) or not a.texts:
            continue
        after = tok.texts[a.end] if a.end < len(tok.texts) else ""
        location = _baker_location(after) if after.startswith("(") else ""
        offers.append(_offer(" ".join(a.texts), "Baker Hughes", location, a.href))
    return offers


def parse_computrabajo(html: str, subject: str = "") -> list[dict]:
    """Cada aviso es un link (de rastreo) con: puesto, empresa, [Empresa verificada],
    lugar, fecha. El link real viene en el parámetro `url`."""
    offers = []
    for a in _tokenize(html).anchors:
        real = _query_param(a.href, "url") if _host_is(a.href, "go.computrabajo.com") else a.href
        if not real or not _host_is(real, "computrabajo.com") or "/oferta-de-trabajo-" not in real:
            continue
        texts = [t for t in a.texts if "verificada" not in t.lower()]
        if not texts:
            continue
        url = real.split("?")[0]
        offers.append(_offer(
            texts[0],
            texts[1] if len(texts) >= 2 else "",
            texts[2] if len(texts) >= 3 else "",
            url,
            texts[3] if len(texts) >= 4 else "",
        ))
    return offers


def _split_indeed_subject(subject: str) -> tuple[str, str]:
    """"GESTOR SALA DE CONTROL en YPF" → ("GESTOR SALA DE CONTROL", "YPF").
    Se corta en el ÚLTIMO " en " (un puesto puede decir "Operario en planta")."""
    subject = _clean(subject)
    idx = subject.rfind(" en ")
    if idx <= 0:
        return subject, ""
    return subject[:idx].strip(), subject[idx + 4:].strip()


def parse_indeed(html: str, subject: str = "") -> list[dict]:
    """1 aviso por mail: puesto y empresa en el asunto; el lugar va en el cuerpo,
    después del link con el puesto y el nombre de la empresa."""
    title, company = _split_indeed_subject(subject)
    if not title:
        return []
    tok = _tokenize(html)
    target = _plain(title)
    url, location = None, ""
    for a in tok.anchors:
        if _plain(" ".join(a.texts)) != target:
            continue
        url = a.href or None
        following = tok.texts[a.end:a.end + 3]
        if following and company and _plain(following[0]) == _plain(company):
            following = following[1:]
        if following:
            # A veces viene junto: "YPF · Neuquén, Neuquén" → "Neuquén, Neuquén"
            candidate = clean_location(following[0])
            if _looks_location(candidate):
                location = candidate
        break
    return [_offer(title, company, location, url)]


_POSTED_RE = re.compile(r"^(hace |recien |publicado|nuevo$|nueva$|ayer$|hoy$)")


def _indeed_job_url(href: str) -> str | None:
    """Link de rastreo de Indeed → link fijo del aviso ("…/viewjob?jk=<id>").

    El de rastreo cambia en cada mail (tk=, qd=, bb=…); el número `jk` es el
    del aviso. Se arma sin abrir nada: así el mismo aviso de dos mails es el
    mismo link y no se duplica."""
    jk = _query_param(href, "jk")
    if not jk or not re.fullmatch(r"[0-9a-fA-F]{8,32}", jk):
        return None
    host = _host(href)
    base = host if host.endswith("indeed.com") else "ar.indeed.com"
    return f"https://{base}/viewjob?jk={jk.lower()}"


def parse_indeed_jobalert(html: str, subject: str = "") -> list[dict]:
    """Alerta de empleo (donotreply@jobalert.indeed.com, dic. 2026): de 1 a 8
    avisos. Cada uno es un link con `jk=` y el puesto; después vienen la empresa,
    el lugar y la antigüedad ("hace 4 días", "Recién publicado"). El asunto
    nombra un solo aviso: no se usa."""
    tok = _tokenize(html)
    offers, seen = [], set()
    for a in tok.anchors:
        url = _indeed_job_url(a.href)
        title = " ".join(a.texts).strip()
        if not url or not title or url in seen:
            continue
        seen.add(url)
        following = [t for t in tok.texts[a.end:a.end + 6] if t.strip()]
        company, location, posted = "", "", ""
        rest = following[:]
        if rest and re.search(r"\s[·•]\s", rest[0]):
            # A veces viene junto: "YPF · Neuquén, Neuquén"
            company = re.split(r"\s+[·•]\s+", _clean(rest[0]))[0]
        elif rest and not _looks_location(clean_location(rest[0])):
            company = rest.pop(0)
        for t in rest[:3]:
            candidate = clean_location(t)
            if not location and _looks_location(candidate):
                location = candidate
            elif not posted and _POSTED_RE.match(_plain(t)):
                posted = t
        offers.append(_offer(title, company, location, url, posted))
    return offers


def parse_slb_eightfold(html: str, subject: str = "") -> list[dict]:
    """Alerta de SLB desde noreply@eightfold.ai (dic. 2026): "N new job(s) for…".
    Cada aviso es un link a slb.eightfold.ai/careers/<id> con el puesto; el
    lugar es el texto siguiente ("Neuquen, Argentina")."""
    tok = _tokenize(html)
    offers, seen = [], set()
    for a in tok.anchors:
        if not _host_is(a.href, "slb.eightfold.ai"):
            continue
        match = re.search(r"/careers/(\d{6,})", urlparse(a.href).path)
        title = " ".join(a.texts).strip()
        if not match or not title or match.group(1) in seen:
            continue
        seen.add(match.group(1))
        after = tok.texts[a.end] if a.end < len(tok.texts) else ""
        location = after if _looks_location(after) else ""
        offers.append(_offer(title, "SLB", location, f"https://slb.eightfold.ai/careers/{match.group(1)}"))
    return offers


def parse_slb_any(html: str, subject: str = "") -> list[dict]:
    """SLB manda con dos formatos (careers.slb.com hasta nov. 2026, eightfold después)."""
    return parse_slb_eightfold(html, subject) or parse_slb(html, subject)


# "[Neuquen], AR" / "Neuquen, AR" al final del texto de jobs2web (PAE, Pluspetrol)
_J2W_TAIL = re.compile(r"^\[?(?P<city>[^\]\[,]+)\]?\s*,\s*AR$", re.I)


def _split_jobs2web(label: str) -> tuple[str, str]:
    """Texto del link de jobs2web → (puesto, lugar). Formatos vistos (dic. 2026):

    PAE:        "Ingeniero/a de Completion & Workover - Neuquén - [Neuquen], AR"
    Pluspetrol: "SSR REAL TIME DRILLING OPS ENGINEER - Argentina"
    """
    parts = [p.strip() for p in label.split(" - ") if p.strip()]
    city = ""
    if len(parts) >= 2:
        tail = _J2W_TAIL.match(parts[-1])
        if tail:
            city = tail.group("city").strip()
            parts = parts[:-1]
        elif _plain(parts[-1]) in ("argentina", "ar"):
            # Solo el país: el lugar queda "sin dato" (in_zone → None, no se
            # descarta). "Argentina" como lugar contaría como otra zona.
            parts = parts[:-1]
    if len(parts) >= 2 and city and _plain(parts[-1]) == _plain(city):
        city = parts[-1]  # tiene los acentos bien puestos ("Neuquén")
        parts = parts[:-1]
    return " - ".join(parts) or label, city


def _jobs2web_parser(company: str, splitter: Callable[[str], tuple[str, str]] = _split_jobs2web):
    """Las alertas de jobs2web (SAP SuccessFactors) son iguales en todas las
    empresas: links con class "agentjoblink". El link se guarda sin los
    parámetros (eid=, refid=… cambian en cada mail): queda el número del aviso,
    así la alerta diaria y la semanal del mismo puesto son la misma oferta."""
    def parse(html: str, subject: str = "") -> list[dict]:
        offers, seen = [], set()
        for a in _tokenize(html).anchors:
            if "agentjoblink" not in (a.attrs.get("class") or "") or not a.texts:
                continue
            url = a.href.split("?")[0] if a.href.startswith("http") else None
            if url in seen:
                continue
            seen.add(url)
            title, location = splitter(" ".join(a.texts))
            offers.append(_offer(title, company, location, url))
        return offers
    return parse


_WEATHERFORD_SKIP = {"see all opportunities", "unsubscribe", "view in browser", "click here"}


def parse_weatherford(html: str, subject: str = "") -> list[dict]:
    """"New job opportunities at Weatherford" (Oracle Cloud): cada puesto es un
    link de rastreo con el nombre. No trae el lugar ni un número de aviso."""
    offers, seen = [], set()
    for a in _tokenize(html).anchors:
        title = " ".join(a.texts).strip()
        if (not title or _plain(title) in _WEATHERFORD_SKIP or not _host_is(a.href, "oraclecloud.com")
                or _plain(title) in seen):
            continue
        seen.add(_plain(title))
        offers.append(_offer(title, "Weatherford", "", a.href))
    return offers


@dataclass(frozen=True)
class Portal:
    id: str
    name: str
    senders: tuple[str, ...]
    query: str                      # búsqueda de Gmail que trae SOLO las alertas
    subject_hints: tuple[str, ...]  # el asunto tiene que tener alguno (vacío = cualquiera)
    parser: Callable[[str, str], list[dict]]
    # Remitente → parser propio (cuando un portal manda con formatos distintos)
    sender_parsers: tuple[tuple[str, Callable[[str, str], list[dict]]], ...] = ()

    def parser_for(self, sender: str) -> Callable[[str, str], list[dict]]:
        address = parseaddr(sender or "")[1].lower()
        return dict(self.sender_parsers).get(address, self.parser)


_PAE_SENDER = "panenergyp-jobnotification@noreply12.jobs2web.com"
_PLUSPETROL_SENDER = "pluspetr02-jobnotification@noreply62.jobs2web.com"

PORTALS: tuple[Portal, ...] = (
    Portal("bumeran", "Bumeran", ("no_reply@bumeran.com",),
           '(from:no_reply@bumeran.com subject:"Postulate a")', ("postulate a",), parse_bumeran),
    Portal("halliburton", "Halliburton", ("halliburton-jobnotification@noreply.jobs2web.com",),
           "(from:halliburton-jobnotification@noreply.jobs2web.com)", (), parse_halliburton),
    # SLB: hasta nov. 2026 careers.slb.com; desde dic. 2026 eightfold.ai.
    # confirm@eightfold.ai (códigos de verificación) no es alerta: queda afuera.
    Portal("slb", "SLB", ("careers@careers.slb.com", "noreply@eightfold.ai"),
           '((from:careers@careers.slb.com subject:"job is a match") OR '
           '(from:noreply@eightfold.ai subject:(new job)))',
           ("job is a match", "new job"), parse_slb_any),
    Portal("baker", "Baker Hughes", ("bakerhughes@myworkday.com",),
           '(from:bakerhughes@myworkday.com subject:"Job Alert")', ("job alert",), parse_baker),
    Portal("computrabajo", "Computrabajo", ("alertas@computrabajo.com", "empleos_ar@computrabajo.com"),
           "(from:alertas@computrabajo.com OR from:empleos_ar@computrabajo.com)", (), parse_computrabajo),
    # Indeed: match.indeed.com = 1 aviso "para tu perfil" (puesto en el asunto);
    # jobalert.indeed.com = alerta guardada con varios avisos (se lee el cuerpo).
    Portal("indeed", "Indeed", ("donotreply@match.indeed.com", "donotreply@jobalert.indeed.com"),
           "(from:donotreply@match.indeed.com OR from:donotreply@jobalert.indeed.com)", (), parse_indeed,
           sender_parsers=(("donotreply@jobalert.indeed.com", parse_indeed_jobalert),)),
    Portal("pae", "Pan American Energy", (_PAE_SENDER,), f"(from:{_PAE_SENDER})", (),
           _jobs2web_parser("Pan American Energy")),
    Portal("pluspetrol", "Pluspetrol", (_PLUSPETROL_SENDER,), f"(from:{_PLUSPETROL_SENDER})", (),
           _jobs2web_parser("Pluspetrol")),
    # El mismo remitente manda códigos, confirmaciones y rechazos: solo el asunto de alertas.
    Portal("weatherford", "Weatherford", ("weatherford.careers@weatherford.com",),
           '(from:weatherford.careers@weatherford.com subject:"new job opportunities")',
           ("new job opportunities",), parse_weatherford),
)


# Mails de un portal conocido que NO traen avisos: confirmación de que se creó
# la alerta, códigos, etc. (Indeed: "Se ha activado tu alerta para empleos de…").
_NOT_ALERT_SUBJECT = re.compile(
    r"se ha activado tu alerta|alerta (?:de empleo )?(?:creada|activada|confirmada)|"
    r"confirma(?:r)? tu (?:alerta|suscripcion|correo)|verify your email|your alert (?:has been|was) created")


def identify_portal(sender: str, subject: str) -> Portal | None:
    address = parseaddr(sender or "")[1].lower()
    if _NOT_ALERT_SUBJECT.search(_plain(subject)):
        return None  # no es una alerta con avisos: no se arma ninguna tarjeta
    for portal in PORTALS:
        if address in portal.senders:
            if portal.subject_hints and not any(h in _plain(subject) for h in portal.subject_hints):
                return None
            return portal
    return None


# ── Puntaje sin IA y zona ────────────────────────────────────────────────────

# (nombre que se muestra, patrón sobre el texto sin acentos). Incluye el
# equivalente en inglés porque Halliburton, SLB y Baker publican en inglés.
_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("petróleo", r"\bpetrol\w*|\boil\b"),
    ("gas", r"\bgas\b"),
    ("pulling", r"\bpulling\b"),
    ("workover", r"\bworkover\b"),
    ("torre", r"\btorre\b|\brig\b"),
    ("hidráulica", r"\bhidraul\w*|\bhydraulic\w*"),
    ("mantenimiento", r"\bmantenimiento\b|\bmaintenance\b"),
    ("instrumentación", r"\binstrument\w*"),
    ("automatización", r"\bautomatiz\w*|\bautomation\b"),
    ("HSE", r"\bhse\b|\bseguridad e higiene\b|\bhys\b|\bsafety\b"),
    # Campo / pozo
    ("operador de campo", r"\boperador(?:es)? de campo\b|\bfield (?:operat\w*|operador\w*|professional|"
                          r"specialist|technician|service\w*)\b|\bfld svc\b"),
    ("enganchador", r"\benganchador\w*|\bderrick\w*"),
    ("boca de pozo", r"\bboca de pozo\b|\bwellhead\b"),
    ("pozo", r"\bpozos?\b|\bwell\b"),
    ("tubulares", r"\btubular\w*|\btrs\b|\bcasing\b"),
    ("perforación", r"\bperforac\w*|\bdrilling\b|\bperforating\b"),
    ("flowback", r"\bflow ?back\b"),
    ("well testing", r"\bwell testing\b|\bensayo de pozo\w*"),
    ("coiled tubing", r"\bcoiled? tubing\b"),
    ("wireline", r"\bwireline\b|\bslickline\b"),
    ("well control", r"\bwell control\b|\bcontrol de pozo\w*"),
    ("choke / MPD", r"\bchoke\b|\bmpd\b|\bmanaged pressure\b"),
    ("MWD / DD", r"\bmwd\b|\blwd\b|\bdd\b|\bdirectional\b|\bdireccional\b"),
    ("fractura", r"\bfractur\w*|\bfrac\b|\bfracking\b|\bestimulacion\b|\bstimulation\b"),
    ("cementación", r"\bcementac\w*|\bcementing\b"),
    ("completación", r"\bcompletac\w*|\bcompletions?\b|\bterminacion\b"),
    ("snubbing", r"\bsnubbing\b"),
    ("fluidos", r"\bfluid\w*|\bbaroid\b"),
    ("yacimiento", r"\byacimiento\w*|\boilfield\b|\bupstream\b"),
    ("Vaca Muerta", r"\bvaca muerta\b"),
    ("Añelo", r"\banelo\b"),
    # Planta / mantenimiento
    ("producción", r"\bproduccion\b|\bproduction\b"),
    ("sala de control", r"\bsala de control\b|\bcontrol room\b"),
    ("mecánica", r"\bmecanic\w*|\bmechanic\w*"),
    ("electricidad", r"\belectric\w*|\belectromecanic\w*"),
    ("compresión", r"\bcompres\w*"),
    ("bombeo", r"\bbombeo\b|\bbombas?\b|\bpumps?\b|\bpumping\b"),
    ("neumática", r"\bneumatic\w*|\bpneumatic\w*"),
    ("válvulas", r"\bvalvul\w*|\bvalves?\b"),
    ("ductos", r"\bductos?\b|\boleoducto\w*|\bgasoducto\w*|\bpipelines?\b"),
    ("taller", r"\btaller\b|\bworkshop\b"),
    ("técnico", r"\btecnic[oa]s?\b|\btechnician\b"),
    ("inspección / calidad", r"\binspector\w*|\binspeccion\b|\bcalidad\b|\bqa ?qc\b"),
    ("energía", r"\benergia\b|\benergy\b"),
)


def keyword_hits(title: str | None) -> list[str]:
    value = _plain(title)
    return [name for name, pattern in _KEYWORDS if re.search(pattern, value)]


_ZONE_WORDS = offer_text.ZONE_WORDS


def in_zone(location: str | None, title: str | None = "") -> bool | None:
    """True = Neuquén / Río Negro; False = otra zona; None = no se sabe (se deja).
    Ver offer_text.in_zone (también mira si el puesto nombra otra ciudad)."""
    return offer_text.in_zone(location, title)


# ── Ajustes: etiquetas elegidas ──────────────────────────────────────────────

def _get_setting(db: Session, key: str) -> str | None:
    row = db.execute(text("SELECT value FROM system_settings WHERE key = :k"), {"k": key}).fetchone()
    return row[0] if row and row[0] else None


def _set_setting(db: Session, key: str, value: str) -> None:
    db.execute(text("""
        INSERT INTO system_settings (key, value) VALUES (:k, :v)
        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
    """), {"k": key, "v": value})


def is_alert_label(name: str | None) -> bool:
    return bool(name) and name.startswith(ALERT_LABEL_PREFIX) and '"' not in name


def get_selected_labels() -> list[dict]:
    with Session(engine) as db:
        raw = _get_setting(db, _SETTING_LABELS)
    try:
        labels = json.loads(raw) if raw else []
    except json.JSONDecodeError:
        return []
    # Defensa extra: aunque algo raro se haya guardado, nunca se lee otra etiqueta.
    return [l for l in labels if isinstance(l, dict) and l.get("id") and is_alert_label(l.get("name"))]


def _available_labels(service) -> list[dict]:
    resp = service.users().labels().list(userId="me").execute()
    labels = [
        {"id": l["id"], "name": l["name"]}
        for l in resp.get("labels", [])
        if l.get("type") == "user" and is_alert_label(l.get("name"))
    ]
    return sorted(labels, key=lambda l: l["name"].lower())


def save_selected_labels(label_ids: list[str]) -> list[dict]:
    """Guarda las etiquetas elegidas. Solo acepta etiquetas de alertas que existan."""
    from modules import gmail_service

    service = gmail_service._build_service()
    available = {l["id"]: l for l in _available_labels(service)}
    chosen = [available[i] for i in dict.fromkeys(label_ids) if i in available]
    with Session(engine) as db:
        _set_setting(db, _SETTING_LABELS, json.dumps(chosen, ensure_ascii=False))
        db.commit()
    return chosen


def _labels_query(labels: list[dict]) -> str:
    return " OR ".join(f'label:"{l["name"]}"' for l in labels)


def _portals_query() -> str:
    return " OR ".join(p.query for p in PORTALS)


def get_status() -> dict:
    """Para el panel "Etiquetas de Gmail": etiquetas disponibles, elegidas y
    fecha de la última alerta de cada portal (solo ID y fecha, sin abrir mails)."""
    from modules import gmail_service

    selected = get_selected_labels()
    try:
        service = gmail_service._build_service()
        available = _available_labels(service)
    except gmail_service.GmailAuthError:
        return {"connected": False, "available": [], "selected": selected, "portals": []}

    portals = []
    now = datetime.now(timezone.utc)
    for portal in PORTALS:
        last_at = None
        if selected:
            resp = service.users().messages().list(
                userId="me", q=f"({_labels_query(selected)}) {portal.query}", maxResults=1,
            ).execute()
            ids = [m["id"] for m in resp.get("messages", [])]
            if ids:
                meta = service.users().messages().get(userId="me", id=ids[0], format="minimal").execute()
                last_at = datetime.fromtimestamp(int(meta["internalDate"]) / 1000, tz=timezone.utc)
        days = (now - last_at).days if last_at else None
        portals.append({
            "id": portal.id,
            "name": portal.name,
            "last_alert_at": last_at.isoformat() if last_at else None,
            "days_since": days,
            "stale": days is None or days > STALE_ALERT_DAYS,
        })
    return {"connected": True, "available": available, "selected": selected, "portals": portals,
            "stale_days": STALE_ALERT_DAYS}


# ── Lectura ──────────────────────────────────────────────────────────────────

def _find_part(payload: dict, mime: str) -> str | None:
    if (payload.get("mimeType") or "").lower() == mime and payload.get("body", {}).get("data"):
        data = payload["body"]["data"]
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
    for part in payload.get("parts") or []:
        found = _find_part(part, mime)
        if found:
            return found
    return None


def _gmail_link(message_id: str, account: str) -> str:
    base = "https://mail.google.com/mail/"
    return f"{base}?authuser={account}#all/{message_id}" if account else f"{base}u/0/#all/{message_id}"


def short_label(name: str | None) -> str:
    return (name or "").removeprefix(ALERT_LABEL_PREFIX).strip(" /") or (name or "")


def _store_offer(db: Session, offer: dict, meta: dict) -> str:
    """Guarda una oferta de Gmail. Devuelve 'new', 'merged' (ya estaba la de
    internet: queda una sola tarjeta con los dos sellos) o 'known'."""
    from modules.job_search import dedupe_key, url_key

    dkey = dedupe_key(offer["company"], offer["title"])
    ukey = url_key(offer["url"])
    existing = db.execute(text("""
        SELECT id, origin FROM job_offers
        WHERE dedupe_key = :dkey OR (CAST(:ukey AS TEXT) IS NOT NULL AND url_key = :ukey)
        ORDER BY id LIMIT 1
    """), {"dkey": dkey, "ukey": ukey}).fetchone()
    if existing:
        if existing[1] == "internet":
            db.execute(text("""
                UPDATE job_offers SET origin = 'both', gmail_message_id = :mid, gmail_label = :label,
                       gmail_url = :gurl, mail_link = COALESCE(mail_link, :mlink), updated_at = :now
                WHERE id = :id
            """), {"id": existing[0], "mid": meta["message_id"], "label": meta["label"],
                   "gurl": meta["gmail_url"], "mlink": offer["url"] if ukey else None,
                   "now": meta["run_at"]})
            return "merged"
        return "known"
    hits = keyword_hits(offer["title"])
    row = db.execute(text("""
        INSERT INTO job_offers (title, company, location, source, url, url_key, dedupe_key, posted_text,
                                score, keyword_score, ai_evaluated, origin, gmail_message_id, gmail_label,
                                gmail_url, url_verified, status, search_run_at, created_at, updated_at)
        VALUES (:title, :company, :location, :source, :url, :ukey, :dkey, :posted,
                NULL, :kscore, FALSE, 'gmail', :mid, :label,
                :gurl, FALSE, 'result', :run_at, :run_at, :run_at)
        ON CONFLICT DO NOTHING
        RETURNING id
    """), {
        "title": offer["title"], "company": offer["company"], "location": offer["location"],
        "source": meta["portal"], "url": offer["url"] if ukey else None, "ukey": ukey, "dkey": dkey,
        "posted": offer["posted_text"], "kscore": len(hits), "mid": meta["message_id"],
        "label": meta["label"], "gurl": meta["gmail_url"], "run_at": meta["run_at"],
    }).fetchone()
    return "new" if row else "known"


def _list_ids(service, query: str, limit: int = 2000) -> list[str]:
    """IDs de los mails que coinciden (más nuevos primero). No abre ninguno."""
    ids: list[str] = []
    page_token = None
    while len(ids) < limit:
        resp = service.users().messages().list(
            userId="me", q=query, maxResults=100, pageToken=page_token,
        ).execute()
        ids += [m["id"] for m in resp.get("messages", [])]
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return ids[:limit]


def summarize_ignored(items: list[dict]) -> list[dict]:
    """[{sender, subject}] → agrupado por remitente: [{sender, subject, count}]
    (el asunto es el del mail más nuevo). Función pura, para los tests."""
    grouped: dict[str, dict] = {}
    for item in items:
        sender = parseaddr(item.get("sender") or "")[1].lower() or (item.get("sender") or "?")
        entry = grouped.setdefault(sender, {"sender": sender, "subject": _clean(item.get("subject"))[:120],
                                            "count": 0})
        entry["count"] += 1
    return sorted(grouped.values(), key=lambda e: -e["count"])


_SETTING_IGNORED_SEEN = "gmail_alerts_ignored_seen"  # IDs de mails ignorados ya avisados (solo IDs)


def _load_ignored_seen() -> set[str]:
    with Session(engine) as db:
        row = db.execute(text("SELECT value FROM system_settings WHERE key = :k"),
                         {"k": _SETTING_IGNORED_SEEN}).fetchone()
    try:
        return set(json.loads(row[0])) if row and row[0] else set()
    except (TypeError, ValueError):
        return set()


def _save_ignored_seen(ids: list[str]) -> None:
    with Session(engine) as db:
        db.execute(text("""
            INSERT INTO system_settings (key, value) VALUES (:k, :v)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
        """), {"k": _SETTING_IGNORED_SEEN, "v": json.dumps(ids[:1000])})
        db.commit()


def _ignored_mails(service, selected: list[dict], after: str, matched: set[str]) -> dict:
    """Mails de las etiquetas elegidas que no son de un portal conocido (o son
    de un portal, pero no una alerta: códigos, "resumen semanal"…).

    Solo se piden el remitente y el asunto (format=metadata) de los
    MAX_IGNORED_DETAILS más nuevos: el cuerpo no se descarga."""
    from modules import application_mails

    labeled = _list_ids(service, f"({_labels_query(selected)}) {after}")
    # Los avisos de postulación ("recibimos tu postulación") los lee
    # application_mails: no son "mails que no se usaron".
    applications = set(_list_ids(service, f"({_labels_query(selected)}) ({application_mails.gmail_query()}) {after}"))
    all_ignored = [mid for mid in labeled if mid not in matched and mid not in applications]
    # Solo se avisan los NUEVOS: antes se repetían los mismos 8 en cada búsqueda.
    seen = _load_ignored_seen()
    ignored = [mid for mid in all_ignored if mid not in seen]
    items = []
    for mid in ignored[:MAX_IGNORED_DETAILS]:
        meta = service.users().messages().get(
            userId="me", id=mid, format="metadata", metadataHeaders=["From", "Subject"],
        ).execute()
        headers = {h["name"].lower(): h["value"] for h in meta.get("payload", {}).get("headers", [])}
        items.append({"sender": headers.get("from", ""), "subject": headers.get("subject", "")})
    _save_ignored_seen(all_ignored)  # los que salen de la ventana de 30 días se olvidan solos
    return {"ignored": len(ignored), "ignored_before": len(all_ignored) - len(ignored),
            "ignored_senders": summarize_ignored(items)}


def read_alerts(run_at: datetime | None = None) -> dict:
    """Lee las alertas de las etiquetas elegidas y guarda las ofertas.

    Siempre mira los últimos WINDOW_DAYS días (ventana fija) y saltea por ID los
    mails ya procesados: un mail viejo que se etiqueta más tarde igual se lee.
    Como mucho MAX_MAILS_PER_SEARCH mails por búsqueda (los más nuevos primero):
    si quedan más, siguen la próxima vez.

    También cuenta los mails de esas etiquetas que NO son de un portal conocido
    (solo remitente y asunto, sin abrirlos) para avisar que se ignoraron.
    """
    from modules import gmail_service

    run_at = run_at or now_utc()
    selected = get_selected_labels()
    if not selected:
        return {"skipped": "no_labels"}
    label_names = {l["id"]: l["name"] for l in selected}

    since = run_at - timedelta(days=WINDOW_DAYS)
    after = f"after:{int(since.timestamp())}"

    service = gmail_service._build_service()
    account = gmail_service.get_profile_email()
    query = f"({_labels_query(selected)}) ({_portals_query()}) {after}"

    # 1) IDs que coinciden (sin abrir nada) y cuáles faltan procesar
    matched = _list_ids(service, query)
    with Session(engine) as db:
        done = {r[0] for r in db.execute(
            text("SELECT message_id FROM gmail_alert_messages WHERE message_id = ANY(:ids)"),
            {"ids": matched},
        ).fetchall()} if matched else set()
    pending = [mid for mid in matched if mid not in done]
    new_ids = pending[:MAX_MAILS_PER_SEARCH]
    truncated = len(pending) > MAX_MAILS_PER_SEARCH

    summary = {"mails_read": 0, "offers_found": 0, "new": 0, "merged": 0, "already_known": 0,
               "other_zone": 0, "unreadable": 0, "excluded": 0, "truncated": truncated, "labels": len(selected),
               "pending_after": max(len(pending) - MAX_MAILS_PER_SEARCH, 0), "window_days": WINDOW_DAYS}
    try:
        summary.update(_ignored_mails(service, selected, after, set(matched)))
    except Exception as exc:  # el aviso es informativo: nunca corta la búsqueda
        print(f"[gmail_alerts] No se pudieron contar los mails ignorados: {exc!r}")

    # 2) Cada mail nuevo: parser del portal → ofertas (nada sale del servidor)
    with Session(engine) as db:
        excluded_entries = exclusions.load(db, use_cache=False)
        for mid in new_ids:
            msg = service.users().messages().get(userId="me", id=mid, format="full").execute()
            payload = msg.get("payload", {})
            headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
            subject = headers.get("subject", "")
            portal = identify_portal(headers.get("from", ""), subject)
            mail_date = datetime.fromtimestamp(int(msg.get("internalDate", "0")) / 1000, tz=timezone.utc)
            label = next((label_names[l] for l in msg.get("labelIds", []) if l in label_names), None)
            meta = {"message_id": mid, "label": label, "gmail_url": _gmail_link(mid, account),
                    "portal": portal.name if portal else "", "run_at": run_at}

            found = 0
            if portal:
                summary["mails_read"] += 1
                html = _find_part(payload, "text/html") or ""
                try:
                    parser = portal.parser_for(headers.get("from", ""))
                    offers = parser(html, subject) if html else []
                except Exception as exc:  # un formato raro no corta la búsqueda
                    print(f"[gmail_alerts] No se pudo leer un mail de {portal.name}: {exc!r}")
                    offers = []
                found = len(offers)
                summary["offers_found"] += found
                if not offers:
                    # El portal cambió el formato: igual se muestra, con "Ver mail"
                    summary["unreadable"] += 1
                    offers = [_offer(subject or f"Alerta de {portal.name}", portal.name, "", None,
                                     "No se pudo leer el mail: abrilo con «Ver mail»")]
                for offer in offers:
                    if in_zone(offer["location"], offer["title"]) is False:
                        summary["other_zone"] += 1
                        continue
                    if exclusions.match_company(excluded_entries, offer["company"], url=offer["url"]):
                        summary["excluded"] += 1  # empresa excluida: ni se guarda
                        continue
                    result = _store_offer(db, offer, meta)
                    summary[{"new": "new", "merged": "merged", "known": "already_known"}[result]] += 1

            db.execute(text("""
                INSERT INTO gmail_alert_messages (message_id, portal, label_name, mail_date, offers_found)
                VALUES (:mid, :portal, :label, :date, :found)
                ON CONFLICT (message_id) DO NOTHING
            """), {"mid": mid, "portal": portal.id if portal else None, "label": label,
                   "date": mail_date, "found": found})

        if not truncated:
            _set_setting(db, _SETTING_LAST_COMPLETE, run_at.isoformat())
        db.commit()
    return summary
