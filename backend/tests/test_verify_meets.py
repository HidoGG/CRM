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
