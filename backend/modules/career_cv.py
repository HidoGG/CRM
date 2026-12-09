"""Generación de CV ATS personalizado usando Groq + PDF con fpdf2.

Estilo visual: una hoja, sans-serif limpia, nombre grande, subtítulo azul,
secciones en MAYÚSCULA con línea divisoria — idéntico al CV base de Gabriel.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata

from openai import AsyncOpenAI

from modules.gabriel_profile import GABRIEL_PROFILE

_client = AsyncOpenAI(
    api_key=os.environ["GROQ_API_KEY"],
    base_url="https://api.groq.com/openai/v1",
)
_MODEL = os.getenv("CAREER_MODEL", "openai/gpt-oss-120b")

# Perfil real de Gabriel: viene de la ficha única compartida con el chat.
_GABRIEL_PROFILE = GABRIEL_PROFILE

# ── Prompt de generación ──────────────────────────────────────────────────────

_CV_PROMPT = """Sos un experto en redacción de CVs para el sector industrial y Oil & Gas en Argentina,
especializado en optimización ATS y en CVs de una sola página.

Generá un CV para Gabriel Hidalgo, adaptado específicamente para esta postulación:
PUESTO OBJETIVO: {cargo}
EMPRESA A LA QUE SE POSTULA: {empresa}
KEYWORDS ATS: {keywords}
RESUMEN DEL AVISO: {resumen}

AVISO COMPLETO (transcripción hecha por el asesor que leyó el aviso original — vos no lo ves,
esto es todo lo que pide la empresa):
{detalle}

ANÁLISIS DEL ASESOR (encaje, qué CV usar y QUÉ DESTACAR para este puesto — seguí sus tips):
{analisis}

PEDIDOS PREVIOS DE GABRIEL SOBRE SU CV (respetalos; los datos que él aporta acá son reales):
{notas}

⚠️ Gabriel NO trabaja ni trabajó en {empresa} — se está POSTULANDO ahí. En ningún lugar del CV
puede aparecer texto que dé a entender que ya tiene ese cargo o que ya es empleado de esa
empresa. El nombre de la empresa objetivo NUNCA va en el encabezado del CV.

PERFIL REAL DE GABRIEL — usá SOLO estos datos, no inventés nada:
{perfil}

━━━ FORMATO OBLIGATORIO ━━━
Seguí esta estructura EXACTA usando las etiquetas cortas entre corchetes. Cada etiqueta va SOLA
en su propia línea, sin texto ni símbolos de markdown alrededor (MAL: "**[PERFIL]**",
"### [PERFIL]", "[PERFIL] Técnico con..." — BIEN: una línea que diga únicamente "[PERFIL]").

[SUBTITULO]
El perfil/título profesional real de Gabriel — NUNCA el nombre de {empresa}. Formato: "Título al
que aspira | especialización real" o solo su título técnico. El nombre de la empresa objetivo NO
PUEDE aparecer acá bajo ninguna forma.
  MAL: "Operador Especialista en Kompass" (implica que ya trabaja en Kompass — FALSO)
  BIEN: "Técnico en Petróleo y Gas | Operaciones de Pozo y Sistemas Hidráulicos"

[PERFIL]
2-3 oraciones cortas (40-75 palabras en total). Primera persona implícita — arrancá directo con
el perfil/rol, SIN nombrar a Gabriel ni usar tercera persona ("él", "Gabriel es"). Contenido:
experiencia concreta real + 1-2 logros o certificaciones puntuales +, si corresponde, el objetivo
al que apunta (aclarando que es una postulación, nunca un cargo ya asignado). PROHIBIDO frases de
relleno ("se encuentra preparado para", "cuenta con sólida formación") y PROHIBIDO tercera
persona con nombre propio.
  MAL: "Gabriel Hidalgo es un técnico especializado en sistemas hidráulicos... Busca incorporarse
  como Operador Especialista en Kompass." (tercera persona + implica que el cargo ya es suyo)
  BIEN: "Técnico Superior en Petróleo y Gas con experiencia en intervención de pozos (Pulling), con
  formación en Control de Pozos y Coiled Tubing. Orientado a roles de flowback y pruebas de
  producción en la cuenca neuquina."

[EXPERIENCIA]
Incluí SOLO los trabajos relevantes para este puesto. Está PERMITIDO omitir por completo un
trabajo que no aporte nada al puesto (ej. empleos de hace muchos años sin relación con el rubro)
— NUNCA fuerces bullets vacíos ni frases tipo "- No aplica" en un trabajo sin detalle relevante:
si no aporta, no lo incluyas.
## Título del Puesto en la Empresa
Empresa · Mes Año - Mes Año
_Contexto breve si corresponde (régimen, categoría, etc.) — omitir si no aplica_
- Logro/responsabilidad relevante y real (ver reglas de honestidad abajo antes de usar keywords)
- Logro/responsabilidad
(1 a 4 bullets reales por trabajo — nunca vacíos, nunca genéricos)

[COMPETENCIAS]
**Categoría principal:** ítem, ítem, ítem, ítem
**Categoría 2:** ítem, ítem, ítem
(4-6 filas, ordenadas por relevancia — solo habilidades que Gabriel YA tiene, ver reglas de
honestidad abajo)

[FORMACION]
**Título Académico** — Institución | Fecha
_Materias o detalle relevante (itálica, solo si es relevante para el puesto)_
**Segundo título** — Institución | Estado
IMPORTANTE: para la "Tecnicatura Universitaria en Programación — UTN", SIEMPRE incluí la línea itálica
"Desarrollo de software aplicado a procesos industriales..." tal cual figura en el perfil —
nunca la recortes por espacio. Es lo que deja en claro que estudia programación para aplicarla
a su rubro (Oil & Gas / industria), no para irse del sector — importante para cualquier puesto.

[CERTIFICACIONES]
**Grupo temático**
- Certificación - Institución (horas/cert. si aplica)

━━━ HONESTIDAD — LA REGLA MÁS IMPORTANTE, LEÉLA ANTES DE ESCRIBIR CUALQUIER LÍNEA ━━━
Cada keyword de KEYWORDS ATS es una de estas tres cosas — identificá cuál ANTES de usarla:

a) Nombra el PUESTO o LA TAREA GLOBAL que ofrece {empresa} (ej. "Flow Back", "Operador de X",
   "pruebas de producción"): Gabriel todavía NO lo hizo, es el objetivo de la búsqueda. Solo
   puede aparecer en [SUBTITULO] (como el rol al que aspira, SIN el nombre de la empresa) o en
   [PERFIL] como objetivo explícito ("orientado a roles de X") — NUNCA en [COMPETENCIAS] ni en
   [EXPERIENCIA] como si ya lo supiera hacer.
b) Nombra una tarea, herramienta o equipo puntual que el PERFIL REAL de Gabriel (arriba) prueba
   que manejó (ej. "piletas", "varillas y tubing", "BOP"): es una competencia real, va
   literal en [COMPETENCIAS] o [EXPERIENCIA].
c) Describe una condición o beneficio de la EMPRESA (ej. "ofrecen capacitación", régimen de
   turnos): no es una habilidad de Gabriel, no la pongas como si lo fuera.

Además, siempre:
1. NUNCA inventés dato, fecha, logro, certificación, referencia o contacto que no esté
   EXPLÍCITAMENTE en el perfil real de arriba — ni una palabra ni un nombre inventado.
2. No copies frases textuales del aviso como si fueran logros de Gabriel: adaptá SU experiencia
   real al vocabulario del puesto, sin afirmar que hizo algo que no hizo.
3. Si el AVISO o el ANÁLISIS DEL ASESOR señalan una certificación concreta de Gabriel como relevante (ej.
   "Coiled Tubing"), esa certificación tiene que aparecer en [CERTIFICACIONES] — no se puede
   omitir si es real y fue señalada como relevante.

━━━ REGLAS DE FORMATO Y ESTRUCTURA ━━━
1. Las 6 secciones de arriba son obligatorias y ninguna puede quedar vacía — la única excepción
   es omitir un trabajo puntual de [EXPERIENCIA] por irrelevante (eso sí está permitido).
2. No agregues secciones fuera de las 6 de arriba: nada de "Referencias", "Objetivo", "Idiomas",
   ni una línea genérica tipo "Referencias disponibles a pedido".
3. Máximo 550 palabras en total (una sola página).
4. Respondé SOLO con el contenido del CV — sin comentarios, saludos ni explicaciones antes o
   después del contenido."""


def _sanitize_prompt_field(value: str | None, max_length: int = 800) -> str:
    """Elimina caracteres de control y null bytes, y trunca al límite."""
    if not value:
        return ""
    cleaned = "".join(ch for ch in value if ch.isprintable() or ch in ("\n", "\t"))
    return cleaned[:max_length]


# Espacios y guiones "especiales" que el modelo suele escribir (ej. U+202F entre
# "84" y "hs"). En HTML se ven bien, pero rompen el PDF y ensucian el texto
# guardado, así que se pasan a su equivalente común apenas se genera el CV.
_SPACE_CODEPOINTS = [0x00A0, 0x1680, *range(0x2000, 0x200B), 0x202F, 0x205F, 0x3000]
_ZERO_WIDTH_CODEPOINTS = [0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF]
_DASH_CODEPOINTS = [0x2010, 0x2011, 0x2012, 0x2212]
_TEXT_FIXES = {
    **{c: " " for c in _SPACE_CODEPOINTS},
    **{c: None for c in _ZERO_WIDTH_CODEPOINTS},
    **{c: "-" for c in _DASH_CODEPOINTS},
}


def normalize_cv_text(text: str) -> str:
    """Reemplaza espacios/guiones raros por los comunes y quita caracteres invisibles."""
    return (text or "").translate(_TEXT_FIXES)


async def _groq(prompt: str, temperature: float = 0.25, max_tokens: int = 2500, label: str = "") -> str:
    """Una llamada a Groq; devuelve el texto (normalizado). Avisa si se truncó."""
    response = await _client.chat.completions.create(
        model=_MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=temperature,
        max_tokens=max_tokens,
    )
    choice = response.choices[0]
    if choice.finish_reason == "length":
        print(f"[career_cv] Aviso: la respuesta de Groq se truncó por longitud ({label}).")
    return normalize_cv_text(choice.message.content or "").strip()


async def generate_cv_content(
    empresa: str,
    cargo: str,
    resumen: str,
    keywords: str,
    detalle: str = "",
    analisis: str = "",
    notas: str = "",
) -> str:
    """Genera el contenido del CV adaptado al puesto usando Groq, y lo pasa por
    la revisión automática (review_and_fix) antes de devolverlo."""
    prompt = _CV_PROMPT.format(
        empresa=_sanitize_prompt_field(empresa, 200) or "la empresa",
        cargo=_sanitize_prompt_field(cargo, 200) or "el puesto",
        keywords=_sanitize_prompt_field(keywords, 600),
        resumen=_sanitize_prompt_field(resumen, 800),
        detalle=_sanitize_prompt_field(detalle, 3000) or "(no disponible — usá el resumen y las keywords)",
        analisis=_sanitize_prompt_field(analisis, 3000) or "(no disponible)",
        notas=_sanitize_prompt_field(notas, 2000) or "(ninguno)",
        perfil=_GABRIEL_PROFILE,
    )
    cv_text = await _groq(prompt, label=f"generar cargo={cargo!r} empresa={empresa!r}")
    _warn_missing_sections(cv_text, cargo=cargo, empresa=empresa)
    return await review_and_fix(cv_text, empresa=empresa, cargo=cargo, notas=notas)


# ── Revisión automática del CV ────────────────────────────────────────────────

# Secciones que el prompt prohíbe agregar.
_FORBIDDEN_HEADINGS_RE = re.compile(r"^\W*(referencias|objetivo|idiomas)\b", re.IGNORECASE | re.MULTILINE)


def _deterministic_issues(cv_text: str, empresa: str, notas: str = "") -> list[str]:
    """Chequeos por código (sin IA) de errores típicos. Devuelve la lista de
    problemas encontrados, en lenguaje claro para pasárselos a la IA que corrige."""
    issues: list[str] = []
    sections = _parse_sections(cv_text)
    reference = _GABRIEL_PROFILE + "\n" + (notas or "")

    required = [t for t in _KNOWN_TAGS if t != "EXPERIENCIA"]
    missing = [t for t in required if not any(l.strip() for l in sections.get(t, []))]
    if missing:
        issues.append(f"Faltan o están vacías las secciones: {', '.join('[' + t + ']' for t in missing)}.")
    unknown = _find_unknown_tags(cv_text)
    if unknown:
        issues.append(f"Usaste etiquetas que no existen: {', '.join('[' + t + ']' for t in unknown)}. Usá solo las 6 etiquetas del formato.")

    emp = (empresa or "").strip()
    subtitulo = " ".join(sections.get("SUBTITULO", []))
    if len(emp) >= 3 and emp.lower() not in ("no especificada", "la empresa") and emp.lower() in subtitulo.lower():
        issues.append(f"El [SUBTITULO] menciona a la empresa objetivo ({emp}); Gabriel no trabaja ahí, sacala.")

    perfil = " ".join(sections.get("PERFIL", []))
    if re.search(r"\bGabriel\b|\bHidalgo\b", perfil):
        issues.append("El [PERFIL] está en tercera persona con nombre propio; arrancá directo con el rol.")

    if re.search(r"no aplica", cv_text, re.IGNORECASE):
        issues.append('Aparece "No aplica": si un trabajo no aporta, omitilo entero.')
    if _FORBIDDEN_HEADINGS_RE.search(cv_text):
        issues.append("Agregaste una sección prohibida (Referencias / Objetivo / Idiomas). Sacala.")

    words = len(re.findall(r"\w+", cv_text))
    if words > 620:
        issues.append(f"El CV tiene ~{words} palabras; tiene que quedar en máximo 550 (una hoja).")

    # Años, números de certificado y cargas horarias que no están en el perfil
    # real = datos inventados (o mal copiados).
    bad_years = sorted({y for y in re.findall(r"\b(?:19|20)\d{2}\b", cv_text) if y not in reference})
    if bad_years:
        issues.append(f"Aparecen años que no están en el perfil real: {', '.join(bad_years)}. Revisá las fechas.")
    bad_certs = sorted({c for c in re.findall(r"\b\d{2,}/\d{2}\b", cv_text) if c not in reference})
    if bad_certs:
        issues.append(f"Números de certificado que no existen en el perfil: {', '.join(bad_certs)}.")
    ref_hours = set(re.findall(r"(\d+)\s*hs", reference))
    bad_hours = sorted({h for h in re.findall(r"(\d+)\s*hs", cv_text) if h not in ref_hours}, key=int)
    if bad_hours:
        issues.append(f"Cargas horarias que no están en el perfil: {', '.join(h + ' hs' for h in bad_hours)}.")

    # Cursos "vigentes" y certificaciones que no están en el perfil (mismo control
    # que Búsquedas y el Asistente: modules/profile_claims).
    from modules import profile_claims
    validity = profile_claims.validity_claims(cv_text)
    if validity:
        issues.append(f"Dice «{validity[0]}» de un curso: los cursos son aprobados y no vencen. "
                      "Sacá esa palabra (solo la licencia B1 puede decir vigente).")
    unbacked = [t for t in profile_claims.unbacked_terms(cv_text)
                if t.lower() not in (notas or "").lower()]
    if unbacked:
        issues.append(f"Menciona {', '.join(unbacked)}, que no está en el perfil real. Sacalo.")
    return issues


_FACT_CHECK_PROMPT = """Sos un revisor estricto de CVs. Tu ÚNICO trabajo es detectar datos FALSOS:
cosas que el CV afirma sobre Gabriel y que NO están respaldadas por su perfil real ni por los
datos que él mismo aportó.

PERFIL REAL DE GABRIEL:
{perfil}

DATOS Y PEDIDOS QUE GABRIEL APORTÓ (son verdaderos, aunque no estén en el perfil):
{notas}

PUESTO AL QUE SE POSTULA: {cargo} en {empresa} (Gabriel NO trabaja ahí; es una postulación)

CV A REVISAR:
{cv}

Marcá como problema SOLO:
- Certificaciones, cursos, títulos, empresas, trabajos, fechas, cifras o logros que no existen
  en el perfil ni en los datos de Gabriel.
- Herramientas, equipos o tareas que Gabriel nunca hizo según el perfil, presentadas como
  experiencia o competencia propia (ej. el puesto objetivo listado como si ya lo hubiera hecho).
- Afirmaciones de que ya trabaja o trabajó en {empresa}.
- Datos de contacto/personales distintos a los del perfil.
- Trabajos ubicados en un orden cronológico incorrecto, o datos mezclados entre trabajos.

NO marques: reformulaciones o sinónimos de tareas reales, haber omitido datos, el estilo, la
redacción ni el formato.

Respondé SOLO con JSON válido, sin texto antes ni después:
{{"problemas": ["descripción corta y concreta de cada dato falso", ...]}}
Si no hay ninguno: {{"problemas": []}}"""


async def _ai_fact_check(cv_text: str, empresa: str, cargo: str, notas: str) -> list[str]:
    """Segunda IA (misma Groq, otra consigna) que busca datos inventados.
    Si la llamada falla o devuelve algo ilegible, no bloquea: devuelve []."""
    prompt = _FACT_CHECK_PROMPT.format(
        perfil=_GABRIEL_PROFILE,
        notas=_sanitize_prompt_field(notas, 2000) or "(ninguno)",
        cargo=_sanitize_prompt_field(cargo, 200) or "el puesto",
        empresa=_sanitize_prompt_field(empresa, 200) or "la empresa",
        cv=cv_text,
    )
    try:
        raw = await _groq(prompt, temperature=0.0, max_tokens=1200, label="revisión")
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        data = json.loads(match.group(0)) if match else {}
        problems = data.get("problemas") or []
        return [str(p).strip() for p in problems if str(p).strip()][:10]
    except Exception as exc:
        print(f"[career_cv] La revisión con IA falló (se sigue sin ella): {exc}")
        return []


_FIX_PROMPT = """Sos un experto en CVs para Oil & Gas e industria en Argentina. Una revisión
automática encontró problemas en este CV de Gabriel Hidalgo. Corregí SOLO esos problemas y dejá
todo lo demás igual (mismo formato con etiquetas [SUBTITULO], [PERFIL], [EXPERIENCIA],
[COMPETENCIAS], [FORMACION], [CERTIFICACIONES], cada una sola en su línea).

PROBLEMAS A CORREGIR:
{problemas}

PERFIL REAL DE GABRIEL — la única fuente de verdad:
{perfil}

DATOS Y PEDIDOS QUE GABRIEL APORTÓ (verdaderos; NO los deshagas):
{notas}

PUESTO AL QUE SE POSTULA: {cargo} en {empresa} (Gabriel NO trabaja ahí)

CV ACTUAL:
{cv}

Si un dato es inventado, sacalo o reemplazalo por el dato real del perfil. Respondé SOLO con el
CV corregido completo, sin comentarios antes ni después."""


async def review_and_fix(cv_text: str, empresa: str, cargo: str, notas: str = "") -> str:
    """Revisión automática: chequeos por código + revisión de datos con IA. Si
    encuentra problemas, pide UNA corrección y se queda con la versión que
    tenga menos problemas de formato (nunca entra en bucle)."""
    det = _deterministic_issues(cv_text, empresa, notas)
    ai = await _ai_fact_check(cv_text, empresa, cargo, notas)
    problems = det + ai
    if not problems:
        return cv_text
    print(f"[career_cv] Revisión encontró {len(problems)} problema(s), corrigiendo: {problems}")
    prompt = _FIX_PROMPT.format(
        problemas="\n".join(f"- {p}" for p in problems),
        perfil=_GABRIEL_PROFILE,
        notas=_sanitize_prompt_field(notas, 2000) or "(ninguno)",
        cargo=_sanitize_prompt_field(cargo, 200) or "el puesto",
        empresa=_sanitize_prompt_field(empresa, 200) or "la empresa",
        cv=cv_text,
    )
    try:
        fixed = await _groq(prompt, temperature=0.1, label="corrección")
    except Exception as exc:
        print(f"[career_cv] La corrección automática falló, queda la versión original: {exc}")
        return cv_text
    remaining = _deterministic_issues(fixed, empresa, notas)
    if len(remaining) > len(det):
        print(f"[career_cv] La corrección empeoró el formato ({remaining}); queda la versión original.")
        return cv_text
    if remaining:
        print(f"[career_cv] Aviso: quedaron problemas después de corregir: {remaining}")
    return fixed


# ── Edición del CV por pedido de Gabriel (/groq) ──────────────────────────────

_EDIT_PROMPT = """Sos el asistente que arma el CV de Gabriel Hidalgo. Gabriel te pide un cambio en
su CV actual. Aplicá EXACTAMENTE lo que pide y dejá todo lo demás igual, palabra por palabra.

PEDIDO DE GABRIEL:
{pedido}

CV ACTUAL (formato con etiquetas — mantenelo idéntico):
{cv}

PERFIL REAL DE GABRIEL (referencia):
{perfil}

PEDIDOS ANTERIORES DE GABRIEL (siguen vigentes):
{notas}

PUESTO AL QUE SE POSTULA: {cargo} en {empresa} (Gabriel NO trabaja ahí)

Reglas:
- Si Gabriel aporta un dato nuevo sobre él (un curso, una tarea, una fecha), es verdadero:
  agregalo donde corresponda aunque no esté en el perfil.
- No inventes nada que él no haya dicho ni esté en el perfil.
- Mantené las 6 etiquetas [SUBTITULO] [PERFIL] [EXPERIENCIA] [COMPETENCIAS] [FORMACION]
  [CERTIFICACIONES], cada una sola en su línea, y el mismo estilo de viñetas/negritas.
- El CV tiene que seguir entrando en una hoja (máximo ~550 palabras).

Formato de respuesta OBLIGATORIO:
- Si el pedido implica cambiar el CV:
CAMBIOS: <1 a 3 líneas en lenguaje simple, explicándole a Gabriel qué cambiaste>
===CV===
<el CV completo ya modificado>
- Si es solo una pregunta o no hace falta cambiar nada:
RESPUESTA: <tu respuesta breve>"""


async def edit_cv(
    cv_text: str,
    pedido: str,
    empresa: str,
    cargo: str,
    notas: str = "",
) -> tuple[str | None, str]:
    """Aplica un pedido de Gabriel al CV. Devuelve (cv_nuevo | None, mensaje).
    cv_nuevo es None si no hubo cambio (pregunta, o el resultado salió roto)."""
    prompt = _EDIT_PROMPT.format(
        pedido=_sanitize_prompt_field(pedido, 1500),
        cv=cv_text,
        perfil=_GABRIEL_PROFILE,
        notas=_sanitize_prompt_field(notas, 2000) or "(ninguno)",
        cargo=_sanitize_prompt_field(cargo, 200) or "el puesto",
        empresa=_sanitize_prompt_field(empresa, 200) or "la empresa",
    )
    raw = await _groq(prompt, temperature=0.15, max_tokens=3000, label="edición /groq")

    if "===CV===" not in raw:
        answer = re.sub(r"^\s*RESPUESTA:\s*", "", raw).strip()
        return None, answer or "No entendí el pedido. Probá decirme qué querés cambiar del CV."

    head, new_cv = raw.split("===CV===", 1)
    changes = re.sub(r"^\s*CAMBIOS:\s*", "", head).strip() or "Listo, actualicé el CV."
    new_cv = new_cv.strip()

    # Si la edición rompió el formato (secciones perdidas), no se guarda.
    sections = _parse_sections(new_cv)
    lost = [t for t in _KNOWN_TAGS if t != "EXPERIENCIA" and not any(l.strip() for l in sections.get(t, []))]
    if lost:
        print(f"[career_cv] Edición /groq descartada: perdió secciones {lost}")
        return None, (
            "Intenté aplicar el cambio pero el CV quedó incompleto, así que no lo guardé. "
            "Probá pedirlo de otra forma o más concreto."
        )

    reviewed = await review_and_fix(new_cv, empresa=empresa, cargo=cargo, notas=f"{notas}\n- {pedido}".strip())
    if reviewed != new_cv:
        changes += "\n(La revisión automática además corrigió algún dato que no coincidía con tu perfil.)"
    return reviewed, changes


def _warn_missing_sections(cv_text: str, cargo: str, empresa: str) -> None:
    """Avisa en el log si el CV generado quedó sin contenido en alguna sección
    obligatoria (todas menos [EXPERIENCIA], que puede quedar corta si se omiten
    trabajos irrelevantes a propósito). Solo informativo — no bloquea la
    generación, para no romper el flujo si el modelo se desvía puntualmente.
    """
    sections = _parse_sections(cv_text)
    required = [t for t in _KNOWN_TAGS if t != "EXPERIENCIA"]
    missing = [t for t in required if not any(l.strip() for l in sections.get(t, []))]
    if missing:
        print(
            f"[career_cv] Aviso: CV generado sin contenido en {missing} "
            f"(cargo={cargo!r}, empresa={empresa!r})"
        )
    unknown = _find_unknown_tags(cv_text)
    if unknown:
        # _parse_sections descarta todo el texto bajo una etiqueta no reconocida
        # hasta la próxima etiqueta válida -- esto avisa que eso pasó, para no
        # perder contenido en silencio sin dejar rastro en el log.
        print(
            f"[career_cv] Aviso: el modelo escribió etiqueta(s) no reconocida(s) {unknown} "
            f"-- el texto bajo esa etiqueta se descartó del CV "
            f"(cargo={cargo!r}, empresa={empresa!r})"
        )


# ── Parseo del texto generado ─────────────────────────────────────────────────

# Etiquetas canónicas que espera el resto del código (section_order en
# cv_content_to_html / cv_content_to_pdf usa estas claves exactas).
_KNOWN_TAGS = ["SUBTITULO", "PERFIL", "EXPERIENCIA", "COMPETENCIAS", "FORMACION", "CERTIFICACIONES"]


def _normalize_tag(raw: str) -> str | None:
    """Normaliza el contenido de una etiqueta [TAG] a una de las _KNOWN_TAGS.

    El modelo a veces escribe la etiqueta con el nombre completo que ve en el
    título renderizado (ej. "[PERFIL PROFESIONAL]" en vez de "[PERFIL]",
    "[EXPERIENCIA LABORAL]" en vez de "[EXPERIENCIA]"). Sin esto, esa línea no
    matchea la etiqueta esperada y toda la sección se pierde en silencio.
    """
    cleaned = re.sub(r"[^A-ZÁÉÍÓÚÑ]", "", raw.upper())
    for tag in _KNOWN_TAGS:
        if cleaned.startswith(tag):
            return tag
    return None


def _find_unknown_tags(cv_text: str) -> list[str]:
    """Etiquetas [algo] presentes en el texto que no matchean ninguna _KNOWN_TAGS.

    Señal de que el modelo se desvió del formato pedido: _parse_sections descarta
    todo el contenido bajo una de estas etiquetas hasta la próxima reconocida, así
    que esto sirve para detectar esa pérdida en el log en vez de que pase
    desapercibida.
    """
    unknown = []
    for line in cv_text.split("\n"):
        bare = re.sub(r"^[#*\s]+|[#*\s]+$", "", line.strip())
        m = re.match(r"^\[(.+?)\]\s*$", bare)
        if m and not _normalize_tag(m.group(1)):
            unknown.append(m.group(1))
    return unknown


def _parse_sections(cv_text: str) -> dict[str, list[str]]:
    """Divide el CV en secciones por etiquetas [NOMBRE], tolerando variantes
    del modelo (ver _normalize_tag) y decoración markdown alrededor de la
    etiqueta (ej. "**[PERFIL]**", "### [PERFIL]").

    Una línea que tiene forma de etiqueta ([...] sola en su línea, ignorando
    markdown) pero no matchea ninguna _KNOWN_TAGS CIERRA la sección anterior y
    descarta todo lo que venga después hasta la próxima etiqueta reconocida —
    evita que aparezca basura tipo "[EDUCACIÓN]" (o el contenido que sigue)
    literal en el CV final si el modelo inventa una etiqueta no pedida.
    """
    sections: dict[str, list[str]] = {}
    current = None
    for line in cv_text.split("\n"):
        bare = re.sub(r"^[#*\s]+|[#*\s]+$", "", line.strip())
        m = re.match(r"^\[(.+?)\]\s*$", bare)
        if m:
            tag = _normalize_tag(m.group(1))
            current = tag  # tag válido abre esa sección; None descarta lo que sigue
            if tag:
                sections[current] = []
            continue
        if current is not None:
            sections[current].append(line)
    return sections


# ── HTML para previsualización ────────────────────────────────────────────────

def cv_content_to_html(cv_text: str, cargo: str = "", empresa: str = "") -> str:
    """Convierte el CV generado a HTML con el estilo visual del CV base de Gabriel."""
    sections = _parse_sections(normalize_cv_text(cv_text))

    def esc(s: str) -> str:
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def render_inline(text: str) -> str:
        """Convierte **bold**, _italic_ y texto normal a HTML inline."""
        text = esc(text)
        text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
        text = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<em>\1</em>", text)
        text = re.sub(r"_(.+?)_", r"<em>\1</em>", text)
        return text

    def render_section_lines(lines: list[str]) -> str:
        html = []
        in_job = False
        for raw in lines:
            line = raw.rstrip()
            if not line:
                if in_job:
                    html.append('<div class="cv-job-gap"></div>')
                continue
            # Job title (## prefix)
            if line.lstrip().startswith("## "):
                title = line.lstrip()[3:]
                html.append(f'<p class="cv-job-title">{esc(title)}</p>')
                in_job = True
            # Company · Date line (contains · and no ## prefix, likely after a job title)
            elif re.search(r"·", line.lstrip()) and not line.lstrip().startswith("-"):
                html.append(f'<p class="cv-company">{render_inline(line.strip())}</p>')
            # Context line (_text_)
            elif re.match(r"^\s*_(.+)_\s*$", line):
                inner = re.match(r"^\s*_(.+)_\s*$", line).group(1)
                html.append(f'<p class="cv-context">{esc(inner)}</p>')
            # Bullet
            elif re.match(r"^\s*[-•]\s+", line):
                content = re.sub(r"^\s*[-•]\s+", "", line)
                html.append(f'<li>{render_inline(content)}</li>')
            # Competency: **Category:** value
            elif re.match(r"^\s*\*\*", line):
                html.append(f'<p class="cv-body">{render_inline(line.strip())}</p>')
            # Regular paragraph
            elif line.strip():
                html.append(f'<p class="cv-body">{render_inline(line.strip())}</p>')

        # Wrap consecutive <li> in <ul>
        result = "\n".join(html)
        result = re.sub(r"(<li>.*?</li>\n?)+", lambda m: f"<ul>\n{m.group()}</ul>", result, flags=re.DOTALL)
        return result

    subtitle = " ".join(l.strip() for l in sections.get("SUBTITULO", []) if l.strip())
    perfil_lines = sections.get("PERFIL", [])
    perfil_html = " ".join(l.strip() for l in perfil_lines if l.strip())

    section_order = [
        ("PERFIL", "PERFIL PROFESIONAL"),
        ("EXPERIENCIA", "EXPERIENCIA LABORAL"),
        ("COMPETENCIAS", "COMPETENCIAS TÉCNICAS"),
        ("FORMACION", "FORMACIÓN ACADÉMICA"),
        ("CERTIFICACIONES", "CERTIFICACIONES Y HABILITACIONES"),
    ]

    body_html = ""
    for key, label in section_order:
        lines = sections.get(key, [])
        if key == "PERFIL":
            if perfil_html:
                body_html += f"""
<section>
  <div class="cv-section-header"><span>{esc(label)}</span></div>
  <p class="cv-body cv-perfil">{esc(perfil_html)}</p>
</section>"""
        else:
            content = render_section_lines(lines)
            if content.strip():
                body_html += f"""
<section>
  <div class="cv-section-header"><span>{esc(label)}</span></div>
  {content}
</section>"""

    contact_line = "299-329-7977 &nbsp;|&nbsp; gabriel.hid.orl@gmail.com &nbsp;|&nbsp; linkedin.com/in/hidalgogabrielo &nbsp;|&nbsp; Plottier, Neuquén &nbsp;|&nbsp; Disponibilidad inmediata &nbsp;|&nbsp; Lic. B1"

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    font-family: Calibri, 'Segoe UI', Arial, Helvetica, sans-serif;
    font-size: 10.5pt;
    color: #111;
    background: #fff;
    padding: 22px 32px 28px;
    max-width: 800px;
    line-height: 1.35;
  }}
  .cv-name {{
    font-size: 28pt;
    font-weight: 900;
    letter-spacing: -0.5px;
    line-height: 1;
    color: #0f0f0f;
    margin-bottom: 3px;
  }}
  .cv-subtitle {{
    font-size: 10.5pt;
    font-weight: 400;
    color: #1e40af;
    margin-bottom: 3px;
  }}
  .cv-contact {{
    font-size: 9pt;
    color: #555;
    margin-bottom: 10px;
  }}
  .cv-header-rule {{
    border: none;
    border-top: 1.5px solid #111;
    margin: 8px 0 12px;
  }}
  .cv-section-header {{
    border-bottom: 1.5px solid #111;
    margin: 10px 0 5px;
    padding-bottom: 2px;
  }}
  .cv-section-header span {{
    font-size: 9pt;
    font-weight: 700;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: #0f0f0f;
  }}
  .cv-job-title {{
    font-size: 10.5pt;
    font-weight: 700;
    color: #0f0f0f;
    margin-top: 6px;
    margin-bottom: 1px;
  }}
  .cv-company {{
    font-size: 9.5pt;
    color: #1e40af;
    font-style: italic;
    margin-bottom: 1px;
  }}
  .cv-context {{
    font-size: 8.5pt;
    color: #555;
    font-style: italic;
    margin-bottom: 2px;
  }}
  .cv-perfil {{
    margin-top: 4px;
  }}
  .cv-body {{
    font-size: 9.5pt;
    margin-bottom: 2px;
    color: #1a1a1a;
  }}
  .cv-job-gap {{ margin-top: 5px; }}
  ul {{
    margin: 2px 0 3px 14px;
    padding: 0;
    list-style: disc;
  }}
  li {{
    font-size: 9.5pt;
    margin-bottom: 1.5px;
    color: #1a1a1a;
  }}
  section {{ margin-bottom: 4px; }}
  strong {{ font-weight: 700; }}
  em {{ font-style: italic; color: #1e40af; }}
</style>
</head>
<body>
<header>
  <div class="cv-name">GABRIEL HIDALGO</div>
  <div class="cv-subtitle">{esc(subtitle) if subtitle else esc(cargo)}</div>
  <div class="cv-contact">{contact_line}</div>
  <hr class="cv-header-rule">
</header>
{body_html}
</body>
</html>"""


# ── PDF con fpdf2 ─────────────────────────────────────────────────────────────

def _to_latin1(s: str) -> str:
    """Convierte a Latin-1 para las fuentes built-in de fpdf2.

    Todo lo que no entra en Latin-1 se transforma en un equivalente visual antes
    de caer al "?" (ver normalize_cv_text para espacios y guiones especiales).
    """
    s = normalize_cv_text(s)
    replacements = {
        "•": "-", "–": "-", "—": "-",
        "“": '"', "”": '"', "‘": "'", "’": "'",
        "…": "...", "→": "->", "←": "<-", "≥": ">=", "≤": "<=",
        "✓": "-", "✔": "-", "€": "EUR",
    }
    for c, r in replacements.items():
        s = s.replace(c, r)
    # Lo que quede fuera de Latin-1: intentar descomponer (ej. "ē" → "e")
    out = []
    for ch in s:
        if ord(ch) < 256:
            out.append(ch)
            continue
        base = unicodedata.normalize("NFKD", ch).encode("latin-1", errors="ignore").decode("latin-1")
        out.append(base or "?")
    return "".join(out)


def _build_cv_pdf(cv_text: str, cargo: str, k: float):
    """Arma el PDF del CV con todos los tamaños multiplicados por k (1.0 = normal).

    Devuelve el objeto FPDF ya renderizado; el llamador revisa cuántas páginas
    ocupó (ver cv_content_to_pdf).
    """
    from fpdf import FPDF

    # Paleta de colores
    C_BLACK = (15, 15, 15)
    C_BLUE = (30, 64, 175)
    C_GRAY = (90, 90, 90)
    C_LINE = (15, 15, 15)

    ltr = _to_latin1
    LH = 4.5 * k  # alto de línea del cuerpo

    sections = _parse_sections(cv_text)

    pdf = FPDF()
    pdf.set_margins(14, 12 * k, 14)
    # Margen inferior de 10 mm (el de fábrica es ~20 mm y desperdicia media línea de hoja)
    pdf.set_auto_page_break(True, margin=10)
    pdf.add_page()

    PAGE_W = pdf.w - 28  # content width (margins 14+14)

    # ── Encabezado ────────────────────────────────────────────────────────────
    pdf.set_font("Helvetica", "B", 22 * k)
    pdf.set_text_color(*C_BLACK)
    pdf.cell(PAGE_W, 9 * k, "GABRIEL HIDALGO", new_x="LMARGIN", new_y="NEXT")

    subtitle = " ".join(l.strip() for l in sections.get("SUBTITULO", []) if l.strip())
    if not subtitle:
        subtitle = cargo
    pdf.set_font("Helvetica", "", 10 * k)
    pdf.set_text_color(*C_BLUE)
    pdf.cell(PAGE_W, 5 * k, ltr(subtitle), new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", "", 8 * k)
    pdf.set_text_color(*C_GRAY)
    contact = "299-329-7977  |  gabriel.hid.orl@gmail.com  |  linkedin.com/in/hidalgogabrielo  |  Plottier, Neuquén  |  Disp. inmediata  |  Lic. B1"
    pdf.cell(PAGE_W, 5 * k, ltr(contact), new_x="LMARGIN", new_y="NEXT")

    # Línea divisoria bajo el header
    pdf.set_draw_color(*C_LINE)
    pdf.set_line_width(0.5)
    y = pdf.get_y() + 2 * k
    pdf.line(14, y, pdf.w - 14, y)
    pdf.ln(4 * k)

    # ── Helper: título de sección ────────────────────────────────────────────
    def section_header(label: str):
        pdf.set_font("Helvetica", "B", 8 * k)
        pdf.set_text_color(*C_BLACK)
        pdf.cell(PAGE_W, 5 * k, ltr(label.upper()), new_x="LMARGIN", new_y="NEXT")
        y2 = pdf.get_y()
        pdf.set_draw_color(*C_LINE)
        pdf.set_line_width(0.4)
        pdf.line(14, y2, pdf.w - 14, y2)
        pdf.ln(2 * k)

    # ── Helper: texto con fragmentos bold/italic ──────────────────────────────
    def write_mixed(line: str, base_size: float = 9.0, color=C_BLACK):
        """Escribe una línea con **bold**, _italic_ y *italic* intercalados."""
        # Splitea por tokens **bold**, *italic* e _italic_
        tokens = re.split(r"(\*\*[^*]+\*\*|\*[^*]+\*|_[^_]+_)", line)
        for tok in tokens:
            if tok.startswith("**") and tok.endswith("**") and len(tok) > 4:
                pdf.set_font("Helvetica", "B", base_size * k)
                pdf.set_text_color(*color)
                pdf.write(LH, ltr(tok[2:-2]))
            elif len(tok) > 2 and ((tok.startswith("_") and tok.endswith("_"))
                                   or (tok.startswith("*") and tok.endswith("*"))):
                pdf.set_font("Helvetica", "I", (base_size - 0.5) * k)
                pdf.set_text_color(*C_GRAY)
                pdf.write(LH, ltr(tok[1:-1]))
            else:
                pdf.set_font("Helvetica", "", base_size * k)
                pdf.set_text_color(*color)
                pdf.write(LH, ltr(tok))

    def body_line(line: str, size: float = 9.0, color=C_BLACK,
                  font_style: str = "", indent: float = 0):
        """Imprime una línea con multi-cell para word-wrap correcto."""
        if indent:
            pdf.set_x(14 + indent)
        pdf.set_font("Helvetica", font_style, size * k)
        pdf.set_text_color(*color)
        avail = PAGE_W - indent
        pdf.multi_cell(avail, LH, ltr(line), new_x="LMARGIN", new_y="NEXT")

    # ── Renderizado de secciones ─────────────────────────────────────────────

    def render_lines(lines: list[str]):
        for raw in lines:
            line = raw.rstrip()
            if not line:
                pdf.ln(2 * k)
                continue
            # Job title (## prefix)
            if line.lstrip().startswith("## "):
                title = line.lstrip()[3:]
                pdf.ln(2 * k)
                body_line(title, size=10.0, font_style="B", color=C_BLACK)
            # Company · Date
            elif re.search(r"·", line.lstrip()) and not line.lstrip().startswith("-"):
                body_line(line.strip(), size=9.0, font_style="I", color=C_BLUE)
            # Context line _text_
            elif re.match(r"^\s*_(.+)_\s*$", line):
                inner = re.match(r"^\s*_(.+)_\s*$", line).group(1)
                body_line(inner, size=8.0, font_style="I", color=C_GRAY)
            # Línea entera en *cursiva* (ej. materias de la carrera)
            elif re.match(r"^\*(?!\*)(.+)(?<!\*)\*$", line.strip()):
                body_line(line.strip()[1:-1], size=8.0, font_style="I", color=C_GRAY)
            # Bullet
            elif re.match(r"^\s*[-•]\s+", line):
                content = re.sub(r"^\s*[-•]\s+", "", line)
                pdf.set_x(14 + 4)
                write_mixed("- " + content, base_size=9.0, color=C_BLACK)
                pdf.ln()
            # Competency: **Category:** value
            elif re.match(r"^\s*\*\*", line):
                pdf.set_x(14)
                write_mixed(line.strip(), base_size=9.0, color=C_BLACK)
                pdf.ln()
            # Regular
            elif line.strip():
                body_line(line.strip(), size=9.0, color=C_BLACK)

    section_order = [
        ("PERFIL", "PERFIL PROFESIONAL"),
        ("EXPERIENCIA", "EXPERIENCIA LABORAL"),
        ("COMPETENCIAS", "COMPETENCIAS TÉCNICAS"),
        ("FORMACION", "FORMACIÓN ACADÉMICA"),
        ("CERTIFICACIONES", "CERTIFICACIONES Y HABILITACIONES"),
    ]

    for key, label in section_order:
        lines = sections.get(key, [])
        # Omite secciones vacías
        if not any(l.strip() for l in lines):
            continue
        section_header(label)
        if key == "PERFIL":
            perfil_text = " ".join(l.strip() for l in lines if l.strip())
            if perfil_text:
                body_line(perfil_text, size=9.0)
        else:
            render_lines(lines)
        pdf.ln(1 * k)

    return pdf


# Escalas que se prueban hasta que el CV entre en una sola hoja (1.0 = tamaño normal)
_PDF_SCALES = [round(1.0 - 0.02 * i, 2) for i in range(0, 15)]  # 1.00 → 0.72


def cv_content_to_pdf(cv_text: str, cargo: str = "", empresa: str = "") -> bytes:
    """Genera el PDF del CV en UNA sola hoja, con el estilo visual del CV base.

    Si con el tamaño normal el contenido se pasa a una segunda hoja, se vuelve a
    armar el PDF achicando de a poco tipografía y espaciado hasta que entre.
    """
    cv_text = normalize_cv_text(cv_text)
    pdf = None
    for k in _PDF_SCALES:
        pdf = _build_cv_pdf(cv_text, cargo, k)
        if pdf.page_no() == 1:
            return bytes(pdf.output())
    print(
        f"[career_cv] Aviso: el CV no entra en una hoja ni con escala {_PDF_SCALES[-1]} "
        f"(cargo={cargo!r}, empresa={empresa!r}) — se entrega con {pdf.page_no()} hojas."
    )
    return bytes(pdf.output())
