"""Regla de D/F con cita del aviso, título del aviso y verificación de A/B en «Buscar»."""
import asyncio

from modules import job_search
from modules.job_search import (
    _clean_offer, clean_title, floor_low_score, quote_in_source, verify_new_offers,
)

AVISO = (
    "Weatherford busca Field Operador 2 - TRS en Neuquén. Requisitos: mínimo 5 años de "
    "experiencia en TRS (excluyente). Licencia de conducir profesional para camión playo. "
    "Diagrama 14x14."
)
SUMMARY = "Operador TRS en boca de pozo, diagrama 14x14, licencia profesional, 5 años de experiencia."


def _item(**kw):
    base = {"puesto": "Field Operador 2 - TRS", "empresa": "Weatherford", "score": "F",
            "resumen_aviso": SUMMARY, "razon": "pide 5 años"}
    base.update(kw)
    return base


# ── Cita del aviso para D/F ─────────────────────────────────────────────────

def test_cita_real_se_encuentra_sin_acentos_ni_mayusculas():
    assert quote_in_source("Minimo 5 años de experiencia en TRS", AVISO)


def test_cita_inventada_o_corta_no_vale():
    assert not quote_in_source("mínimo 3 años como company man", AVISO)
    assert not quote_in_source("TRS", AVISO)  # menos de 3 palabras
    assert not quote_in_source("", AVISO)


def test_f_sin_cita_sube_a_c():
    score, note = floor_low_score("F", "", AVISO)
    assert score == "C" and "F a C" in note


def test_f_con_cita_real_se_mantiene():
    assert floor_low_score("F", "mínimo 5 años de experiencia en TRS", AVISO) == ("F", "")


def test_a_b_c_no_se_tocan():
    for s in "ABC":
        assert floor_low_score(s, "", AVISO) == (s, "")


def test_clean_offer_f_con_cita_muestra_la_cita():
    offer = _clean_offer(_item(cita_descarte="mínimo 5 años de experiencia en TRS"), set(), source_text=AVISO)
    assert offer["score"] == "F"
    assert "📌 del aviso: «mínimo 5 años de experiencia en TRS»" in offer["reason"]
    assert offer["discard_quote"]


def test_clean_offer_f_sin_cita_queda_en_c_con_motivo():
    offer = _clean_offer(_item(cita_descarte="exige 3 años de supervisión"), set(), source_text=AVISO)
    assert offer["score"] == "C"
    assert "⚖ nota ajustada de F a C" in offer["reason"]
    assert offer["discard_quote"] == ""


def test_excluyente_sigue_limitando_a_c():
    # Una B con un excluyente que no cumple sigue bajando a C (cap_score) aunque no haya cita.
    offer = _clean_offer(_item(score="B", excluyentes_no_cumple=["5 años de TRS"]), set(), source_text=AVISO)
    assert offer["score"] == "C"


# ── Título del aviso ────────────────────────────────────────────────────────

SERIAL = ("Serial de la Torre busca Company Man/Woman COMPLETION & WO NOC en Neuquén. "
          "Diagrama 14x14. Manejo de Open Wells.")


def test_saca_parentesis_que_no_estan_en_el_aviso():
    assert clean_title("Company Man / Woman COMPLETION & WO (Trainee / Semi-Senior)", SERIAL) == (
        "Company Man / Woman COMPLETION & WO")


def test_deja_parentesis_que_si_estan():
    src = "Operador de RCD 2 (Managed Pressure Drilling) en Añelo"
    assert clean_title("Operador de RCD 2 (Managed Pressure Drilling)", src) == (
        "Operador de RCD 2 (Managed Pressure Drilling)")


def test_sin_texto_no_cambia_el_titulo():
    assert clean_title("Técnico (Trainee)", "") == "Técnico (Trainee)"


def test_clean_offer_usa_el_titulo_limpio():
    offer = _clean_offer({"puesto": "Company Man / Woman COMPLETION & WO (Trainee / Semi-Senior)",
                          "empresa": "Serial de la Torre", "score": "C", "resumen_aviso": SUMMARY},
                         set(), source_text=SERIAL)
    assert offer["title"] == "Company Man / Woman COMPLETION & WO"


def test_busqueda_puntual_no_repite_los_parentesis():
    prompt = job_search._reeval_prompt({"title": "Company Man (Trainee / Semi-Senior)", "company": "Serial"})
    assert "Trainee" not in prompt and "«Company Man»" in prompt


# ── Verificación de A/B nuevas en «Buscar» ──────────────────────────────────

def _offer(title, score):
    return {"title": title, "company": "X", "score": score, "reason": "r", "meets": "", "gaps": "",
            "aviso_summary": "", "cv_recommended": None, "cv_file_id": None,
            "verified_at": None, "verify_note": None, "discard_quote": ""}


def _run(offers, research):
    return asyncio.run(verify_new_offers(offers, [], "2026-12-26T12:00:00Z", research=research))


def test_verifica_solo_a_y_b_y_marca_lo_que_baja():
    offers = [_offer("uno", "A"), _offer("dos", "B"), _offer("tres", "C")]

    async def research(offer, cvs):
        new = {"uno": "F", "dos": "B"}[offer["title"]]
        return {**_offer(offer["title"], new), "reason": "nuevo", "discard_quote": "x y z" if new == "F" else ""}, []

    stats = _run(offers, research)
    a, b, c = offers
    assert a["score"] == "F" and "⬇ bajó de A a F" in a["reason"] and a["verified_at"]
    assert b["score"] == "B" and "✔ nota verificada" in b["reason"] and b["verified_at"]
    assert c["verified_at"] is None and c["verify_note"] is None  # las C no se verifican
    assert stats == {"checked": 2, "lowered": 1, "to_df": 1, "unverified": 0, "quota_hit": False}


def test_limite_de_gemini_no_hace_fallar_y_deja_sin_verificar():
    offers = [_offer(f"o{i}", "A") for i in range(5)]

    async def research(offer, cvs):
        raise job_search.GeminiQuotaError("límite")

    stats = _run(offers, research)
    assert stats["quota_hit"] and stats["unverified"] == 5 and stats["checked"] == 0
    assert all(o["verify_note"] == "limite_gemini" and o["score"] == "A" for o in offers)


def test_tope_por_busqueda():
    offers = [_offer(f"o{i}", "B") for i in range(job_search.VERIFY_MAX_PER_SEARCH + 2)]

    async def research(offer, cvs):
        return {**_offer(offer["title"], "B")}, []

    stats = _run(offers, research)
    assert stats["checked"] == job_search.VERIFY_MAX_PER_SEARCH
    assert [o["verify_note"] for o in offers[-2:]] == ["tope", "tope"]


def test_no_encontrado_y_error_quedan_sin_verificar_con_motivo():
    offers = [_offer("nada", "A"), _offer("falla", "B")]

    async def research(offer, cvs):
        if offer["title"] == "falla":
            raise RuntimeError("se cortó")
        return None, []

    stats = _run(offers, research)
    assert [o["verify_note"] for o in offers] == ["no_encontrado", "error"]
    assert stats["unverified"] == 2


def test_error_de_cuota_se_reconoce():
    class Fake(Exception):
        code = 429
    assert job_search.is_quota_error(Fake("x"))
    assert job_search.is_quota_error(RuntimeError("429 RESOURCE_EXHAUSTED. quota"))
    assert not job_search.is_quota_error(RuntimeError("500 internal"))
