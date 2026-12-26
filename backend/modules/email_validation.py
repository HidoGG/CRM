"""Validación de los emails que detecta el importador (fotos, PDF, Excel).

El OCR inventa dominios (hallburton.com, gmai.com, omail.com, tsh.com.an…) y
el 38 % de lo importado desde fotos rebotaba. Antes de confirmar, cada email se
revisa contra:
  1. los registros MX del dominio (¿ese dominio recibe correo?);
  2. los dominios que ya funcionan en contactos sin rebote + los públicos
     (gmail.com, hotmail.com…), para sugerir "¿Quisiste decir …?";
  3. los emails existentes, para marcar casi-duplicados.

Las sugerencias son AVISOS: nunca se corrige nada solo.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

from modules.send_rules import PUBLIC_DOMAINS

# Bases de dominios públicos (y sus errores típicos de OCR): nunca son empresas.
PUBLIC_DOMAIN_BASES = frozenset({
    "gmail", "googlemail", "hotmail", "outlook", "live", "yahoo", "icloud",
    "fibertel", "speedy", "arnet",
})


def levenshtein(a: str, b: str) -> int:
    """Cantidad mínima de letras a cambiar/agregar/borrar para pasar de a a b."""
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def looks_like_public_domain(domain: str) -> bool:
    """gmail.com, hotmail.com.ar… y también sus errores de OCR (gmai.com, omail.com)."""
    domain = (domain or "").lower().strip()
    if domain in PUBLIC_DOMAINS:
        return True
    base = domain.split(".", 1)[0]
    return any(levenshtein(base, pub) <= 1 for pub in PUBLIC_DOMAIN_BASES if abs(len(pub) - len(base)) <= 1)


@lru_cache(maxsize=4096)
def domain_accepts_mail(domain: str) -> bool | None:
    """True: el dominio tiene servidor de correo (MX, o A como respaldo).
    False: el dominio no existe o no recibe correo. None: no se pudo verificar."""
    try:
        import dns.exception
        import dns.resolver
    except ImportError:
        return None
    resolver = dns.resolver.Resolver()
    resolver.lifetime = 4.0
    try:
        resolver.resolve(domain, "MX")
        return True
    except dns.resolver.NXDOMAIN:
        return False
    except dns.resolver.NoAnswer:
        try:
            resolver.resolve(domain, "A")  # sin MX, el correo va al registro A
            return True
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            return False
        except Exception:
            return None
    except (dns.exception.Timeout, dns.resolver.NoNameservers):
        return None
    except Exception:
        return None


def check_domains(domains: set[str]) -> dict[str, bool | None]:
    """Consulta varios dominios en paralelo (cada uno tarda hasta 4 s)."""
    if not domains:
        return {}
    ordered = sorted(domains)
    with ThreadPoolExecutor(max_workers=8) as pool:
        return dict(zip(ordered, pool.map(domain_accepts_mail, ordered)))


def suggest_domain(domain: str, known: dict[str, int]) -> str | None:
    """Dominio conocido más parecido (a 1 o 2 letras de distancia).
    known = {dominio: cantidad de contactos que lo usan sin rebote}."""
    domain = (domain or "").lower().strip()
    if not domain or domain in known or len(domain) < 6:
        return None
    best, best_d = None, 3
    for k, count in known.items():
        if abs(len(k) - len(domain)) > 2:
            continue
        d = levenshtein(domain, k)
        if d < best_d or (d == best_d and best is not None and count > known[best]):
            best, best_d = k, d
    return best if best_d <= 2 else None


def _mailbox_key(local: str) -> str:
    return re.sub(r"[._\-+]", "", (local or "").lower())


def similar_mailboxes(email: str, existing_emails) -> list[str]:
    """Casillas YA cargadas del mismo dominio con un usuario casi igual:
    igual sin puntos/guiones ("recepcioncvnqn" = "recepcioncv.nqn") o a una
    letra de distancia (6+ letras). Solo para AVISAR: nunca se unen ni se
    destildan. Función pura, con tests."""
    email = (email or "").strip().lower()
    local, _, dom = email.partition("@")
    if not dom:
        return []
    key = _mailbox_key(local)
    out = []
    for other in sorted({(e or "").strip().lower() for e in existing_emails}):
        o_local, _, o_dom = other.partition("@")
        if o_dom != dom or other == email:
            continue
        o_key = _mailbox_key(o_local)
        if o_key == key or (min(len(key), len(o_key)) >= 6 and levenshtein(o_key, key) <= 1):
            out.append(other)
    return out


def validate_candidates(candidates: list[dict], known_domains: dict[str, int],
                        existing_emails: set[str], mx: dict[str, bool | None] | None = None,
                        bounced_domains: dict[str, int] | None = None) -> list[dict]:
    """Agrega a cada candidato `warnings` (lista de textos) y `suggested_email`.

    - Dominio que no recibe correo → aviso; si no hay sugerencia, 'invalid'.
    - Dominio parecido a uno conocido → "¿Quisiste decir …?" (y queda
      destildado si además el dominio no recibe correo).
    - Casi igual a un email existente → 'duplicate' (destildado).
    - Dominio público → la empresa queda vacía (nunca "Gmail").
    - Empresa con casillas que ya rebotaron (`bounced_domains`: dominio →
      cantidad) → aviso y destildado: el envío la mandaría a Revisar igual.
    `mx` se puede pasar ya calculado (tests); si no, se consulta.
    """
    known = dict(known_domains)
    for d in PUBLIC_DOMAINS:
        known[d] = max(known.get(d, 0), 10_000)  # los públicos siempre ganan

    by_local: dict[str, set[str]] = {}
    for e in existing_emails:
        local, _, dom = e.partition("@")
        if dom:
            by_local.setdefault(local, set()).add(dom)

    domains = {c["email"].split("@", 1)[1] for c in candidates
               if c.get("email") and "@" in c["email"]}
    if mx is None:
        unknown = {d for d in domains if d not in known}
        mx = check_domains(unknown)

    out = []
    for c in candidates:
        c = dict(c)
        warnings: list[str] = []
        suggested = None
        email = (c.get("email") or "").lower()
        if "@" in email and c.get("decision") not in ("invalid",):
            local, _, dom = email.partition("@")
            if looks_like_public_domain(dom):
                c["company"] = None
            status = True if dom in known else mx.get(dom)
            suggestion = suggest_domain(dom, known)
            if suggestion:
                suggested = f"{local}@{suggestion}"
                warnings.append(f"¿Quisiste decir {suggested}?")
            if status is False:
                warnings.insert(0, "El dominio no existe o no recibe correo: este mail va a rebotar.")
                if c.get("decision") == "approve":
                    c["decision"] = "pending" if suggestion else "invalid"
                    c["reason"] = "Dominio sin correo" + (f" — ¿{suggested}?" if suggestion else "")
            elif suggestion and c.get("decision") == "approve":
                # Un dominio mal escrito puede existir igual (registrado por
                # otro): el mail no rebota pero se pierde. Que decida Gabriel.
                c["decision"] = "pending"
                c["reason"] = f"Dominio parecido a uno conocido — ¿{suggested}?"
            elif status is None and dom not in known:
                warnings.append("No se pudo comprobar si el dominio recibe correo.")
            n_bounced = (bounced_domains or {}).get(dom, 0)
            if n_bounced and not looks_like_public_domain(dom):
                casillas = "otra casilla" if n_bounced == 1 else f"{n_bounced} casillas"
                warnings.append(f"De esta empresa ya rebotaron {casillas}: "
                                "puede que esta tampoco exista.")
                if c.get("decision") == "approve":
                    c["decision"] = "pending"
                    c["reason"] = f"La empresa ya rebotó {casillas}"
            near = next((f"{local}@{d}" for d in sorted(by_local.get(local, ()))
                         if d != dom and levenshtein(d, dom) <= 2), None)
            if near and c.get("decision") in ("approve", "pending"):
                c["decision"] = "duplicate"
                c["reason"] = f"Casi igual a un contacto existente: {near}"
            if near:
                warnings.append(f"Casi igual a un contacto que ya tenés: {near}")
            for twin in similar_mailboxes(email, existing_emails)[:3]:
                warnings.append(f"Ya tenés una casilla parecida en la misma empresa: {twin} "
                                "(¿es la misma escrita de otra forma?)")
        c["warnings"] = warnings
        c["suggested_email"] = suggested
        out.append(c)
    return out
