""""Cumple" solo con datos del perfil (control sin IA)."""
from modules.job_search import CONFIRM_PREFIX, _clean_offer, verify_meets


def test_cumple_respaldado_por_el_perfil_queda():
    meets, confirm = verify_meets([
        {"requisito": "Licencia de conducir B1", "dato_del_perfil": "Licencia: B1 vigente"},
        {"requisito": "Experiencia en pulling", "dato_del_perfil": "operaciones de Pulling pesado"},
        {"requisito": "Curso de H2S", "dato_del_perfil": "Ácido Sulfhídrico Básico (H2S)"},
    ])
    assert meets == ["Licencia de conducir B1", "Experiencia en pulling", "Curso de H2S"]
    assert confirm == []


def test_respaldo_inventado_o_del_aviso_pasa_a_confirmar():
    meets, confirm = verify_meets([
        {"requisito": "Licencia profesional D2", "dato_del_perfil": "Licencia profesional D2 vigente"},
        {"requisito": "Manejo de autoelevador", "dato_del_perfil": "manejo de autoelevador"},
        {"requisito": "Well Control vigente", "dato_del_perfil": "Well Control vigente"},
        {"requisito": "Disponibilidad", "dato_del_perfil": ""},
        "Inglés avanzado",  # formato viejo, sin respaldo
    ])
    assert meets == []
    # "vigente" se saca (los cursos no vencen) y el punto igual queda "a confirmar"
    assert confirm == ["Licencia profesional D2", "Manejo de autoelevador", "Well Control",
                       "Disponibilidad", "Inglés avanzado"]


def test_clean_offer_guarda_a_confirmar_en_gaps():
    offer = _clean_offer({
        "puesto": "Operario de boca de pozo", "score": "B",
        "cumple": [{"requisito": "Habilitación de enganchador", "dato_del_perfil": "habilitado para Enganchador"},
                   {"requisito": "Carnet de grúa", "dato_del_perfil": "carnet de grúa"}],
        "no_cumple": ["3 años de experiencia"],
        "a_confirmar": ["Libreta sanitaria"],
    }, verified_keys=set())
    assert offer["meets"] == "Habilitación de enganchador"
    assert offer["gaps"].split("\n") == [
        "3 años de experiencia", f"{CONFIRM_PREFIX}Carnet de grúa", f"{CONFIRM_PREFIX}Libreta sanitaria",
    ]


# ── Etapa 4: tope a la nota y "experiencia en Vaca Muerta" ──────────────────

from modules.job_search import EXCLUDING_PREFIX, cap_score, verify_meets as _vm, verify_reason as _vr
from modules import profile_claims as _pc

_SUMMARY = "Operario de pulling para Añelo. Requisitos: secundario completo, experiencia en pulling, licencia."


def test_excluyente_que_no_cumple_baja_a_C():
    assert cap_score("A", [f"{EXCLUDING_PREFIX}Licencia profesional"], ["Licencia profesional"], _SUMMARY) == (
        "C", "nota ajustada de A a C: no cumplís un requisito excluyente")
    # si ya era C o peor no se toca
    assert cap_score("D", ["x"], ["x"], _SUMMARY) == ("D", "")


def test_requisito_que_no_cumple_impide_A():
    score, note = cap_score("A", ["3 años de experiencia"], [], _SUMMARY)
    assert score == "B" and "no cumplís" in note
    # los "A confirmar" no cuentan como que no cumple
    assert cap_score("A", ["A confirmar: inglés"], [], _SUMMARY) == ("A", "")


def test_sin_resumen_del_aviso_como_mucho_B():
    assert cap_score("A", [], [], "")[0] == "B"
    assert cap_score("B", [], [], "") == ("B", "")


def test_experiencia_en_vaca_muerta_no_es_del_perfil():
    assert _pc.zone_experience_claims("Tiene experiencia en Vaca Muerta como enganchador") == ["Vaca Muerta"]
    assert _pc.zone_experience_claims("Experiencia previa en yacimientos de Añelo") == ["Añelo"]
    # lo que FALTA o lo que pide el aviso no cuenta
    assert _pc.zone_experience_claims("Le falta experiencia en Vaca Muerta") == []
    assert _pc.zone_experience_claims("El aviso pide experiencia en Vaca Muerta") == []
    # la oferta es en Vaca Muerta, pero no se dice que él trabajó ahí
    assert _pc.zone_experience_claims("Buena oferta en Vaca Muerta; tiene experiencia en pulling") == []
    meets, confirm = _vm([{"requisito": "Experiencia en Vaca Muerta",
                           "dato_del_perfil": "Maniobras en torre y boca de pozo"}])
    assert meets == [] and "Comodoro Rivadavia" in confirm[0]
    assert "Comodoro Rivadavia" in _vr("Encaja: tiene experiencia en Vaca Muerta en pulling.")
    assert _vr("Encaja por su experiencia en pulling.") == "Encaja por su experiencia en pulling."


def test_excluyente_u_obligatorio_escrito_en_no_cumple():
    assert cap_score("B", ["Experiencia específica excluyente en actuadores"], [], _SUMMARY)[0] == "C"
    assert cap_score("B", ["Residencia obligatoria en Rincón de los Sauces"], [], _SUMMARY)[0] == "C"
    # en "A confirmar" no cuenta (no se sabe si lo cumple)
    assert cap_score("B", ["A confirmar: curso obligatorio de manejo"], [], _SUMMARY) == ("B", "")


def test_motivo_de_error_de_gmail_sin_datos():
    from modules.job_search import gmail_error_reason

    class Resp:
        status = 429
    class HttpError(Exception):
        resp = Resp()
    assert "limitó" in gmail_error_reason(HttpError("https://gmail/…/messages/abc"))
    assert gmail_error_reason(TimeoutError()) == "Gmail tardó demasiado en responder"
    assert gmail_error_reason(ConnectionResetError()) == "se cortó la conexión con Gmail"
    assert gmail_error_reason(ValueError("x")) == "error ValueError"
