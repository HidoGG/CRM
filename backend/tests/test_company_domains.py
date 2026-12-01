"""Grupos de dominios por empresa: normalización (sin base)."""
from modules.crm_service import _company_key_from_name, _normalize_domain
from modules.send_rules import company_key_sql


def test_normaliza_dominio_desde_mail_url_o_texto():
    assert _normalize_domain(" RRHH@OneTetra.com ") == "onetetra.com"
    assert _normalize_domain("https://www.tetratec.com/empleos") == "tetratec.com"
    assert _normalize_domain("@sacde.com.ar") == "sacde.com.ar"


def test_clave_de_empresa_sin_acentos_ni_espacios():
    assert _company_key_from_name("TETRA") == "tetra"
    assert _company_key_from_name("Compañía Mega S.A.") == "compania-mega-s-a"


def test_sql_de_clave_usa_el_grupo_o_el_dominio():
    sql = company_key_sql("c.email")
    assert "company_domains" in sql and "split_part(c.email" in sql
