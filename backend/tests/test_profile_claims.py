"""Control sin IA de lo que las IAs dicen de Gabriel (casos reales de dic. 2026)."""
from modules import profile_claims as pc
from modules.job_search import CONFIRM_PREFIX, _clean_offer, verify_meets, verify_reason


def test_advertencias_del_perfil_no_sirven_de_respaldo():
    # El perfil dice "no afirmar que … trabajó con lazos de control" y "NUNCA 'H2S Alive'"
    assert not pc.is_backed("lazos de control")
    assert not pc.is_backed("H2S Alive")
    assert not pc.is_backed("mantenimiento preventivo de equipos de pozo")
    assert pc.is_backed("Ácido Sulfhídrico Básico (H2S)")
    assert pc.is_backed("Licencia: B1 vigente")


def test_vigente_solo_para_la_licencia():
    assert pc.strip_validity(
        "Excelente encaje por contar con habilitación formal de Enganchador y cursos técnicos vigentes."
    ) == "Excelente encaje por contar con habilitación formal de Enganchador y cursos técnicos."
    assert pc.strip_validity("Licencia B1 vigente") == "Licencia B1 vigente"
    assert pc.strip_validity("Licencia B1 vigente y cursos al día") == "Licencia B1 vigente y cursos"
    assert pc.validity_claims("Curso de H2S vigente") == ["vigente"]
    assert pc.validity_claims("Licencia de conducir B1 vigente") == []


def test_certificaciones_que_no_estan_en_el_perfil():
    assert pc.unbacked_terms("Experiencia aplicando permisos ATS y protocolos HSE en DLS") == ["ATS"]
    assert pc.unbacked_terms("Cursos de H2S, Control de Pozos, Trabajo en Altura") == []
    assert pc.unbacked_terms("Curso H2S Alive e IWCF") == ["H2S Alive", "IWCF"]


def test_caso_68_enganchadores_bpoma():
    meets, confirm = verify_meets([
        {"requisito": "Cursos de H2S, Control de Pozos, Trabajo en Altura vigentes",
         "dato_del_perfil": "Trabajo en Altura"},
        {"requisito": "Habilitación como Enganchador", "dato_del_perfil": "habilitado para Enganchador"},
    ])
    assert meets == ["Cursos de H2S, Control de Pozos, Trabajo en Altura", "Habilitación como Enganchador"]
    assert confirm == []
    assert verify_reason("Excelente encaje por habilitación de Enganchador y cursos técnicos vigentes.") == \
        "Excelente encaje por habilitación de Enganchador y cursos técnicos."


def test_caso_71_ypf_permisos_ats_pasa_a_confirmar():
    meets, confirm = verify_meets([
        {"requisito": "Experiencia aplicando permisos ATS y protocolos HSE en DLS",
         "dato_del_perfil": "protocolos de Well Control y HSE"},  # cita real, requisito inflado
    ])
    assert meets == []
    assert confirm == ["Experiencia aplicando permisos ATS y protocolos HSE en DLS"]


def test_motivo_que_nombra_algo_fuera_del_perfil_se_marca():
    assert verify_reason("Tiene IWCF y experiencia de campo.").endswith(
        "(⚠ menciona IWCF, que no está en tu perfil: a confirmar)")


def test_asistente_aclara_vigencia_y_mail():
    assert pc.assistant_notes("Tenés todas las certificaciones vigentes.") .startswith("\n\n---\n⚠ Control automático")
    assert "IWCF" in pc.assistant_notes("Listo.", "Cuento con IWCF y H2S.")
    assert pc.assistant_notes("Tu licencia B1 vigente suma.", "Cuento con curso de H2S.") == ""


def test_clean_offer_aplica_todo():
    offer = _clean_offer({
        "puesto": "Enganchadores", "score": "A",
        "cumple": [{"requisito": "Cursos técnicos vigentes", "dato_del_perfil": "Trabajo en Altura"},
                   {"requisito": "Permisos ATS", "dato_del_perfil": "análisis de riesgo"}],
        "razon": "Cursos vigentes.",
        "resumen_aviso": "Enganchadores para equipo de pulling en Añelo, régimen 14x14, cursos técnicos.",
    }, verified_keys=set())
    assert offer["meets"] == "Cursos técnicos"
    assert offer["gaps"] == f"{CONFIRM_PREFIX}Permisos ATS"
    assert offer["reason"] == "Cursos."


def test_motivo_que_dice_que_le_falta_no_se_marca():
    # Caso #7: "aunque con menor experiencia en perforación específica y soldadura"
    r = "Posee sólida base técnica, aunque con menor experiencia en perforación específica y soldadura."
    assert verify_reason(r) == r
    assert verify_reason("El aviso pide IWCF, que no figura en tu perfil.").endswith("perfil.")


def test_clean_offer_excluyente_y_tope():
    offer = _clean_offer({
        "puesto": "Supervisor de pulling", "score": "A",
        "excluyentes_no_cumple": ["3 años como supervisor"],
        "razon": "Buen encaje.",
        "resumen_aviso": "Supervisor de pulling en Rincón de los Sauces. Excluyente: 3 años como supervisor.",
    }, verified_keys=set())
    assert offer["score"] == "C"
    assert offer["gaps"].startswith("Excluyente: 3 años como supervisor")
    assert "nota ajustada de A a C" in offer["reason"]
