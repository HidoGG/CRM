"""Pestaña "Búsquedas": busca ofertas laborales con Gemini + Google Search.

Usa el SDK nuevo `google-genai` SOLO acá: el SDK viejo (`google-generativeai`,
que usa el Asistente en career_agent.py) no permite la herramienta de búsqueda
de Google con los modelos actuales. El Asistente no se toca.

Flujo de run_search():
1. Tres búsquedas cortas en paralelo con Google Search (solo Neuquén / Río Negro).
   Si Gemini no usó Google de verdad (grounding vacío) no se guarda nada.
2. Se resuelven los links de las fuentes que Google usó (grounding) a links reales.
3. Otra llamada (sin buscador, con el perfil completo) evalúa las ofertas encontradas
   en JSON con nota A–F. Si el link de una oferta coincide con una fuente real,
   el link queda 'confirmado'. Los demás se revisan con modules/offer_links (vencido /
   sin confirmar / portada o listado → el link pasa a url_previous).
4. Se descartan D/F, otras provincias y ofertas ya conocidas (cualquier estado).
5. Las nuevas se guardan con status='result'.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl, unquote, urlencode, urlparse

from sqlalchemy import text
from sqlmodel import Session

from modules.database import engine, now_utc, row_to_dict
from modules import exclusions, offer_links, offer_text, profile_claims
from modules.gabriel_profile import GABRIEL_PROFILE

_MODEL_NAME = os.getenv("JOB_SEARCH_GEMINI_MODEL") or os.getenv("CAREER_GEMINI_MODEL", "gemini-3.5-flash")

# Una sola búsqueda a la vez (evita doble click → doble costo).
_search_lock = threading.Lock()

# El "CV sugerido" sale de los CVs REALES subidos en Configuración (tabla
# cv_files). Antes era una lista fija con nombres que no existían.
def _cv_catalog(db) -> list[dict]:
    rows = db.execute(text(
        "SELECT id, original_name, comment FROM cv_files ORDER BY id"
    )).fetchall()
    return [{"id": int(r[0]), "original_name": r[1], "comment": r[2] or ""} for r in rows]


def _cv_catalog_text(cvs: list[dict]) -> str:
    if not cvs:
        return "CVS DISPONIBLES: ninguno (devolvé null en cv_id)."
    lines = [f'- id {c["id"]}: {c["original_name"]}' + (f' — {c["comment"]}' if c["comment"] else "")
             for c in cvs]
    return ("CVS DISPONIBLES (elegí el id del que mejor encaja con cada aviso; si ninguno "
            "encaja, null):\n" + "\n".join(lines))


def _pick_cv(item: dict, cvs: list[dict]) -> tuple[int | None, str | None]:
    """Valida el CV que eligió la IA: solo vale un id (o nombre) de la lista real."""
    by_id = {c["id"]: c for c in cvs}
    raw = item.get("cv_id")
    try:
        cv_id = int(raw) if raw is not None and str(raw).strip() != "" else None
    except (TypeError, ValueError):
        cv_id = None
    if cv_id in by_id:
        return cv_id, by_id[cv_id]["original_name"]
    name = str(item.get("cv_recomendado") or "").strip().lower()
    for c in cvs:
        if name and c["original_name"].lower() == name:
            return c["id"], c["original_name"]
    return None, None

_EVAL_PROMPT = """Sos un reclutador experto en Oil & Gas e industria de la Patagonia argentina.
Te paso resultados de búsquedas de Google con ofertas laborales. Tu tarea: EVALUAR cada oferta para
Gabriel Hidalgo con honestidad. NO agregues ofertas que no estén en los resultados que te paso.

PERFIL REAL DE GABRIEL (fuente única — no inventes nada fuera de esto):
""" + GABRIEL_PROFILE + """

━━━ ZONA ━━━
SOLO interesan ofertas en la provincia de Neuquén o Río Negro (Neuquén capital, Plottier, Añelo,
Rincón de los Sauces, Cutral Có, Centenario, Cipolletti, Allen, General Roca, Catriel, Vaca Muerta).
Si una oferta es de otra provincia, poné "provincia": "Otra".

━━━ ROLES OBJETIVO (en orden de prioridad) ━━━
1. Training Company Man / Técnico en formación para supervisión
2. Técnico de campo Oil & Gas con proyección
3. Operario de Pulling / Intervención de Pozos / Workover / Boca de pozo / Enganchador
4. Técnico industrial: mantenimiento, hidráulica, instrumentación, automatización
5. Cualquier otra que se ajuste al perfil

━━━ REGLAS DE EVALUACIÓN ━━━
DESCARTAR (nota F): exigen 3+ años de experiencia específica en supervisión / company man; puestos
Senior / Jefe / Gerente con experiencia previa en ese puesto como excluyente; exigen título de
ingeniero; 100% administrativos sin componente técnico.
Una nota D o F SIEMPRE necesita "cita_descarte": la frase del aviso que lo descarta, copiada
TEXTUALMENTE de los resultados (letra por letra). Un sistema automático la busca en el texto:
si no está, la nota sube a C. Si el aviso no dice algo concreto que lo descarte, la nota es C o más.
Un LUGAR nunca es motivo de D/F: si el puesto es en otra provincia, poné "provincia": "Otra".
SUMAN: Training / Trainee / Junior / Asistente / en formación; empresas con programas de carrera
(YPF, Tecpetrol, PAE, Shell, TotalEnergies, SLB, Halliburton, Weatherford); piden título técnico;
coinciden con sus certificaciones (BOP, Well Control, H2S) o con su habilitación para Enganchador.

Escala de nota:
A = encaja casi exacto, postular ya
B = buen encaje con 1-2 ajustes menores
C = encaje parcial, vale intentar con ajuste fuerte
D = gaps importantes
F = no aplica

Sé honesto: no infles la nota. Experiencia real de Gabriel en pozo: ~1 año y 3 meses (DLS),
en Comodoro Rivadavia: NUNCA digas que tiene experiencia en Vaca Muerta, Añelo o la Cuenca Neuquina.
No digas que cumple algo que no está en su perfil.

━━━ "CUMPLE" SOLO CON DATOS DEL PERFIL ━━━
Cada punto de "cumple" es un requisito DEL AVISO que el PERFIL de arriba respalda. En
"dato_del_perfil" copiá TEXTUALMENTE (letra por letra, de 2 a 12 palabras seguidas) la parte
del perfil que lo respalda. Un sistema automático verifica esa copia: si no está en el perfil,
el punto se descarta. Nunca uses como respaldo el texto del aviso ni lo que "suele" tener un
técnico. Si el aviso pide algo que el perfil NO menciona (ni a favor ni en contra), va en
"a_confirmar", no en "cumple" ni en "no_cumple". "no_cumple" es para lo que el perfil
claramente no tiene (ej. años de experiencia que no alcanza, título de ingeniero). Si además el
aviso dice que ese requisito es "excluyente" (u "obligatorio", "indispensable"), ponelo en
"excluyentes_no_cumple" (y no lo repitas en "no_cumple").
Los cursos de Gabriel son APROBADOS y no vencen: nunca digas "vigente", "al día", "renovado" ni
"actualizado" de un curso o certificación (ni en "cumple" ni en "razon"). Lo único "vigente" es
la licencia B1. Si el aviso pide un curso "vigente", poné el curso en "a_confirmar". Nunca digas que su categoría o puesto fue
"Enganchador" (era Peón Práctico Cat. IV habilitado, cubriendo el puesto) ni que fue técnico
hidráulico o de mantenimiento en Fluodinámica (fue Vendedor Técnico).

━━━ FORMATO DE RESPUESTA ━━━
Respondé SOLO con un array JSON (sin texto antes ni después), máximo 20 ofertas, así:
[
  {
    "empresa": "nombre o 'Confidencial'",
    "puesto": "título EXACTO del aviso, copiado tal cual: sin agregarle nivel (Trainee, Semi-Senior…), aclaraciones ni paréntesis que el aviso no tenga",
    "ubicacion": "localidad",
    "provincia": "Neuquén" | "Río Negro" | "Otra",
    "portal": "LinkedIn / Bumeran / ...",
    "url": "el link de la oferta copiado TAL CUAL de los resultados (no lo armes ni lo modifiques; '' si no hay)",
    "publicado": "fecha de publicación ORIGINAL del aviso si aparece; '' si solo está la fecha en que un sitio que junta avisos de otros (Jobeka, Jooble, Talent, Neuvoo, Trabajo.org…) lo copió",
    "score": "A" | "B" | "C" | "D" | "F",
    "cumple": [{"requisito": "requisito del aviso", "dato_del_perfil": "copia textual del perfil"}],
    "no_cumple": ["requisito clave que NO cumple", "..."],
    "excluyentes_no_cumple": ["requisito que el aviso marca como EXCLUYENTE / obligatorio y el perfil no tiene", "..."],
    "a_confirmar": ["requisito del aviso que el perfil no menciona", "..."],
    "cita_descarte": "SOLO si la nota es D o F: la frase del aviso que lo descarta, copiada TEXTUALMENTE de los resultados (de 3 a 25 palabras seguidas, ej. 'mínimo 5 años de experiencia en TRS'); '' si la nota es A, B o C",
    "razon": "1 línea",
    "cv_id": el número de id de uno de los CVS DISPONIBLES (los recibís al final del mensaje), o null,
    "resumen_aviso": "2-5 líneas con lo que pide el aviso (tareas, requisitos, régimen)"
  }
]
Si una misma oferta aparece repetida, ponela una sola vez. Si los resultados no traen ofertas
concretas (solo listados generales sin puesto ni empresa), no las inventes. Si no hay ninguna, respondé [].
NUNCA inventes ofertas ni links."""


# ── Normalización / deduplicación ────────────────────────────────────────────

def _normalize_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", (value or "").strip().lower())


def _plain(value: str | None) -> str:
    """Minúsculas, sin acentos ni signos, espacios simples. "Operario/a" → "operario"."""
    return offer_text.plain(value)


def dedupe_key(company: str | None, title: str | None) -> str:
    """'helmerich|enganchador de perforacion' — tolera "Helmerich & Payne (H&P)" vs
    "Helmerich & Payne", acentos y mayúsculas. El puesto va "pelado"
    (offer_text.core_title): sin paréntesis, sin el lugar y con las siglas
    desarrolladas, así "Operario de Taller" y "Operario de Taller Plottier,
    Neuquén" de la misma empresa son la misma oferta."""
    return f"{offer_text.company_key(company)}|{offer_text.core_title(title)}"


_TRACKING_PARAMS = re.compile(r"^(utm_.*|fbclid|gclid|refid|trackingid|ref|src|from|position|pagenum|trk.*)$", re.I)


def url_key(url: str | None) -> str | None:
    """Link normalizado: host+path en minúsculas, sin fragment ni '/' final.

    Conserva los parámetros que identifican el aviso (ej. Indeed ?jk=...) y saca
    los de seguimiento (utm_*, refId...). Sin esto, cualquier link inventado de
    "indeed.com/viewjob?jk=..." coincidiría con uno real.
    """
    if not url:
        return None
    try:
        parsed = urlparse(url.strip())
        params = parse_qsl(parsed.query, keep_blank_values=False)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    host = parsed.hostname.lower().removeprefix("www.")
    path = parsed.path.rstrip("/").lower()
    query = urlencode(sorted((k.lower(), v) for k, v in params if not _TRACKING_PARAMS.match(k)))
    return f"{host}{path}" + (f"?{query}" if query else "")


def _is_specific_page(url: str | None) -> bool:
    """False para la portada de un sitio (ej. 'https://ar.jooble.org/'): no es un aviso."""
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return False
    return len(parsed.path.strip("/")) > 0 or bool(parsed.query)


def _url_key_loose(url: str | None) -> str | None:
    """Igual que url_key pero con el path decodificado (para comparar fuentes)."""
    key = url_key(url)
    return unquote(key) if key else None


# ── Grounding: links reales que usó Google ───────────────────────────────────

_REDIRECT_HOST = "vertexaisearch.cloud.google.com"


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def _resolve_redirect(uri: str) -> str | None:
    """Los links del grounding son redirecciones de Google → devuelve el destino real.

    Solo se consulta el host de redirección de Google (no se visita el portal).
    """
    import requests

    try:
        if _host(uri) != _REDIRECT_HOST:
            return uri
        resp = requests.head(uri, allow_redirects=False, timeout=6)
        return resp.headers.get("Location") or None
    except Exception:
        return None


def _grounding_uris(response) -> list[str]:
    """Links (redirecciones de Google) de las páginas que la búsqueda usó de verdad."""
    uris: list[str] = []
    try:
        for cand in response.candidates or []:
            meta = getattr(cand, "grounding_metadata", None)
            for chunk in (getattr(meta, "grounding_chunks", None) or []):
                web = getattr(chunk, "web", None)
                if web and getattr(web, "uri", None):
                    uris.append(web.uri)
    except Exception:
        return []
    return list(dict.fromkeys(uris))


def _resolve_many(uris: list[str]) -> dict[str, str]:
    """{link de redirección → link real}. Máx. 90 para no demorar."""
    uris = list(dict.fromkeys(uris))[:90]
    if not uris:
        return {}
    with ThreadPoolExecutor(max_workers=12) as pool:
        resolved = list(pool.map(_resolve_redirect, uris))
    return {u: r for u, r in zip(uris, resolved) if r}


# ── Parseo de la respuesta ───────────────────────────────────────────────────

def _extract_json_array(raw: str) -> list[dict]:
    raw = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", raw, re.DOTALL)
    if fence:
        raw = fence.group(1).strip()
    start, end = raw.find("["), raw.rfind("]")
    if start == -1 or end <= start:
        return []
    try:
        data = json.loads(raw[start:end + 1])
    except json.JSONDecodeError:
        return []
    return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []


def _as_lines(value) -> str:
    if isinstance(value, list):
        return "\n".join(str(v).strip() for v in value if str(v).strip())
    return str(value or "").strip()


CONFIRM_PREFIX = "A confirmar: "


def verify_meets(raw) -> tuple[list[str], list[str]]:
    """Control SIN IA de los "cumple" (reglas en profile_claims):

    1. La cita (dato_del_perfil) tiene que estar textual en el perfil.
    2. El requisito no puede nombrar certificaciones / habilidades que no están
       en el perfil (ej. "permisos ATS", "IWCF"), aunque la cita sea real.
    3. Se saca "vigente", "al día", "renovado"… (los cursos no vencen; solo la
       licencia B1 puede decir "vigente").

    Devuelve (cumple verificados, a confirmar): lo que no pasa nunca se muestra como ✅.
    """
    meets, to_confirm = [], []
    for entry in raw if isinstance(raw, list) else ([raw] if raw else []):
        if isinstance(entry, dict):
            req = str(entry.get("requisito") or "").strip()
            quote = str(entry.get("dato_del_perfil") or "")
        else:  # formato viejo (texto suelto): no trae respaldo
            req, quote = str(entry or "").strip(), ""
        req = profile_claims.strip_validity(req)
        if not req:
            continue
        zones = profile_claims.zone_experience_claims(req) or profile_claims.zone_experience_claims(quote)
        if zones:  # "experiencia en Vaca Muerta": la de Gabriel es en Comodoro
            to_confirm.append(f"{req} ({profile_claims.zone_note(zones)})")
            continue
        backed = profile_claims.is_backed(quote) and not profile_claims.unbacked_terms(req)
        (meets if backed else to_confirm).append(req)
    return meets, to_confirm


def verify_reason(reason: str | None) -> str:
    """El motivo (📌) con las mismas reglas: sin "vigente" y con aviso si nombra
    algo que no está en el perfil."""
    text_ = profile_claims.strip_validity(reason)
    missing = profile_claims.unbacked_terms(text_, skip_lacks=True)
    if missing:
        text_ += f" (⚠ menciona {', '.join(missing)}, que no está en tu perfil: a confirmar)"
    zones = profile_claims.zone_experience_claims(text_)
    if zones and "⚠ " + profile_claims.zone_note(zones) not in text_:
        text_ += f" (⚠ {profile_claims.zone_note(zones)})"
    return text_


EXCLUDING_PREFIX = "Excluyente: "
_EXCLUDING_WORDS = re.compile(r"\b(excluyente|obligatori[oa]s?|indispensable|imprescindible)\b")


def cap_score(score: str, gaps: list[str], excluding: list[str], aviso_summary: str) -> tuple[str, str]:
    """Tope a la nota de la IA, SIN IA (la IA tiende a inflar):

    - un requisito EXCLUYENTE que no cumple → como mucho C;
    - algún requisito que no cumple → no puede ser A (A = "encaja casi exacto");
    - sin resumen de lo que pide el aviso (no se pudo leer) → como mucho B.

    Devuelve (nota, motivo del ajuste o '')."""
    order = "ABCDF"
    cap, why = "A", ""
    if not aviso_summary or len(aviso_summary.strip()) < 40:
        cap, why = "B", "no se pudo leer bien qué pide el aviso"
    real_gaps = [g for g in gaps if not g.startswith(CONFIRM_PREFIX)]
    if real_gaps and order.index(cap) < order.index("B"):
        cap, why = "B", "hay requisitos que no cumplís"
    # Ofertas viejas (sin excluyentes_no_cumple) o la IA que lo dejó en
    # no_cumple: "Experiencia específica excluyente…", "Residencia obligatoria…"
    excluding = list(excluding) + [g for g in real_gaps if _EXCLUDING_WORDS.search(offer_text.plain(g))]
    if excluding:
        cap, why = "C", "no cumplís un requisito excluyente"
    if order.index(score) < order.index(cap):
        return cap, f"nota ajustada de {score} a {cap}: {why}"
    return score, ""


DISCARD_QUOTE_MIN_WORDS = 3


def quote_in_source(quote: str | None, source_text: str | None) -> bool:
    """¿La frase está de verdad en el texto del aviso? (sin acentos, signos ni
    mayúsculas; palabras enteras). Control SIN IA."""
    q = offer_text.plain(quote)
    return len(q.split()) >= DISCARD_QUOTE_MIN_WORDS and f" {q} " in f" {offer_text.plain(source_text)} "


def floor_low_score(score: str, quote: str | None, source_text: str | None) -> tuple[str, str]:
    """Una nota D o F solo vale con el motivo copiado del aviso (quote_in_source).
    Sin eso, como mucho C: la IA a veces descarta sin que el aviso lo diga
    (Serial de la Torre: F un día, C otro, con el mismo aviso)."""
    if score not in ("D", "F") or quote_in_source(quote, source_text):
        return score, ""
    return "C", f"nota ajustada de {score} a C: el motivo de descarte no está en el texto del aviso"


_BRACKETS_RE = re.compile(r"\([^)]*\)|\[[^\]]*\]")


def clean_title(title: str, source_text: str | None) -> str:
    """El título tiene que ser el del aviso: se sacan los paréntesis / corchetes
    que no aparecen en el texto que trajo Google (la IA agregó «(Trainee /
    Semi-Senior)» a un aviso que no lo decía). Sin texto para comparar, igual."""
    if not source_text:
        return title
    src = f" {offer_text.plain(source_text)} "

    def keep_or_drop(m: re.Match) -> str:
        inner = offer_text.plain(m.group(0))
        return m.group(0) if not inner or f" {inner} " in src else " "

    cleaned = re.sub(r"\s+", " ", _BRACKETS_RE.sub(keep_or_drop, title)).strip(" -–—·/,")
    return cleaned or title


def _clean_offer(item: dict, verified_keys: set[str], redirects: dict[str, str] | None = None,
                 cvs: list[dict] | None = None, source_text: str = "") -> dict | None:
    """source_text: el texto del que salió la oferta (lo que trajo Google o el
    aviso pegado). Contra él se controlan el título y el motivo de una D/F."""
    title = clean_title(str(item.get("puesto") or "").strip(), source_text)
    if not title:
        return None
    score = str(item.get("score") or "").strip().upper()[:1]
    if score not in {"A", "B", "C", "D", "F"}:
        score = "C"
    discard_quote = str(item.get("cita_descarte") or "").strip()
    # Un lugar no es motivo de descarte ("Sucursal Tortuguitas, Argentina"):
    # si es de otra zona, se descarta por zona; si es de la zona, no vale como cita.
    place = offer_text.place_quote(discard_quote) if score in ("D", "F") else None
    out_of_zone = place is False
    raw_quote = discard_quote
    if place is not None:
        discard_quote = ""
    score, floor_note = floor_low_score(score, discard_quote, source_text)
    if score not in ("D", "F"):
        discard_quote = ""
    provincia = "otra" if out_of_zone else _normalize_text(item.get("provincia"))
    url = str(item.get("url") or "").strip() or None
    # Gemini a veces devuelve el link de redirección de Google → se cambia por el real
    if url and redirects and url in redirects:
        url = redirects[url]
    if url and _host(url) == _REDIRECT_HOST:
        url = None  # redirección que no se pudo resolver: no sirve como link
    key = url_key(url)
    if url and not key:
        url = None
    cv_id, cv_name = _pick_cv(item, cvs or [])
    meets, to_confirm = verify_meets(item.get("cumple"))
    to_confirm += [str(x).strip() for x in (item.get("a_confirmar") or []) if str(x).strip()]
    excluding = [str(x).strip() for x in (item.get("excluyentes_no_cumple") or []) if str(x).strip()]
    gaps = [f"{EXCLUDING_PREFIX}{x}" for x in dict.fromkeys(excluding)]
    gaps += [str(x).strip() for x in (item.get("no_cumple") or []) if str(x).strip()]
    gaps += [f"{CONFIRM_PREFIX}{x}" for x in dict.fromkeys(to_confirm)]
    aviso_summary = str(item.get("resumen_aviso") or "").strip()
    score, cap_note = cap_score(score, gaps, excluding, aviso_summary)
    reason = verify_reason(str(item.get("razon") or "").strip())
    for note in (floor_note, cap_note):
        if note:
            reason = f"{reason} (⚖ {note})" if reason else f"⚖ {note}"
    if discard_quote:
        reason = f"{reason} (📌 del aviso: «{discard_quote}»)"
    if out_of_zone:
        reason = f"{reason} (📍 es de otra zona: «{raw_quote}»)".strip()
    return {
        "title": title[:300],
        "company": (str(item.get("empresa") or "").strip() or "Confidencial")[:200],
        "location": str(item.get("ubicacion") or "").strip()[:200],
        "provincia": provincia,
        "source": str(item.get("portal") or "").strip()[:100],
        "url": url,
        "url_key": key,
        "posted_text": str(item.get("publicado") or "").strip()[:100],
        "score": score,
        "meets": _as_lines(meets)[:2000],
        "gaps": _as_lines(gaps)[:2000],
        "reason": reason[:500],
        "cv_recommended": cv_name,
        "cv_file_id": cv_id,
        "aviso_summary": aviso_summary[:3000],
        "url_verified": bool(key and _is_specific_page(url) and unquote(key) in verified_keys),
        "discard_quote": discard_quote,
        "out_of_zone": out_of_zone,
        "verified_at": None,
        "verify_note": None,
    }


# Claves del dict de _clean_offer que NO son columnas de job_offers.
_NOT_COLUMNS = {"provincia", "discard_quote", "verify_before", "out_of_zone"}


def _db_params(offer: dict) -> dict:
    return {k: v for k, v in offer.items() if k not in _NOT_COLUMNS}


_ALLOWED_PROVINCES = {"neuquén", "neuquen", "río negro", "rio negro"}


# ── Búsqueda principal ───────────────────────────────────────────────────────

def _known_offers_hint(db: Session) -> str:
    # Solo ofertas de internet: las que salieron de un mail NUNCA van a la IA.
    # ('both' = la encontró internet; sus datos visibles son los de internet.)
    rows = db.execute(text("""
        SELECT company, title FROM job_offers WHERE origin <> 'gmail'
        ORDER BY updated_at DESC LIMIT 40
    """)).fetchall()
    if not rows:
        return ""
    lines = "\n".join(f"- {r[0] or 'Confidencial'} — {r[1]}" for r in rows)
    return f"\n\nYa conozco estas ofertas, NO las repitas (buscá otras):\n{lines}"


def _client():
    from google import genai
    return genai.Client(api_key=os.environ["GEMINI_API_KEY"])


# Paso 1 — búsquedas cortas y en paralelo. Con instrucciones largas Gemini tiende a
# contestar "de memoria" sin buscar; con un pedido corto y directo sí usa Google.
_SEARCH_TOPICS = [
    "operario de pulling, boca de pozo, enganchador, workover, intervención de pozos o perforación",
    "company man trainee, técnico petróleo, técnico de campo o asistente de supervisión en Oil & Gas",
    "técnico de mantenimiento, hidráulica, instrumentación, automatización u operador de planta industrial",
]


def _search_prompt(topic: str, known_hint: str) -> str:
    return (
        f"Buscá en Google ofertas de trabajo ACTIVAS (publicadas en los últimos 30 días) de {topic}, "
        "en Neuquén o Río Negro, Argentina (Neuquén capital, Añelo, Plottier, Rincón de los Sauces, "
        "Cutral Có, Centenario, Cipolletti, Allen, General Roca, Catriel, Vaca Muerta). "
        "Hacé varias búsquedas en portales como LinkedIn, Bumeran, Computrabajo, ZonaJobs, Indeed, "
        "empleopetrolero y los sitios de empleo de las empresas. "
        "Listá todas las ofertas concretas que encuentres (máximo 10). Para cada una: empresa, puesto, "
        "localidad, portal, link a la oferta, fecha de publicación si aparece, y qué pide "
        "(tareas, requisitos, experiencia, régimen). Solo ofertas que aparezcan en los resultados."
        + known_hint
    )


async def _search_once(topic: str, known_hint: str):
    from google.genai import types

    return await _client().aio.models.generate_content(
        model=_MODEL_NAME,
        contents=_search_prompt(topic, known_hint),
        config=types.GenerateContentConfig(
            tools=[types.Tool(google_search=types.GoogleSearch())],
            temperature=0.2,
        ),
    )


async def _search_topic(topic: str, known_hint: str) -> tuple[str, list[str]]:
    """Devuelve (texto con las ofertas, links de grounding). Reintenta 1 vez si no buscó."""
    for attempt in range(2):
        try:
            resp = await _search_once(topic, known_hint)
        except Exception as exc:
            print(f"[job_search] Error buscando '{topic[:40]}…' (intento {attempt + 1}): {exc!r}")
            continue
        uris = _grounding_uris(resp)
        if uris:
            return resp.text or "", uris
        print(f"[job_search] '{topic[:40]}…' intento {attempt + 1}: Gemini no usó Google Search.")
    return "", []


# Paso 2 — evaluación con el perfil completo (sin buscador): solo puede usar lo encontrado.
async def _evaluate(results_text: str, cvs: list[dict]) -> list[dict]:
    from google.genai import types

    resp = await _client().aio.models.generate_content(
        model=_MODEL_NAME,
        contents="RESULTADOS DE BÚSQUEDA:\n\n" + results_text + "\n\n---\n\n" + _cv_catalog_text(cvs),
        config=types.GenerateContentConfig(
            system_instruction=_EVAL_PROMPT,
            temperature=0.2,
            response_mime_type="application/json",
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
        ),
    )
    return _extract_json_array(resp.text or "")


class SearchBusyError(RuntimeError):
    pass


class NoGroundingError(RuntimeError):
    pass


def _gmail_error_text(exc: Exception) -> str:
    from modules import gmail_service

    if isinstance(exc, gmail_service.GmailAuthError):
        return "Gmail no está conectado: reconectalo en Configuración → Conexión y CVs."
    if isinstance(exc, gmail_service.GmailTemporaryError):
        return "Gmail no respondió esta vez (se reintentó una vez). Probá de nuevo en un rato."
    return f"No se pudieron leer las alertas de Gmail esta vez ({gmail_error_reason(exc)}; se reintentó una vez)."


def gmail_error_reason(exc: BaseException) -> str:
    """Motivo corto y sin datos de mails (no se muestra el texto del error, que
    puede traer IDs o links): para la pantalla y para diagnosticar."""
    status = getattr(getattr(exc, "resp", None), "status", None)
    if status:
        status = int(status)
        if status == 429 or status == 403:
            return f"Gmail limitó la cantidad de pedidos (código {status})"
        if status >= 500:
            return f"Gmail tuvo un error de su lado (código {status})"
        return f"Gmail respondió con código {status}"
    if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower():
        return "Gmail tardó demasiado en responder"
    if isinstance(exc, (ConnectionError, OSError)):
        return "se cortó la conexión con Gmail"
    return f"error {type(exc).__name__}"


async def run_search() -> dict:
    """"Buscar": internet (Gemini + Google) y alertas de Gmail (sin IA), en paralelo.

    Si una de las dos falla, la otra igual guarda lo suyo. Solo es error si
    fallan las dos (o si internet falla y Gmail no tiene etiquetas elegidas).
    """
    from modules import gmail_alerts, gmail_service

    if not _search_lock.acquire(blocking=False):
        raise SearchBusyError("Ya hay una búsqueda en curso. Esperá a que termine.")
    try:
        run_at = now_utc()
        internet, gmail = await asyncio.gather(
            _run_internet(run_at),
            asyncio.to_thread(gmail_alerts.read_alerts, run_at),
            return_exceptions=True,
        )
        internet_error = gmail_error = None
        if isinstance(internet, BaseException):
            if not isinstance(internet, NoGroundingError):
                print(f"[job_search] Error en la búsqueda en internet: {internet!r}")
            internet_error = str(internet) if isinstance(internet, NoGroundingError) else (
                f"No se pudo completar la búsqueda en internet: {internet}")
            internet = None
        if isinstance(gmail, BaseException) and not isinstance(gmail, gmail_service.GmailAuthError):
            # Un corte de Gmail suele ser pasajero (24/12 13:22 falló y a los
            # 3 min anduvo): un reintento. Seguro: los mails ya leídos se
            # saltean por ID y las ofertas no se duplican.
            print(f"[gmail_alerts] Error leyendo alertas, reintento en 5 s: {gmail!r}")
            await asyncio.sleep(5)
            try:
                gmail = await asyncio.to_thread(gmail_alerts.read_alerts, run_at)
            except Exception as exc:
                gmail = exc
        if isinstance(gmail, BaseException):
            print(f"[gmail_alerts] Error leyendo alertas: {gmail!r}")
            gmail_error = _gmail_error_text(gmail)
            gmail = None
        gmail_ran = gmail is not None and not gmail.get("skipped")
        if internet is None and not gmail_ran:
            raise RuntimeError(internet_error or "No se pudo completar la búsqueda.")
        summary = {
            **(internet or {}),
            "run_at": run_at.isoformat(),
            "internet": internet,
            "internet_error": internet_error,
            "gmail": gmail,
            "gmail_error": gmail_error,
        }
        # Mails de confirmación / rechazo de postulaciones (reglas fijas, sin IA):
        # después de guardar las ofertas nuevas, así también se marcan esas.
        try:
            from modules import application_mails
            summary["applications"] = await asyncio.to_thread(application_mails.read_application_mails, run_at)
        except Exception as exc:
            print(f"[application_mails] No se pudieron leer las postulaciones: {exc!r}")
        try:
            summary["auto_clean"] = await asyncio.to_thread(auto_clean_results)
        except Exception as exc:
            print(f"[job_search] No se pudo limpiar resultados: {exc!r}")
        try:
            _save_last_summary(summary)
        except Exception as exc:  # el resumen guardado es un extra: no corta la búsqueda
            print(f"[job_search] No se pudo guardar el resumen: {exc!r}")
        return summary
    finally:
        _search_lock.release()


async def _run_internet(run_at) -> dict:
    """Busca ofertas nuevas en internet y las guarda como status='result'."""
    with Session(engine) as db:
        hint = _known_offers_hint(db)
        cvs = _cv_catalog(db)
        excluded_entries = exclusions.load(db, use_cache=False)

    # Paso 1: búsquedas en paralelo (cada una con su reintento)
    results = await asyncio.gather(*(_search_topic(t, hint) for t in _SEARCH_TOPICS))
    grounding = [u for _, uris in results for u in uris]
    texts = [t for t, uris in results if uris and t.strip()]
    if not grounding or not texts:
        # Sin búsqueda real no se guarda nada: las ofertas podrían ser inventadas.
        raise NoGroundingError(
            "La IA no llegó a buscar en Google esta vez (para no mostrarte ofertas "
            "inventadas, no se guardó nada). Probá de nuevo en un rato."
        )

    # Links de Google (redirecciones) → links reales, y se reemplazan en el texto
    redirects = await asyncio.to_thread(_resolve_many, grounding)
    results_text = "\n\n---\n\n".join(texts)
    for short, real in redirects.items():
        results_text = results_text.replace(short, real)
    sources = list(dict.fromkeys(redirects.values()))
    verified_keys = {k for k in (_url_key_loose(u) for u in sources) if k}

    # Paso 2: evaluación A–F con el perfil
    items = await _evaluate(results_text, cvs)

    found = len(items)
    low_score = other_zone = known = broken_links = merged = excluded = expired = verified_df = 0
    inserted_ids: list[int] = []

    candidates: list[dict] = []
    for item in items:
        offer = _clean_offer(item, verified_keys, redirects, cvs, source_text=results_text)
        if not offer:
            continue
        if offer["score"] in {"D", "F"}:
            low_score += 1
            continue
        if offer["provincia"] and offer["provincia"] not in _ALLOWED_PROVINCES:
            other_zone += 1
            continue
        if exclusions.match_company(excluded_entries, offer["company"], url=offer["url"]):
            excluded += 1  # empresa excluida (Configuración): ni se guarda
            continue
        candidates.append(offer)

    # Estado del link (modules/offer_links): confirmado por Google, revisado en
    # vivo (404, redirección a listado, "ya no está disponible", título que no
    # coincide) o genérico (portada/listado). Vencido o genérico → el link pasa
    # a url_previous y la tarjeta ofrece "Buscar en Google".
    checks = await asyncio.to_thread(
        offer_links.assess_many,
        [(o["url"], o["title"], o["url_verified"]) for o in candidates],
    )
    for offer, check in zip(candidates, checks):
        if check["url"] != offer["url"]:
            broken_links += 1
        offer.update(check)
        offer["url_key"] = url_key(offer["url"])  # un link genérico no sirve para deduplicar
        offer["url_verified"] = check["link_status"] == offer_links.CONFIRMADO

    # Verificación de las A/B que se guardan por primera vez (las ya guardadas
    # no se tocan: «Buscar» no las vuelve a verificar).
    with Session(engine) as db:
        fresh = [o for o in candidates
                 if (row := _existing_offer(db, o)) is None or row[1] == "gmail"]
    verify = await verify_new_offers(fresh, cvs, run_at)

    verify_items: list[dict] = []  # qué pasó con cada oferta verificada (para el resumen)

    def _verified(offer: dict, outcome: str, offer_id=None, existing_title=None) -> None:
        if offer.get("verified_at"):
            before = offer.get("verify_before") or {}
            verify_items.append({
                "title_before": before.get("title"), "title": offer["title"], "company": offer["company"],
                "score_before": before.get("score"), "score": offer["score"], "outcome": outcome,
                "id": offer_id, "existing_title": existing_title,
            })

    with Session(engine) as db:
        for offer in candidates:
            dkey = dedupe_key(offer["company"], offer["title"])
            exists = _existing_offer(db, offer)
            # Bajó a D/F al verificar el aviso → Descartadas con el motivo (se puede restaurar)
            low_verified = bool(offer.get("verified_at")) and (offer["score"] in ("D", "F") or offer.get("out_of_zone"))
            low_reason = "otra_zona" if offer.get("out_of_zone") else "verificada_df"
            if exists and exists[1] == "gmail":
                # Ya estaba por una alerta de Gmail: queda UNA tarjeta con los dos
                # sellos, y los datos visibles pasan a ser los de internet (así lo
                # que después se le muestre a la IA no viene de un mail).
                _merge_internet_into_gmail(db, int(exists[0]), offer, run_at,
                                           dismiss=low_reason if low_verified else None)
                merged += 1
                _verified(offer, "descartada" if low_verified else "guardada", int(exists[0]))
                continue
            if exists:
                # Al verificarla puede cambiar el título y resultar ser una que ya
                # estaba guardada: se dice cuál (antes se contaba como repetida sin más).
                known += 1
                if offer.get("verified_at"):
                    title_row = db.execute(text("SELECT title FROM job_offers WHERE id = :id"),
                                           {"id": int(exists[0])}).fetchone()
                    _verified(offer, "ya_estaba", int(exists[0]), title_row[0] if title_row else None)
                continue
            # Link vencido (404, "ya no está disponible"…): se guarda directo en
            # Descartadas con el motivo, para que no vuelva a entrar y se pueda
            # restaurar si hace falta.
            is_expired = offer.get("link_status") == offer_links.VENCIDO
            expired += int(is_expired)
            new_id = db.execute(
                text("""
                    INSERT INTO job_offers (title, company, location, source, url, url_key, dedupe_key,
                                            posted_text, score, meets, gaps, reason, cv_recommended,
                                            cv_file_id,
                                            aviso_summary, url_verified, status, search_run_at,
                                            link_status, link_note, link_checked_at, url_previous,
                                            auto_reason, verified_at, verify_note, created_at, updated_at)
                    VALUES (:title, :company, :location, :source, :url, :url_key, :dkey,
                            :posted_text, :score, :meets, :gaps, :reason, :cv_recommended,
                            :cv_file_id,
                            :aviso_summary, :url_verified, :status, :run_at,
                            :link_status, :link_note, :run_at, :url_previous, :auto_reason,
                            :verified_at, :verify_note, :run_at, :run_at)
                    ON CONFLICT DO NOTHING
                    RETURNING id
                """),
                {**_db_params(offer), "dkey": dkey, "run_at": run_at,
                 "status": "dismissed" if (is_expired or low_verified) else "result",
                 "auto_reason": "vencida" if is_expired else (low_reason if low_verified else None)},
            ).fetchone()
            if new_id and low_verified and not is_expired:
                verified_df += 1
                _verified(offer, "descartada", int(new_id[0]))
            elif new_id and not is_expired:
                inserted_ids.append(int(new_id[0]))
                _verified(offer, "guardada", int(new_id[0]))
            else:
                known += 1
                if new_id:
                    _verified(offer, "vencida", int(new_id[0]))
        db.commit()

    return {
        "found": found,
        "new": len(inserted_ids),
        "already_known": known,
        "merged": merged,
        "low_score": low_score,
        "other_zone": other_zone,
        "broken_links": broken_links,
        "excluded": excluded,
        "expired": expired,
        "sources": len(sources),
        "verify": {**verify, "dismissed": verified_df, "items": verify_items},
    }


def _existing_offer(db: Session, offer: dict):
    """(id, origin) de la oferta ya guardada con la misma clave o link, o None."""
    return db.execute(
        text("""
            SELECT id, origin FROM job_offers
            WHERE dedupe_key = :dkey OR (CAST(:ukey AS TEXT) IS NOT NULL AND url_key = :ukey)
            ORDER BY id LIMIT 1
        """),
        {"dkey": dedupe_key(offer["company"], offer["title"]), "ukey": offer.get("url_key")},
    ).fetchone()


def _merge_internet_into_gmail(db: Session, offer_id: int, offer: dict, run_at, dismiss: str | None = None) -> None:
    """Pisa TODOS los datos visibles con los de internet (también `url`, que es
    lo único que puede llegar a la IA). El link del aviso que vino en el mail se
    guarda en `mail_link` (solo para mostrar si internet no trajo uno confirmado)
    y gmail_url se conserva para el botón "Ver mail"."""
    db.execute(
        text("""
            UPDATE job_offers SET
                mail_link = COALESCE(mail_link, CASE WHEN origin = 'gmail' THEN url END),
                link_status = :link_status, link_note = :link_note,
                link_checked_at = :run_at, url_previous = :url_previous,
                title = :title, company = :company, location = :location, source = :source,
                url = CASE WHEN EXISTS (
                          SELECT 1 FROM job_offers o WHERE o.url_key = :url_key AND o.id <> :id)
                      THEN NULL ELSE :url END,
                url_key = CASE WHEN EXISTS (
                          SELECT 1 FROM job_offers o WHERE o.url_key = :url_key AND o.id <> :id)
                      THEN NULL ELSE :url_key END,
                posted_text = :posted_text, score = :score, meets = :meets, gaps = :gaps,
                reason = :reason, cv_recommended = :cv_recommended, cv_file_id = :cv_file_id,
                aviso_summary = :aviso_summary, url_verified = :url_verified,
                ai_evaluated = TRUE, keyword_score = NULL, origin = 'both',
                verified_at = :verified_at, verify_note = :verify_note,
                -- Nunca por la nota si ya te postulaste (application_status ≠ pendiente)
                status = CASE WHEN CAST(:dismiss AS TEXT) IS NOT NULL AND status = 'result'
                                   AND COALESCE(application_status, 'pendiente') = 'pendiente'
                              THEN 'dismissed' ELSE status END,
                auto_reason = CASE WHEN CAST(:dismiss AS TEXT) IS NOT NULL AND status = 'result'
                                        AND COALESCE(application_status, 'pendiente') = 'pendiente'
                                   THEN CAST(:dismiss AS TEXT) ELSE auto_reason END,
                updated_at = :run_at
            WHERE id = :id
        """),
        {**_db_params(offer), "id": offer_id, "run_at": run_at, "dismiss": dismiss},
    )


# ── Listado y actualización ──────────────────────────────────────────────────

FOLLOW_UP_DAYS = 7
_FOLLOW_UP_STATES = ("postulado", "en_proceso")
STALE_RESULT_DAYS = 30
_SETTING_LAST_SEARCH = "job_search_last_summary"


def archive_stale_results(days: int = STALE_RESULT_DAYS) -> int:
    """Resultados que nadie tocó en 30 días (ni guardados ni descartados) pasan a
    'archived' (la sacó el sistema, no el usuario). Siguen contando para no
    repetirse en búsquedas futuras."""
    with Session(engine) as db:
        res = db.execute(text("""
            UPDATE job_offers SET status = 'archived', updated_at = now()
            WHERE status = 'result' AND application_status IS NULL
              AND COALESCE(updated_at, created_at) < now() - make_interval(days => :days)
        """), {"days": days})
        db.commit()
    if res.rowcount:
        print(f"[job_search] {res.rowcount} resultados con más de {days} días pasaron a archivados")
    try:
        auto_clean_results()
    except Exception as exc:
        print(f"[job_search] No se pudo limpiar resultados: {exc!r}")
    return res.rowcount


def auto_clean_results() -> dict:
    """Saca solas de Resultados (con el motivo en auto_reason, se pueden restaurar):

    - link vencido (offer_links: 404, redirige a listado, "ya no está
      disponible") → Descartadas ('vencida');
    - empresa excluida (Configuración → Empresas excluidas) → Descartadas
      ('empresa_excluida'), también si estaban guardadas sin postulación.
      Descartadas (no archivadas) para que se vea qué se sacó y por qué.

    Corre todos los días (con archive_stale_results), después de cada búsqueda
    y al agregar una empresa excluida."""
    with Session(engine) as db:
        expired = db.execute(text("""
            UPDATE job_offers SET status = 'dismissed', auto_reason = 'vencida', updated_at = now()
            WHERE status = 'result' AND link_status = :vencido
        """), {"vencido": offer_links.VENCIDO}).rowcount
        entries = exclusions.load(db, use_cache=False)
        excluded_ids = []
        if entries:
            rows = db.execute(text("""
                SELECT id, company, url, url_previous FROM job_offers
                WHERE (status = 'result' OR (status = 'saved' AND COALESCE(application_status, 'pendiente') = 'pendiente'))
                  AND auto_reason IS DISTINCT FROM 'restaurada'
            """)).fetchall()
            excluded_ids = [r[0] for r in rows
                            if exclusions.match_company(entries, r[1], url=r[2] or r[3])]
            if excluded_ids:
                db.execute(text("""
                    UPDATE job_offers SET status = 'dismissed', auto_reason = 'empresa_excluida', updated_at = now()
                    WHERE id = ANY(:ids)
                """), {"ids": excluded_ids})
        db.commit()
    if expired or excluded_ids:
        print(f"[job_search] Limpieza: {expired} vencidas → Descartadas, "
              f"{len(excluded_ids)} de empresas excluidas → Descartadas")
    return {"expired": expired, "excluded": len(excluded_ids)}


def _save_last_summary(summary: dict) -> None:
    with Session(engine) as db:
        db.execute(text("""
            INSERT INTO system_settings (key, value) VALUES (:k, :v)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
        """), {"k": _SETTING_LAST_SEARCH, "v": json.dumps(summary, ensure_ascii=False, default=str)})
        db.commit()


def get_last_summary() -> dict | None:
    """El resumen de la última búsqueda (para que no se pierda al recargar)."""
    with Session(engine) as db:
        row = db.execute(text("SELECT value FROM system_settings WHERE key = :k"),
                         {"k": _SETTING_LAST_SEARCH}).fetchone()
    try:
        return json.loads(row[0]) if row and row[0] else None
    except json.JSONDecodeError:
        return None


def list_offers(status: str) -> list[dict]:
    order = (
        "CASE score WHEN 'A' THEN 1 WHEN 'B' THEN 2 WHEN 'C' THEN 3 ELSE 4 END, "
        "keyword_score DESC NULLS LAST, created_at DESC"
        if status == "result" else "updated_at DESC"
    )
    with Session(engine) as db:
        rows = db.execute(
            text(f"""
                SELECT *,
                       -- último mail de «recibimos tu postulación» cruzado con esta oferta
                       (SELECT max(a.mail_date) FROM application_mails a
                        WHERE a.offer_id = job_offers.id AND a.kind = 'confirmado') AS application_mail_at,
                       COALESCE(last_contact_at, applied_at) AS follow_up_base,
                       COALESCE(application_status = ANY(:fu_states)
                        AND COALESCE(last_contact_at, applied_at) <= now() - make_interval(days => :days),
                        FALSE) AS follow_up_due
                FROM job_offers
                WHERE status = :status
                  AND (:status <> 'result' OR score IS NULL OR score NOT IN ('D', 'F'))
                ORDER BY {order}
                LIMIT 300
            """),
            {"status": status, "days": FOLLOW_UP_DAYS, "fu_states": list(_FOLLOW_UP_STATES)},
        ).fetchall()
    return [_with_gmail_info(row_to_dict(r)) for r in rows]


def _with_gmail_info(offer: dict) -> dict:
    """Agrega datos para la UI de las ofertas de Gmail (calculados acá, sin IA)."""
    from modules import gmail_alerts

    offer["gmail_label_short"] = gmail_alerts.short_label(offer.get("gmail_label")) or None
    # Para el filtro por empresa: "SLB" = "Schlumberger", "YPF S.A." = "YPF"…
    offer["company_key"] = offer_text.company_key(offer.get("company")) or "confidencial"
    # «Aviso viejo»: el portal dice que se publicó hace más de 6 meses
    seen = offer.get("created_at")
    posted = offer_text.parse_posted_date(offer.get("posted_text"), seen)
    offer["posted_date"] = posted.isoformat() if posted else None
    offer["old_posting"] = offer_text.is_old_posting(offer.get("posted_text"), seen)
    offer["keyword_hits"] = (
        gmail_alerts.keyword_hits(offer.get("title")) if not offer.get("ai_evaluated", True) else []
    )
    return offer


def get_offer(offer_id: int) -> dict | None:
    with Session(engine) as db:
        row = db.execute(text("SELECT * FROM job_offers WHERE id = :id"), {"id": offer_id}).fetchone()
    return row_to_dict(row) if row else None


def update_offer(offer_id: int, payload) -> dict | None:
    current = get_offer(offer_id)
    if not current:
        return None
    now = now_utc()
    fields: dict = {}

    if payload.status is not None:
        fields["status"] = payload.status
        if current.get("auto_reason") and payload.status != current.get("status"):
            # El usuario la movió: ya no es "la sacó el sistema". Si la restauró
            # siendo de una empresa excluida, queda 'restaurada' para que la
            # limpieza diaria no la vuelva a sacar.
            fields["auto_reason"] = ("restaurada" if current.get("auto_reason") == "empresa_excluida"
                                     and payload.status != "dismissed" else None)
        if payload.status == "saved" and not current.get("application_status") and payload.application_status is None:
            fields["application_status"] = "pendiente"

    if payload.application_status is not None:
        fields["application_status"] = payload.application_status
        if payload.application_status == "postulado" and not current.get("applied_at"):
            fields["applied_at"] = now
            fields["applied_before"] = False
        if payload.application_status == "pendiente":
            # Volver a "Pendiente" = todavía no te postulaste: la fecha no tiene sentido.
            fields["applied_at"] = None
            fields["applied_before"] = False
        if payload.application_status in ("en_proceso", "entrevista"):
            fields["last_contact_at"] = now

    if payload.notes is not None:
        fields["notes"] = payload.notes
    if payload.career_session_id is not None:
        fields["career_session_id"] = payload.career_session_id
    if payload.follow_up_done:
        fields["last_contact_at"] = now

    if not fields:
        return current
    fields["updated_at"] = now
    sets = ", ".join(f"{k} = :{k}" for k in fields)
    with Session(engine) as db:
        db.execute(text(f"UPDATE job_offers SET {sets} WHERE id = :id"), {**fields, "id": offer_id})
        db.commit()
    return get_offer(offer_id)


# ── "Volver a evaluar" un aviso (botón de la tarjeta) ────────────────────────
# Busca de nuevo ESE aviso en Google (empresa + puesto + lugar) y lo evalúa con
# las mismas reglas que "Buscar" (_EVAL_PROMPT + verify_meets + cap_score).
# NO guarda: devuelve "antes → después"; el usuario elige Aplicar o dejarla.
# Solo ofertas con datos de internet: lo que vino de un mail nunca va a la IA.

_REEVAL_TTL = 30 * 60
_REEVAL_PROPOSALS: dict[int, tuple[float, dict]] = {}
_REEVAL_FIELDS = ("title", "score", "meets", "gaps", "reason", "aviso_summary", "cv_recommended", "cv_file_id",
                  "posted_text")


class ReevaluateError(RuntimeError):
    pass


class GeminiQuotaError(ReevaluateError):
    """Se llegó al límite de uso de Gemini (429 / RESOURCE_EXHAUSTED)."""


def is_quota_error(exc: BaseException) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    text_ = str(exc)
    return code == 429 or "RESOURCE_EXHAUSTED" in text_ or "429" in text_[:40]


def _reeval_prompt(offer: dict) -> str:
    where = offer.get("location") or "Neuquén / Río Negro"
    # Sin los paréntesis del título guardado: pueden ser un agregado de la IA
    # («(Trainee / Semi-Senior)») y la búsqueda los repetiría como si fueran del aviso.
    title = re.sub(r"\s+", " ", _BRACKETS_RE.sub(" ", offer["title"])).strip() or offer["title"]
    return (
        f"Buscá en Google el aviso de trabajo «{title}» de {offer.get('company') or 'empresa sin nombre'} "
        f"en {where}, Argentina. Abrí el aviso (el sitio de la empresa o el portal) y copiá TODO lo que pide: "
        "el título exacto del aviso, tareas, requisitos, cuáles son excluyentes u obligatorios, años de "
        "experiencia, títulos, licencias de conducir, cursos, régimen y lugar. Copiá los requisitos con las "
        "palabras del aviso. Incluí el link del aviso y la fecha de publicación original si aparece. "
        "Si no encontrás ESE aviso, decilo y no inventes."
    )


PASTED_MAX_CHARS = 12000


async def reevaluate_offer(offer_id: int, pasted_text: str | None = None) -> dict:
    """pasted_text: el texto del aviso que pegó el usuario (cuando Google no lo
    encuentra). Entonces no se busca: se evalúa ese texto con las mismas reglas."""
    offer = get_offer(offer_id)
    if not offer:
        raise ReevaluateError("No encontré la oferta.")
    if offer.get("origin") == "gmail":
        raise ReevaluateError("Esta oferta vino solo de una alerta de Gmail: por privacidad no se manda a la IA.")
    with Session(engine) as db:
        cvs = _cv_catalog(db)
    pasted = (pasted_text or "").strip()
    if pasted:
        if len(pasted) < 80:
            raise ReevaluateError("Pegá el texto completo del aviso (tareas y requisitos).")
        results_text = (f"AVISO PEGADO POR EL USUARIO (empresa: {offer.get('company') or '?'}, "
                        f"puesto: {offer['title']}):\n\n{pasted[:PASTED_MAX_CHARS]}")
        match = await _evaluate_match(offer, results_text, {}, set(), cvs, pasted=True)
        sources = []
    else:
        match, sources = await research_offer(offer, cvs)
    if match is None:
        raise ReevaluateError(
            "No encontré ese aviso en Google (puede que ya no esté publicado). No cambié nada. "
            "Si lo tenés abierto, pegá el texto del aviso." if not pasted else
            "No pude leer un aviso en el texto pegado. No cambié nada.")
    after = {k: match.get(k) for k in _REEVAL_FIELDS}
    after["reason"] = ((after.get("reason") or "") + (" (🔄 vuelta a evaluar con el texto pegado)" if pasted
                                                      else " (🔄 vuelta a evaluar)")).strip()
    after["out_of_zone"] = bool(match.get("out_of_zone"))
    if not after.get("posted_text"):
        after["posted_text"] = offer.get("posted_text")
    _REEVAL_PROPOSALS[offer_id] = (time.monotonic(), after)
    return {"offer_id": offer_id, "before": {k: offer.get(k) for k in _REEVAL_FIELDS}, "after": after,
            "discard_quote": match.get("discard_quote") or "",
            "sources": sources, "pasted": pasted}


async def research_offer(offer: dict, cvs: list[dict]) -> tuple[dict | None, list[str]]:
    """Busca ESE aviso en Google y lo evalúa con las reglas de siempre.
    Devuelve (evaluación o None si no lo encontró, links que usó Google).
    Límite de Gemini → GeminiQuotaError; Google no buscó → ReevaluateError."""
    from google.genai import types

    resp = None
    for attempt in range(2):
        try:
            resp = await _client().aio.models.generate_content(
                model=_MODEL_NAME, contents=_reeval_prompt(offer),
                config=types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())],
                                                   temperature=0.2),
            )
        except Exception as exc:
            if is_quota_error(exc):
                raise GeminiQuotaError("Se llegó al límite de uso de Gemini.") from exc
            print(f"[job_search] Reevaluar «{offer.get('title', '')[:40]}» (intento {attempt + 1}): {exc!r}")
            resp = None
            continue
        if _grounding_uris(resp):
            break
        resp = None
    if resp is None:
        raise ReevaluateError("La IA no llegó a buscar el aviso en Google. Probá de nuevo en un rato.")
    grounding = _grounding_uris(resp)
    redirects = await asyncio.to_thread(_resolve_many, grounding)
    results_text = resp.text or ""
    for short, real in redirects.items():
        results_text = results_text.replace(short, real)
    verified_keys = {k for k in (_url_key_loose(u) for u in redirects.values()) if k}
    sources = [u for u in dict.fromkeys(redirects.values()) if u][:6]
    return await _evaluate_match(offer, results_text, redirects, verified_keys, cvs), sources


async def _evaluate_match(offer: dict, results_text: str, redirects: dict, verified_keys: set,
                          cvs: list[dict], pasted: bool = False) -> dict | None:
    try:
        items = await _evaluate(results_text, cvs)
    except Exception as exc:
        if is_quota_error(exc):
            raise GeminiQuotaError("Se llegó al límite de uso de Gemini.") from exc
        raise
    cleaned = [c for c in (_clean_offer(i, verified_keys, redirects, cvs, source_text=results_text)
                           for i in items) if c]
    target = dedupe_key(offer.get("company"), offer.get("title"))
    match = next((c for c in cleaned if dedupe_key(c["company"], c["title"]) == target), None)
    if match is None and len(cleaned) == 1 and (
            pasted or offer_text.company_key(cleaned[0]["company"]) == offer_text.company_key(offer.get("company"))):
        match = cleaned[0]
    return match


# ── Verificación de las A y B nuevas dentro de «Buscar» ─────────────────────
# La nota de «Buscar» sale del resumen corto de Google; buscando el aviso
# puntual (research_offer) aparece lo que pide de verdad. Solo ofertas que se
# van a guardar por primera vez: una ya guardada no se vuelve a verificar.

VERIFY_MAX_PER_SEARCH = 8
VERIFY_PARALLEL = 3
VERIFY_TIMEOUT_S = 120
_SCORE_ORDER = "ABCDF"
VERIFY_NOTES = {
    "tope": "había más A/B nuevas que el tope de verificación por búsqueda",
    "limite_gemini": "se llegó al límite de uso de Gemini",
    "no_encontrado": "Google no encontró el aviso puntual",
    "error": "falló la verificación",
}


def apply_verification(offer: dict, match: dict, when) -> None:
    """Pisa la evaluación de `offer` con la verificada (match) y deja la marca."""
    old = offer["score"]
    offer["verify_before"] = {"title": offer.get("title"), "score": old}
    for k in _REEVAL_FIELDS:
        if match.get(k) is not None:
            offer[k] = match[k]
    offer["discard_quote"] = match.get("discard_quote") or ""
    offer["out_of_zone"] = bool(match.get("out_of_zone"))
    new = offer["score"]
    if new == old:
        tag = "✔ nota verificada con el aviso"
    elif _SCORE_ORDER.index(new) > _SCORE_ORDER.index(old):
        tag = f"⬇ bajó de {old} a {new} al verificar el aviso"
    else:
        tag = f"⬆ subió de {old} a {new} al verificar el aviso"
    offer["reason"] = f"{offer.get('reason') or ''} ({tag})".strip()
    offer["verified_at"] = when
    offer["verify_note"] = None


async def verify_new_offers(offers: list[dict], cvs: list[dict], when,
                            research=None) -> dict:
    """Verifica (en el lugar) las A/B de `offers`. Nunca hace fallar la búsqueda:
    lo que no se pudo verificar queda con verify_note (→ «Nota sin verificar»)."""
    research = research or research_offer
    targets = [o for o in offers if o["score"] in ("A", "B")]
    stats = {"checked": 0, "lowered": 0, "to_df": 0, "unverified": 0, "quota_hit": False}
    sem = asyncio.Semaphore(VERIFY_PARALLEL)

    async def one(index: int, offer: dict) -> None:
        if index >= VERIFY_MAX_PER_SEARCH:
            offer["verify_note"] = "tope"
            return
        async with sem:
            if stats["quota_hit"]:
                offer["verify_note"] = "limite_gemini"
                return
            try:
                match, _ = await asyncio.wait_for(research(offer, cvs), VERIFY_TIMEOUT_S)
            except GeminiQuotaError:
                stats["quota_hit"] = True
                offer["verify_note"] = "limite_gemini"
                return
            except Exception as exc:
                print(f"[job_search] No se pudo verificar «{offer.get('title', '')[:40]}»: {exc!r}")
                offer["verify_note"] = "error"
                return
        if match is None:
            offer["verify_note"] = "no_encontrado"
            return
        old = offer["score"]
        apply_verification(offer, match, when)
        stats["checked"] += 1
        if _SCORE_ORDER.index(offer["score"]) > _SCORE_ORDER.index(old):
            stats["lowered"] += 1
        if offer["score"] in ("D", "F"):
            stats["to_df"] += 1

    await asyncio.gather(*(one(i, o) for i, o in enumerate(targets)))
    stats["unverified"] = sum(1 for o in targets if o.get("verify_note"))
    return stats


def apply_reevaluation(offer_id: int) -> dict | None:
    """Aplica la propuesta guardada por reevaluate_offer (30 min). None si venció.
    Si queda en D/F y estaba en Resultados → Descartadas (se puede restaurar)."""
    entry = _REEVAL_PROPOSALS.pop(offer_id, None)
    if not entry or time.monotonic() - entry[0] > _REEVAL_TTL:
        return None
    after = entry[1]
    current = get_offer(offer_id) or {}
    title = after.get("title") or current.get("title")
    with Session(engine) as db:
        db.execute(text("""
            UPDATE job_offers SET title = :title, dedupe_key = :dkey,
                   score = :score, meets = :meets, gaps = :gaps, reason = :reason,
                   aviso_summary = COALESCE(NULLIF(:aviso_summary, ''), aviso_summary),
                   cv_recommended = COALESCE(:cv_recommended, cv_recommended),
                   cv_file_id = COALESCE(:cv_file_id, cv_file_id), ai_evaluated = TRUE,
                   posted_text = COALESCE(NULLIF(:posted_text, ''), posted_text),
                   verified_at = now(), verify_note = NULL,
                   -- A Descartadas por la nota o la zona solo si no te postulaste
                   status = CASE WHEN (:score IN ('D', 'F') OR :out_zone) AND status = 'result'
                                      AND COALESCE(application_status, 'pendiente') = 'pendiente'
                                 THEN 'dismissed' ELSE status END,
                   auto_reason = CASE WHEN (:score IN ('D', 'F') OR :out_zone) AND status = 'result'
                                          AND COALESCE(application_status, 'pendiente') = 'pendiente'
                                      THEN CASE WHEN :out_zone THEN 'otra_zona' ELSE 'verificada_df' END
                                      ELSE auto_reason END,
                   updated_at = now()
            WHERE id = :id
        """), {**after, "title": title, "dkey": dedupe_key(current.get("company"), title),
               "posted_text": after.get("posted_text") or "", "out_zone": bool(after.get("out_of_zone")),
               "id": offer_id})
        db.commit()
    return get_offer(offer_id)
