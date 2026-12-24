"""Reglas de texto de las ofertas, SIN IA: normalizar, zona y "núcleo" del puesto.

Lo usan la búsqueda por internet (job_search) y la de alertas de Gmail
(gmail_alerts) para deduplicar igual en los dos lados.
"""
from __future__ import annotations

import re
import unicodedata


def plain(value: str | None) -> str:
    """Minúsculas, sin acentos ni signos, espacios simples. "Operario/a" → "operario"."""
    decomposed = unicodedata.normalize("NFKD", value or "")
    no_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()
    no_gender = re.sub(r"(?<=[a-z])\s*/\s*(?:a|o|as|os|e|es)\b", "", no_accents)
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", no_gender)).strip()


# ── Zona ─────────────────────────────────────────────────────────────────────

ZONE_WORDS = (
    "neuquen", "rio negro", "anelo", "plottier", "centenario", "cutral co", "plaza huincul",
    "rincon de los sauces", "zapala", "chos malal", "junin de los andes", "san martin de los andes",
    "villa la angostura", "vaca muerta", "senillosa", "cipolletti", "allen", "general roca",
    "gral roca", "villa regina", "catriel", "cinco saltos", "fernandez oro", "bariloche",
    "viedma", "choele choel", "el bolson", "sierra grande", "san antonio oeste", "chichinales",
)

# Lugares de OTRA zona que suelen aparecer en el puesto ("Operario de Logística
# en San Justo"). Solo se usan cuando el aviso no dice nada de Neuquén / Río Negro.
OUTSIDE_PLACES = (
    # provincias y ciudades grandes
    "buenos aires", "caba", "capital federal", "gba", "amba", "cordoba", "santa fe", "rosario",
    "mendoza", "san juan", "san luis", "tucuman", "salta", "jujuy", "chubut", "comodoro rivadavia",
    "trelew", "puerto madryn", "santa cruz", "caleta olivia", "rio gallegos", "la pampa",
    "santa rosa", "entre rios", "parana", "misiones", "posadas", "corrientes", "chaco",
    "resistencia", "formosa", "santiago del estero", "catamarca", "la rioja", "tierra del fuego",
    "ushuaia", "rio grande", "mar del plata", "la plata", "bahia blanca", "malargue",
    # conurbano bonaerense
    "san justo", "la matanza", "isidro casanova", "burzaco", "avellaneda", "berazategui",
    "quilmes", "lanus", "lomas de zamora", "florencio varela", "almirante brown", "ezeiza",
    "moron", "merlo", "moreno", "ituzaingo", "hurlingham", "castelar", "haedo", "ramos mejia",
    "san isidro", "vicente lopez", "olivos", "munro", "tigre", "pacheco", "pilar", "escobar",
    "garin", "tortuguitas", "campana", "zarate", "san fernando", "san miguel", "jose c paz",
    "malvinas argentinas", "tres de febrero", "caseros", "san martin buenos aires",
    "zona sur", "zona norte", "zona oeste",
)


def _has_any(blob: str, words) -> bool:
    return any(f" {w} " in blob for w in words)


def in_zone(location: str | None, title: str | None = "") -> bool | None:
    """True = Neuquén / Río Negro; False = otra zona; None = no se sabe (se deja).

    Si el lugar viene vacío pero el puesto nombra otra ciudad ("… en San Justo"),
    también es otra zona.
    """
    loc, ttl = plain(location), plain(title)
    blob = f" {loc} {ttl} "
    if _has_any(blob, ZONE_WORDS):
        return True
    if loc:
        return False
    if _has_any(f" {ttl} ", OUTSIDE_PLACES):
        return False
    return None


# ── Núcleo del puesto (para deduplicar) ─────────────────────────────────────

# Siglas que un portal escribe y otro desarrolla.
ACRONYMS = {
    "trs": "tubular running services",
    "ct": "coiled tubing",
    "wo": "workover",
    "mpd": "managed pressure drilling",
}

# Palabras que no cambian el puesto: lugar, país, relleno.
_FILLER = {"argentina", "provincia", "prov", "pcia", "zona", "en"}


def core_title(title: str | None) -> str:
    """El puesto sin lo que cambia de un portal a otro.

    "Field Operador 2 - TRS (Servicios de Bajada de Tubulares en Boca de Pozo)"
    y "Field Operador 2 - Tubular Running Services" → "field operador 2 tubular running services".
    "Operario/a de Taller Plottier, Neuquén" → "operario de taller".
    """
    no_parens = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", title or "")
    value = f" {plain(no_parens)} "
    for place in sorted(ZONE_WORDS, key=len, reverse=True):
        value = value.replace(f" {place} ", " ")
    words = [ACRONYMS.get(w, w) for w in value.split() if w not in _FILLER]
    # "de" suelto al final (quedó de "… en Plottier de Neuquén")
    while words and words[-1] in {"de", "en", "y", "a"}:
        words.pop()
    core = " ".join(words).strip()
    return core or plain(title)


# La misma empresa con otro nombre según el portal (SLB en su alerta,
# "Schlumberger" en Indeed). Clave = 1ra palabra sin acentos → la que se usa.
COMPANY_ALIASES = {
    "schlumberger": "slb",
    "pan": "pae",            # Pan American Energy
    "panamerican": "pae",
    "helmerich": "hp",       # Helmerich & Payne / H&P
}


def company_key(company: str | None) -> str:
    """1ra palabra de la empresa (sin paréntesis ni acentos), con los alias:
    "Schlumberger" y "SLB" → "slb"; "H&P" y "Helmerich & Payne (H&P)" → "hp"."""
    words = plain(re.sub(r"\(.*?\)", " ", company or "")).split()
    if not words:
        return ""
    if words[:2] == ["h", "p"]:
        return "hp"
    return COMPANY_ALIASES.get(words[0], words[0])
