"""Estado de los links de ofertas (modules/offer_links.py) con los casos reales
del informe del 7/12/2026. Sin red: las respuestas de los portales se simulan
como las devolvieron de verdad (ver comentarios)."""
import pytest

from modules import offer_links as ol
from modules.offer_links import CONFIRMADO, SIN_CONFIRMAR, VENCIDO

BUMERAN_889 = "https://www.bumeran.com.ar/empleos/mecanico-de-valvula-de-alta-presion-bpoma-1116641889.html"
BUMERAN_882 = "https://www.bumeran.com.ar/empleos/tecnico-a-de-instrumentacion-y-control-proyectos-1116641882.html"
CV_AR_RCD = "https://curriculumvitae.ar/empleos-neuquen/operador-a-de-equipo-rcd-en-anelo/"
CT_CHOKE = ("https://ar.computrabajo.com/ofertas-de-trabajo/oferta-de-trabajo-de-operador-de-choke-mpd-"
            "en-anelo-1BAF35AC933D2D566139B82E324B360D")
PORTADAS = ["https://www.zonajobs.com.ar", "https://jobs.halliburton.com/", "https://ar.bebee.com",
            "https://ar.indeed.com"]

# Bumeran / ZonaJobs: 200 con la misma página vacía (se arma en el navegador), sin <title>.
SPA_SHELL = "<html><head><meta charset='utf-8'/></head><body><div id='root'></div>" \
            "<script>window.__x='no longer'</script></body></html>"
# curriculumvitae.ar: 200 con su portada.
CV_AR_HOME = "<html><head><title>Crear Curriculum Vitae Online con IA | CV Argentina 2026</title></head></html>"
# Computrabajo: aviso vencido → 200 tras redirigir a un listado.
CT_LISTING_URL = "https://ar.computrabajo.com/trabajo-de-operador-en-neuquen#1BAF35AC933D2D566139B82E324B360"
CT_LISTING = "<html><head><title>Trabajo de operador en Neuquén | Empleo Argentina</title></head></html>"


@pytest.mark.parametrize("url", PORTADAS)
def test_portadas_quedan_sin_confirmar_y_sin_link(url):
    r = ol.assess(url, "Operador", live=False)
    assert r["link_status"] == SIN_CONFIRMAR
    assert r["url"] is None and r["url_previous"] == url  # el link viejo se guarda


def test_listados_quedan_sin_confirmar_y_sin_link():
    for url in (CV_AR_RCD, "https://ar.indeed.com/cmp/Weatherford/jobs",
                "https://www.zonajobs.com.ar/empleos/company-man-woman-drilling-noc",
                "https://www.computrabajo.com.ar/ofertas-de-trabajo/oferta-de-trabajo-de-tecnico-de-servicios-y-aislamiento-en-anelo"):
        r = ol.assess(url, "Operador", live=False)
        assert (r["link_status"], r["url"], r["url_previous"]) == (SIN_CONFIRMAR, None, url)


@pytest.mark.parametrize("url", [
    BUMERAN_889, BUMERAN_882, CT_CHOKE,
    "https://ar.linkedin.com/jobs/view/enganchador-de-perforaci%C3%B3n-at-h-p-4475452134",
    "https://freehire.me/jobs/operario-en-boca-de-pozo-neuquen-rrhh-buro-sc6ayjh6",
    "https://careers.techint.com/Tecpetrol/job/AR-Neuqu%C3%A9n-Junior-Company-Representative/1340901800/",
])
def test_avisos_con_numero_se_reconocen(url):
    assert ol.link_kind(url) == "aviso"


@pytest.mark.parametrize("url", [BUMERAN_889, BUMERAN_882])
def test_bumeran_sin_poder_leer_queda_sin_confirmar(url):
    status, _ = ol.judge_response(url, "Mecánico de Válvula", 200, url, False, SPA_SHELL)
    assert status == SIN_CONFIRMAR


def test_curriculumvitae_portada_con_200_queda_sin_confirmar():
    status, note = ol.judge_response(CV_AR_RCD, "Operador/a de Equipo RCD", 200, CV_AR_RCD, False, CV_AR_HOME)
    assert status == SIN_CONFIRMAR and "no habla de este puesto" in note


def test_computrabajo_choke_redirige_a_listado_es_vencido():
    status, _ = ol.judge_response(CT_CHOKE, "Operador de Choke MPD", 200, CT_LISTING_URL, True, CT_LISTING)
    assert status == VENCIDO


def test_404_es_vencido():
    assert ol.judge_response(BUMERAN_889, "x", 404, BUMERAN_889, False, "")[0] == VENCIDO


def test_403_queda_sin_confirmar():
    assert ol.judge_response(CT_CHOKE, "x", 403, CT_CHOKE, False, "")[0] == SIN_CONFIRMAR


@pytest.mark.parametrize("text", [
    "Esta oferta ya no está disponible", "No encontramos la página que buscás", "Aviso finalizado",
])
def test_texto_de_vencido_con_200_es_vencido(text):
    page = f"<html><head><title>Operador de Choke MPD</title></head><body><p>{text}</p></body></html>"
    assert ol.judge_response(CT_CHOKE, "Operador de Choke MPD", 200, CT_CHOKE, False, page)[0] == VENCIDO


def test_texto_dentro_de_un_script_no_cuenta():
    page = ("<html><head><title>Operario en boca de pozo</title></head>"
            "<body><script>var m='this job is no longer available'</script></body></html>")
    assert ol.judge_response(BUMERAN_889, "Operario en boca de pozo", 200, BUMERAN_889, False, page)[0] == CONFIRMADO


def test_pagina_que_habla_del_puesto_es_confirmada():
    page = "<html><head><title>Junior Company Representative Detalles del puesto | Grupo Techint</title></head></html>"
    url = "https://careers.techint.com/Tecpetrol/job/AR-Neuqu%C3%A9n-Junior-Company-Representative/1340901800/"
    assert ol.judge_response(url, "Junior Company Representative", 200, url, False, page)[0] == CONFIRMADO


def test_confirmado_por_google_no_se_revisa():
    r = ol.assess(BUMERAN_889, "Mecánico", google_verified=True, live=False)
    assert (r["link_status"], r["url"]) == (CONFIRMADO, BUMERAN_889)


def test_vencido_guarda_el_link_viejo(monkeypatch):
    monkeypatch.setattr(ol, "check_live", lambda url, title: (VENCIDO, "El portal responde 404"))
    r = ol.assess(BUMERAN_889, "Mecánico")
    assert (r["link_status"], r["url"], r["url_previous"]) == (VENCIDO, None, BUMERAN_889)


def test_sin_link():
    assert ol.assess(None, "x")["link_status"] == SIN_CONFIRMAR


BUMERAN_BPOMA = "https://www.bumeran.com.ar/empleos/enganchadores-bpoma-1116827047.html"


@pytest.mark.parametrize("live", [
    (SIN_CONFIRMAR, "El portal no deja verificar el link (responde 403)."),
    (SIN_CONFIRMAR, "La página no se puede leer sin navegador: no se pudo verificar."),
])
def test_bumeran_sin_verificar_y_sin_google_no_guarda_el_link(monkeypatch, live):
    # Caso real dic. 2026: "Enganchadores – BPOMA", 403 al verificar y 404 al abrirlo.
    monkeypatch.setattr(ol, "check_live", lambda url, title: live)
    r = ol.assess(BUMERAN_BPOMA, "Enganchadores")
    assert (r["url"], r["url_previous"], r["link_status"]) == (None, BUMERAN_BPOMA, SIN_CONFIRMAR)


def test_bumeran_con_google_se_guarda():
    r = ol.assess(BUMERAN_BPOMA, "Enganchadores", google_verified=True, live=False)
    assert (r["url"], r["link_status"]) == (BUMERAN_BPOMA, CONFIRMADO)


def test_otro_portal_sin_verificar_conserva_el_link(monkeypatch):
    monkeypatch.setattr(ol, "check_live", lambda url, title: (SIN_CONFIRMAR, "responde 403"))
    r = ol.assess(CT_CHOKE, "Operador de Choke MPD")
    assert (r["url"], r["link_status"]) == (CT_CHOKE, SIN_CONFIRMAR)


def test_jooble_con_cloudflare_no_guarda_el_link(monkeypatch):
    # Caso real dic. 2026: "Técnico Oficial 1", ar.jooble.org/desc/… → 403 (Cloudflare)
    url = "https://ar.jooble.org/desc/-1234567890123456789"
    monkeypatch.setattr(ol, "check_live", lambda u, t: (SIN_CONFIRMAR, "responde 403"))
    r = ol.assess(url, "Técnico Oficial 1")
    assert (r["url"], r["url_previous"]) == (None, url)
    assert r["link_note"].startswith("Jooble no deja verificar")
