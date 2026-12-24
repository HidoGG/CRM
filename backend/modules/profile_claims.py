"""Control SIN IA de lo que las IAs dicen sobre Gabriel.

Reglas fijas contra GABRIEL_PROFILE (la única fuente):
- Respaldo: una cita tiene que estar en el perfil "en positivo" (sin las
  advertencias tipo "no afirmar que trabajó con lazos de control", que
  contienen palabras que NO son datos de Gabriel).
- Vigencia: los cursos son aprobados y sin vencimiento → nunca "vigente",
  "al día", "renovado" ni "actualizado". Única excepción: la licencia B1.
- Certificaciones / habilidades: lista de las que las IAs suelen inventar;
  si una frase nombra alguna que no está en el perfil, se marca.

Lo usan la evaluación de Búsquedas (job_search), el Asistente (career_agent)
y la revisión del CV (career_cv).
"""
from __future__ import annotations

import re

from modules.gabriel_profile import GABRIEL_PROFILE
from modules.offer_text import plain

# ── Perfil "en positivo" ─────────────────────────────────────────────────────

_WARNING_WORDS = re.compile(r"\bNO\b|NUNCA|no afirmar|no mencionar|no presentarlo|ÚNICAS|SIN experiencia",
                            re.IGNORECASE)


def _positive_profile(profile: str) -> str:
    # Paréntesis con advertencias: "(NO hacía mantenimiento: …)" — pueden ocupar varias líneas.
    out = re.sub(r"\([^()]*\)", lambda m: " " if _WARNING_WORDS.search(m.group(0)) else m.group(0),
                 profile, flags=re.DOTALL)
    # Oraciones con advertencias: "SIN experiencia laboral en el área: no afirmar que …."
    out = re.sub(r"[^.\n]*(?:SIN experiencia|no afirmar|NUNCA)[^.\n]*\.?",
                 " ", out, flags=re.IGNORECASE)
    return out


POSITIVE_PROFILE = _positive_profile(GABRIEL_PROFILE)
_PROFILE_PLAIN = f" {plain(POSITIVE_PROFILE)} "


def is_backed(quote: str | None, min_words: int = 2) -> bool:
    """¿La cita está textualmente en el perfil (en positivo)?"""
    q = plain(quote)
    return len(q.split()) >= min_words and f" {q} " in _PROFILE_PLAIN


# ── Vigencia ─────────────────────────────────────────────────────────────────

_VALIDITY_RE = re.compile(
    r"(?P<lead>[\s,]*)\b(?P<word>vigentes?|al d[ií]a|renovad[oa]s?|actualizad[oa]s?|en regla)\b",
    re.IGNORECASE,
)
# "Licencia B1 vigente", "licencia de conducir B1 vigente" — pero no "licencia B1 y cursos vigentes".
_LICENSE_RE = re.compile(r"\blicencia\b(?:(?!\by\b)[^.,;\n]){0,20}$", re.IGNORECASE)


def validity_claims(text: str | None) -> list[str]:
    """Palabras de vigencia que NO hablan de la licencia ("cursos vigentes")."""
    found = []
    for m in _VALIDITY_RE.finditer(text or ""):
        if not _LICENSE_RE.search((text or "")[:m.start("word")]):
            found.append(m.group("word"))
    return found


def strip_validity(text: str | None) -> str:
    """Saca "vigente(s)", "al día", "renovado"… salvo junto a "licencia"."""
    value = text or ""

    def repl(m: re.Match) -> str:
        return m.group(0) if _LICENSE_RE.search(value[:m.start("word")]) else ""

    out = _VALIDITY_RE.sub(repl, value)
    out = re.sub(r"\s+([,.;:)])", r"\1", out)       # "cursos ." → "cursos."
    out = re.sub(r"\by\s*([.,;])", r"\1", out)        # "cursos y ." colgado
    return re.sub(r"[ \t]{2,}", " ", out).strip()


# ── Certificaciones y habilidades que las IAs suelen inventar ────────────────
# (nombre para mostrar, forma sin acentos). Las que SÍ están en el perfil
# quedan respaldadas solas; las que no, se marcan.
_CERT_TERMS: tuple[tuple[str, str], ...] = (
    ("H2S Alive", "h2s alive"), ("IADC", "iadc"), ("IWCF", "iwcf"), ("WellSharp", "wellsharp"),
    ("RigPass", "rigpass"), ("OPITO", "opito"), ("BOSIET", "bosiet"), ("HUET", "huet"),
    ("OSHA", "osha"), ("NFPA", "nfpa"), ("manejo defensivo", "manejo defensivo"),
    ("licencia profesional", "licencia profesional"), ("carnet de grúa", "carnet de grua"),
    ("puente grúa", "puente grua"), ("hidrogrúa", "hidrogrua"), ("autoelevador", "autoelevador"),
    ("izaje", "izaje"), ("rigger", "rigger"), ("señalero", "senalero"), ("soldadura", "soldadura"),
    ("soldador", "soldador"), ("espacios confinados", "espacios confinados"),
    ("lucha contra incendio", "lucha contra incendio"), ("brigadista", "brigadista"),
    ("ATS", "ats"), ("permisos de trabajo", "permisos de trabajo"),
    ("permiso de trabajo", "permiso de trabajo"), ("ISO 9001", "iso 9001"), ("ISO 14001", "iso 14001"),
    ("ISO 45001", "iso 45001"), ("Six Sigma", "six sigma"), ("PLC", "plc"), ("SCADA", "scada"),
    ("DCS", "dcs"), ("HMI", "hmi"), ("SAP", "sap"), ("Excel avanzado", "excel avanzado"),
    ("inglés avanzado", "ingles avanzado"), ("inglés intermedio", "ingles intermedio"),
    ("inglés fluido", "ingles fluido"), ("bilingüe", "bilingue"),
    ("mantenimiento preventivo", "mantenimiento preventivo"), ("calibración", "calibracion"),
    ("lazos de control", "lazos de control"),
    # Las del perfil (quedan respaldadas): así una frase con varias se revisa entera.
    ("H2S", "h2s"), ("Control de Pozos", "control de pozos"), ("Well Control", "well control"),
    ("Trabajo en Altura", "trabajo en altura"), ("BOP", "bop"), ("Coiled Tubing", "coiled tubing"),
    ("RCP", "rcp"), ("Primeros Auxilios", "primeros auxilios"), ("AutoCAD", "autocad"),
    ("SSMA", "ssma"),
)


# Palabras que indican que la frase habla de lo que FALTA ("aunque le falta soldadura").
_LACK_CUES = re.compile(r"\b(sin|falta|faltan|menor|menos|no tiene|no cuenta|no posee|carece|aunque|"
                        r"pero|salvo|excepto|pide|piden|exige|exigen|requiere|requieren|deberia|"
                        r"a confirmar|no figura)\b")


def unbacked_terms(text: str | None, skip_lacks: bool = False) -> list[str]:
    """Certificaciones / habilidades nombradas en el texto que NO están en el perfil.

    skip_lacks=True (para el motivo 📌): no cuenta las que aparecen después de un
    "sin / le falta / aunque / pide…" en la misma frase: ahí se dice que NO las tiene.
    """
    value = f" {plain(text)} "
    found = []
    for name, term in _CERT_TERMS:
        pos = value.find(f" {term} ")
        if pos < 0 or f" {term} " in _PROFILE_PLAIN:
            continue
        if skip_lacks and _LACK_CUES.search(value[max(0, pos - 80):pos]):
            continue
        found.append(name)
    return found


# ── Experiencia "en Vaca Muerta" ─────────────────────────────────────────────
# Su experiencia de pozo (DLS) fue en Comodoro Rivadavia: la IA a veces dice que
# "tiene experiencia en Vaca Muerta" porque la oferta es de ahí.

WELL_EXPERIENCE_PLACE = "Comodoro Rivadavia"
_ZONES = (("Vaca Muerta", "vaca muerta"), ("Añelo", "anelo"), ("Cuenca Neuquina", "cuenca neuquina"),
          ("Rincón de los Sauces", "rincon de los sauces"))
_ZONE_EXPERIENCE_RE = re.compile(
    r"\b(?:experiencia|experiencia previa|trabajo|trabajo previo|trabajado|trabajo en campo|trayectoria|"
    r"conoce|conocimiento)\b[^.;,\n]{0,25}?\b(?:en|de)\s+(?:la\s+|el\s+|yacimientos?\s+de\s+)?"
    r"(" + "|".join(t for _, t in _ZONES) + r")\b")


def zone_experience_claims(text: str | None) -> list[str]:
    """Zonas donde el texto dice que Gabriel TIENE experiencia y el perfil no
    respalda (no cuenta "sin experiencia en Vaca Muerta", "pide experiencia…")."""
    value = f" {plain(text)} "
    found = []
    for m in _ZONE_EXPERIENCE_RE.finditer(value):
        if _LACK_CUES.search(value[max(0, m.start() - 40):m.start() + 1]):
            continue
        name = next(n for n, t in _ZONES if t == m.group(1))
        if name not in found:
            found.append(name)
    return found


def zone_note(zones: list[str]) -> str:
    return (f"tu experiencia de pozo es en {WELL_EXPERIENCE_PLACE}, no en {' / '.join(zones)}"
            if zones else "")


# ── Asistente: aclaración automática al final de la respuesta ────────────────

def assistant_notes(reply: str | None, email_body: str | None = None) -> str:
    """Texto a agregar al final de una respuesta del Asistente ('' si está todo bien).

    No se reescribe la respuesta (puede estar citando el aviso): se aclara."""
    notes = []
    if validity_claims(reply):
        notes.append("Tus cursos figuran como aprobados y sin vencimiento: si la respuesta dice "
                     "que algún curso está «vigente» o «al día», no sale de tu perfil (si es lo "
                     "que pide el aviso, confirmá vos si lo tenés).")
    missing = unbacked_terms(email_body)
    if missing:
        notes.append(f"El email menciona {', '.join(missing)}, que no figura en tu perfil: "
                     "revisalo antes de mandarlo.")
    if not notes:
        return ""
    return "\n\n---\n⚠ Control automático: " + " ".join(notes)
