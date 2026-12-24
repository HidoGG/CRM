"""Empresas excluidas (tabla excluded_companies, migración 0021).

Una empresa excluida no recibe mails (regla de envío 'empresa_excluida') y sus
ofertas no se guardan ni se muestran en Búsquedas. Caso que la originó: H&P
(proceso avanzado: no escribirles ni ver sus avisos).

Dos tipos de entrada:
- 'nombre'  : se busca como palabras completas dentro del nombre de la empresa
              (normalizado con offer_text.plain: "Helmerich & Payne, Inc. (H&P)"
              → "helmerich payne inc h p"). Así "H&P" no choca con "HP Inc".
- 'dominio' : dominio del mail del contacto o host del link de la oferta
              (incluye subdominios: "hpidc.com" cubre "careers.hpidc.com").

Las funciones de comparación son puras (tests en tests/test_exclusions.py).
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from urllib.parse import urlparse

from sqlalchemy import text

from modules import offer_text

KINDS = ("nombre", "dominio")


@dataclass(frozen=True)
class Entry:
    kind: str
    value: str
    label: str = ""


def normalize(kind: str, raw: str | None) -> str:
    raw = (raw or "").strip()
    if kind == "dominio":
        value = raw.lower().removeprefix("@").removeprefix("www.")
        if "@" in value:
            value = value.split("@", 1)[1]
        if "://" in value:
            value = (urlparse(value).hostname or "").removeprefix("www.")
        return value.strip(" ./")
    return offer_text.plain(raw)


def _domain_matches(host: str, domain: str) -> bool:
    host = (host or "").lower().removeprefix("www.")
    return bool(host and domain) and (host == domain or host.endswith("." + domain))


def _name_matches(name: str | None, value: str) -> bool:
    plain = offer_text.plain(name)
    return bool(plain and value) and re.search(rf"(?<![a-z0-9]){re.escape(value)}(?![a-z0-9])", plain) is not None


def match_company(entries: list[Entry], company: str | None = None, email: str | None = None,
                  url: str | None = None) -> Entry | None:
    """La primera entrada que coincide con el nombre, el mail o el link; None si ninguna."""
    email_domain = (email or "").rsplit("@", 1)[1].lower() if email and "@" in email else ""
    try:
        url_host = (urlparse(url or "").hostname or "") if url else ""
    except ValueError:
        url_host = ""
    for e in entries:
        if e.kind == "nombre" and _name_matches(company, e.value):
            return e
        if e.kind == "dominio" and (_domain_matches(email_domain, e.value) or _domain_matches(url_host, e.value)):
            return e
    return None


# ── Base ─────────────────────────────────────────────────────────────────────

_CACHE: dict = {"at": 0.0, "entries": None}
_CACHE_SECONDS = 60


def load(session, use_cache: bool = True) -> list[Entry]:
    if use_cache and _CACHE["entries"] is not None and time.monotonic() - _CACHE["at"] < _CACHE_SECONDS:
        return _CACHE["entries"]
    try:
        rows = session.execute(text(
            "SELECT kind, value, COALESCE(label, value) FROM excluded_companies ORDER BY id"
        )).fetchall()
    except Exception as exc:  # tabla todavía no creada (migración pendiente): sin exclusiones
        print(f"[exclusions] No se pudo leer excluded_companies: {exc!r}")
        session.rollback()
        rows = []
    entries = [Entry(r[0], r[1], r[2]) for r in rows]
    _CACHE.update(at=time.monotonic(), entries=entries)
    return entries


def clear_cache() -> None:
    _CACHE.update(at=0.0, entries=None)


def list_entries(session) -> list[dict]:
    rows = session.execute(text(
        "SELECT id, kind, value, COALESCE(label, value), created_at FROM excluded_companies ORDER BY kind, label"
    )).fetchall()
    return [{"id": r[0], "kind": r[1], "value": r[2], "label": r[3],
             "created_at": r[4].isoformat() if r[4] else None} for r in rows]


def add_entry(session, kind: str, raw: str) -> dict:
    if kind not in KINDS:
        raise ValueError("Tipo inválido: 'nombre' o 'dominio'.")
    value = normalize(kind, raw)
    if len(value) < 2 or (kind == "dominio" and "." not in value):
        raise ValueError("Escribí un nombre de empresa o un dominio válido (ej. hpidc.com).")
    session.execute(text("""
        INSERT INTO excluded_companies (kind, value, label) VALUES (:k, :v, :l)
        ON CONFLICT (kind, value) DO NOTHING
    """), {"k": kind, "v": value, "l": raw.strip()[:120]})
    clear_cache()
    return {"kind": kind, "value": value, "label": raw.strip()}


def delete_entry(session, entry_id: int) -> None:
    session.execute(text("DELETE FROM excluded_companies WHERE id = :id"), {"id": entry_id})
    clear_cache()
