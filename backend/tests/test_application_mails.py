"""Mails de confirmación / rechazo de postulaciones. Remitentes y asuntos con el
formato real de cada sistema (dic. 2026); puestos y textos inventados."""
from modules.application_mails import match_offer, parse_mail, plan_update

WF = "Weatherford Careers <weatherford.careers@weatherford.com>"


def test_weatherford_confirmacion_y_rechazo():
    assert parse_mail(WF, "Your recent job application for Operador de RCD 2 - Managed Pressure Drilling - 107956",
                      "Hello, Your application for ... has been received.") == {
        "kind": "confirmado", "title": "Operador de RCD 2 - Managed Pressure Drilling", "company": "Weatherford"}
    rej = parse_mail(WF, "Weatherford Application Status Update: FIELD OPERATOR II - 107918",
                     "Dear Gabriel, Thank you for your interest... While your skills are certainly impressive, "
                     "we have decided to move forward with other candidates")
    assert rej["kind"] == "rechazado" and rej["title"] == "FIELD OPERATOR II"


def test_weatherford_codigos_y_alertas_no_son_postulaciones():
    assert parse_mail(WF, "Confirm your identity", "Please confirm your identity using the code") is None
    assert parse_mail(WF, "New job opportunities at Weatherford", "We have new jobs") is None


def test_ypf_mismo_asunto_decide_el_texto():
    subject = "Información sobre tu postulación- 122752 - SUPERVISOR PRODUCCION "
    ok = parse_mail("Oportunidades YPF <oportunidades@ypf.com>", subject,
                    "¡Hola! Ya registramos tu postulación para la vacante de SUPERVISOR PRODUCCION.")
    assert ok == {"kind": "confirmado", "title": "SUPERVISOR PRODUCCION", "company": "YPF"}
    no = parse_mail("oportunidades@ypf.com", subject,
                    "Hola de nuevo. Lamentamos contarte que decidimos avanzar con otros perfiles.")
    assert no["kind"] == "rechazado"


def test_otros_sistemas():
    assert parse_mail("x@workflow.email.us-ashburn-1.ocs.oraclecloud.com",
                      "NOV Careers : Your recent job application for Sales & Operations Representative - 43084", "")["company"] == "NOV"
    assert parse_mail("bakerhughes@myworkday.com", "Application confirmation for R167144 Field Operator I", "")["title"] == "Field Operator I"
    hal = parse_mail("Halliburton HIRES <system@successfactors.com>", "Halliburton Application Status",
                     "Hello, Unfortunately, you have not been chosen to move forward in the selection process for "
                     "Argentina - Neuquen: Field Professional I MWD - Sperry Drilling. We")
    assert hal == {"kind": "rechazado", "title": "Field Professional I MWD - Sperry Drilling", "company": "Halliburton"}
    bum = parse_mail("no_reply@bumeran.com", "Ya recibieron tu postulación",
                     "bumeran Ya estás un paso más cerca Te postulaste a Mecánico de Válvula Ver postulación Te acercamos")
    assert bum == {"kind": "confirmado", "title": "Mecánico de Válvula", "company": ""}
    hr = parse_mail("Hiringroom <info@hiringroom.com>", "Postulación recibida",
                    "Postulación realizada correctamente, hemos recibido tu postulación para la vacante Operador de Planta en Empresa X el día 06/12/2026")
    assert hr == {"kind": "confirmado", "title": "Operador de Planta", "company": "Empresa X"}
    assert parse_mail("system@successfactors.eu", "Postulación Operador/a Remoto - Neuquén", "Recibimos tu postulación")["title"] == "Operador/a Remoto - Neuquén"
    assert parse_mail("empleos@pampa.com", "Gracias, recibimos tu postulación",
                      "Hola, recibimos tu postulación para la posición de TÉCNICO MECÁNICO SSR.. Estamos")["company"] == "Pampa Energía"


def test_mail_cualquiera_no_es_postulacion():
    assert parse_mail("amigo@gmail.com", "Postulación", "hola") is None
    assert parse_mail("no_reply@bumeran.com", "¡Postulate a X y otros 10 avisos...!", "") is None


OFFERS = [
    {"id": 1, "title": "Operador de RCD 2 - Managed Pressure Drilling", "company": "Weatherford"},
    {"id": 2, "title": "SUPERVISOR PRODUCCION", "company": "YPF S.A."},
    {"id": 3, "title": "Supervisor Producción", "company": "Otra Empresa"},
    {"id": 4, "title": "Mecánico de Válvula", "company": "Confidencial"},
]


def test_match_por_puesto_y_empresa():
    assert match_offer({"title": "Operador de RCD 2 - Managed Pressure Drilling", "company": "Weatherford"}, OFFERS) == 1
    assert match_offer({"title": "SUPERVISOR PRODUCCION", "company": "YPF"}, OFFERS) == 2
    # Mismo puesto, otra empresa: no
    assert match_offer({"title": "FIELD OPERATOR II", "company": "Weatherford"}, OFFERS) is None


def test_match_sin_empresa_solo_si_hay_una():
    assert match_offer({"title": "Mecánico de Válvula", "company": ""}, OFFERS) == 4
    # Dos ofertas con el mismo puesto y sin empresa para decidir: no se adivina
    assert match_offer({"title": "Supervisor Produccion", "company": ""}, OFFERS) is None


def test_no_pisa_estados_avanzados():
    assert plan_update("confirmado", {"application_status": None})["application_status"] == "postulado"
    assert plan_update("confirmado", {"application_status": "postulado"}) is None
    assert plan_update("confirmado", {"application_status": "entrevista"}) is None
    assert plan_update("rechazado", {"application_status": "postulado"})["application_status"] == "rechazado"
    assert plan_update("rechazado", {"application_status": "en_proceso"}) is None


def test_casos_reales_de_la_prueba_en_seco():
    # 1) "field operator" (2 palabras) no alcanza para cruzar con "FIELD OPERATOR II"
    offers = [{"id": 61, "title": "FIELD OPERATOR (ALS / Geozone Operations)", "company": "Weatherford"},
              {"id": 23, "title": "Field Professional I MWD", "company": "Halliburton"}]
    assert match_offer({"title": "FIELD OPERATOR II", "company": "Weatherford"}, offers) is None
    # pero 4 palabras enteras sí ("… - Sperry" del mail vs la oferta sin "Sperry")
    assert match_offer({"title": "Field Professional I MWD - Sperry", "company": "Halliburton"}, offers) == 23
    # 2) Rechazo de Weatherford con el fragmento cortado
    rej = parse_mail(WF, "Weatherford Application Status Update: FIELD OPERATOR II - 107918",
                     "View in Browser Dear Gabriel, Thank you for your interest in employment with Weatherford. "
                     "We have reviewed your resume and have carefully considered your qualifications. While your skills are certainly")
    assert rej["kind"] == "rechazado"
    # 3) Hiringroom con " en " dentro del puesto
    hr = parse_mail("info@hiringroom.com", "Postulación recibida",
                    "hemos recibido tu postulación para la vacante Técnico administrativo en yacimiento en Clusterciar el día 06/12/2026")
    assert hr["title"] == "Técnico administrativo en yacimiento" and hr["company"] == "Clusterciar"
    # "Base general" no es una vacante
    assert parse_mail("info@hiringroom.com", "Postulación recibida",
                      "hemos añadido tu currículum a nuestra Base general en Empresa el día 28/11/2026") is None


def test_descartada_por_el_usuario_no_se_revive():
    assert plan_update("confirmado", {"status": "dismissed", "application_status": None}) is None
    assert plan_update("confirmado", {"status": "archived", "application_status": None})["status"] == "saved"


def test_slb_confirmacion():
    app = parse_mail("SLB Careers <careers@careers.slb.com>", "Gabriel, we have received your application",
                     "Hello Gabriel, We have received your application for Equipment Operator. We are currently "
                     "reviewing it and will reach out again as soon as there is an update.")
    assert app == {"kind": "confirmado", "title": "Equipment Operator", "company": "SLB"}


def test_postulacion_vieja_es_otro_aviso():
    from datetime import datetime, timezone
    offer = {"status": "result", "application_status": None,
             "seen_at": datetime(2026, 12, 5, tzinfo=timezone.utc)}
    assert plan_update("confirmado", offer, datetime(2026, 8, 25, tzinfo=timezone.utc)) is None
    assert plan_update("confirmado", offer, datetime(2026, 11, 27, tzinfo=timezone.utc))["application_status"] == "postulado"
