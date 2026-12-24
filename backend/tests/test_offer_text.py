"""Deduplicación por "núcleo" del puesto (casos reales de dic. 2026)."""
from modules import offer_text as ot
from modules.job_search import dedupe_key


def test_trs_y_tubular_running_services_son_la_misma_oferta():
    # #20 (internet) ↔ #29 (Gmail)
    a = dedupe_key("Weatherford", "Field Operador 2 - TRS (Servicios de Bajada de Tubulares en Boca de Pozo)")
    b = dedupe_key("Weatherford", "Field Operador 2 - Tubular Running Services")
    assert a == b == "weatherford|field operador 2 tubular running services"


def test_el_lugar_en_el_puesto_no_cambia_la_oferta():
    # #26 (internet) ↔ #54 (Gmail)
    a = dedupe_key("Adecco Argentina S.A.", "Operario/a de Taller")
    b = dedupe_key("ADECCO RECURSOS HUMANOS ARGENTINA SA", "Operario/a de Taller Plottier, Neuquén")
    assert a == b == "adecco|operario de taller"


def test_puestos_distintos_siguen_distintos():
    assert dedupe_key("Halliburton", "Field Professional I MWD") != dedupe_key("Halliburton", "Field Professional II MWD")
    assert dedupe_key("SLB", "Operador de Campo") != dedupe_key("SLB", "Supervisor de Campo")
    assert dedupe_key("X", "Supervisor de Mantenimiento - Neuquén") == "x|supervisor de mantenimiento"


def test_core_title_nunca_vacio():
    assert ot.core_title("Neuquén") == "neuquen"
    assert ot.core_title("") == ""


def test_alias_de_empresas():
    from modules.offer_text import company_key
    from modules.job_search import dedupe_key
    assert company_key("Schlumberger") == company_key("SLB") == "slb"
    assert company_key("Pan American Energy") == "pae"
    assert company_key("H&P") == company_key("Helmerich & Payne (H&P)") == "hp"
    assert company_key("YPF S.A.") == "ypf"
    assert dedupe_key("Schlumberger", "Soldador de Mantenimiento") == dedupe_key("SLB", "Soldador de Mantenimiento")
