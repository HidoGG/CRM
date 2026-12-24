"""Empresas excluidas: comparación por nombre (palabras completas) y dominio."""
from modules.exclusions import Entry, match_company, normalize

HP = [Entry("nombre", "helmerich payne", "Helmerich & Payne"),
      Entry("nombre", "h p", "H&P"),
      Entry("dominio", "hpidc.com", "hpidc.com")]


def test_nombres_de_hp_en_todas_sus_formas():
    for name in ("Helmerich & Payne", "Helmerich & Payne, Inc.", "Helmerich & Payne, Inc. (H&P)", "H&P", "h & p"):
        assert match_company(HP, company=name), name


def test_no_confunde_otras_empresas():
    for name in ("HP Inc", "Tech P S.A.", "Hewlett Packard", "Weatherford", "", None):
        assert match_company(HP, company=name) is None, name


def test_dominio_del_mail_y_del_link():
    assert match_company(HP, email="hparg.jobs2@hpidc.com")
    assert match_company(HP, email="x@careers.hpidc.com")  # subdominio
    assert match_company(HP, url="https://www.hpidc.com/careers/123")
    assert match_company(HP, email="x@nohpidc.com") is None
    assert match_company(HP, url="https://ar.indeed.com/viewjob?jk=1") is None


def test_normalizar_lo_que_escribe_el_usuario():
    assert normalize("nombre", "  Helmerich & Payne ") == "helmerich payne"
    assert normalize("nombre", "H&P") == "h p"
    assert normalize("dominio", "@HPIDC.com") == "hpidc.com"
    assert normalize("dominio", "rrhh@hpidc.com") == "hpidc.com"
    assert normalize("dominio", "https://www.hpidc.com/careers") == "hpidc.com"
