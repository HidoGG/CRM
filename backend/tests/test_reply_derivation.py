"""Detección de derivaciones en respuestas (portal / otra casilla), sin IA.
Los textos son los de respuestas reales que recibió Gabriel."""
from modules.reply_derivation import Derivation, detect_derivation, strip_quoted

OWN = "yo@example.com"

SACDE = """Hola, ¡muchas gracias por escribirnos!
Somos SACDE una empresa argentina líder en servicios de ingeniería y construcción comprometida con el desarrollo del país.

Para sumarte a nuestro equipo de profesionales, postulate a través del siguiente enlace: https://www.sacde.com.ar/talento/
Si tu perfil cumple con los requisitos, nuestro equipo de Recursos Humanos te estará contactando."""

TETRA = """Gracias por su interés en Tetra.
Por favor, enviar su CV a rrhh@onetetra.com.

Saludos cordiales,

Dpto Recursos Humanos

-----Original Message-----
From: yo@example.com <yo@example.com>
Sent: Friday, November 20, 2026 1:40 PM
To: Carina Tumini <CTumini@onetetra.com>
Subject: Técnico Superior en Petróleo y Gas | Gabriel Hidalgo

Buenos días, Quisiera acercarle mi CV. Visite www.otrositio.com/empleos"""

SAN_ANTONIO = """¡Hola! 👋 Muchas gracias por tu interés en formar parte de San Antonio.
Por favor, compartinos tu CV a la siguiente casilla de mail: trabajaconnosotros@sanantoniointernacional.com
En caso de que surjan búsquedas acordes a tu perfil, nos pondremos en contacto."""

SECCO = """Buenos días Gabriel te envió enlace donde debes cargar el CV https://secco.hiringroom.com/jobs .
Adjunto oportunidades de empleo, por favor completar y enviar donde se te indica, RRHH realiza la selección.

Mauricio Martos
mmartos@secco.com.ar"""

SERVICIOS_IND = """Hola Gabriel, cómo estás? Te paso el mail de RRHH para que puedan hacerle seguimiento.
Por favor enviar el cv a esta casilla, rrhh@serviciosindustriales-srl.com
Patricia"""

SERIAL_RH = """Hola, ¿cómo estás? Muchas gracias por tu postulación. En caso de avanzar en el proceso,
nos comunicaremos con vos para coordinar una entrevista. Si no avanzás en esta oportunidad, tu CV quedará en nuestra base.

Mónica Rifenholz | Serial RH
www.serialrh.com | mrifenholz@serialrh.com"""

ROLCKA = """Hola Gabriel, Muchas gracias por comunicarte. Te informamos que tus datos ya se encuentran
registrados en nuestra base de datos, por lo que no es necesario que los envíes nuevamente."""


def test_sacde_portal():
    assert detect_derivation(SACDE, sender_email="contacto@sacde.com.ar", own_email=OWN) == \
        Derivation("portal", "https://www.sacde.com.ar/talento/")


def test_tetra_otra_casilla_e_ignora_el_mail_citado():
    d = detect_derivation(TETRA, sender_email="ctumini@onetetra.com",
                          contact_email="ctumini@tetratec.com", own_email=OWN)
    assert d == Derivation("email", "rrhh@onetetra.com")


def test_san_antonio_otra_casilla():
    d = detect_derivation(SAN_ANTONIO, sender_email="contacto@sanantoniointernacional.com", own_email=OWN)
    assert d == Derivation("email", "trabajaconnosotros@sanantoniointernacional.com")


def test_secco_portal_aunque_la_firma_tenga_mail():
    d = detect_derivation(SECCO, sender_email="mmartos@secco.com.ar",
                          contact_email="neuquen@secco.com.ar", own_email=OWN)
    assert d == Derivation("portal", "https://secco.hiringroom.com/jobs")


def test_servicios_industriales_otra_casilla():
    d = detect_derivation(SERVICIOS_IND, sender_email="administracion@serviciosindustriales-srl.com",
                          own_email=OWN)
    assert d == Derivation("email", "rrhh@serviciosindustriales-srl.com")


def test_acuse_con_firma_no_es_derivacion():
    # "postulación" en el texto + web en la firma, pero lejos: no es un portal.
    assert detect_derivation(SERIAL_RH, sender_email="mrifenholz@serialrh.com", own_email=OWN) is None


def test_respuesta_sin_pedido_no_es_derivacion():
    assert detect_derivation(ROLCKA, sender_email="administracion@rolcka.com", own_email=OWN) is None


def test_redes_sociales_no_son_portal():
    body = "Seguinos en nuestro sitio: https://www.instagram.com/empresa"
    assert detect_derivation(body) is None


def test_lineas_citadas_con_mayor_se_ignoran():
    body = "Gracias, lo vemos.\n> Por favor enviar CV a viejo@empresa.com"
    assert strip_quoted(body).strip() == "Gracias, lo vemos."
    assert detect_derivation(body) is None


def _msg(sender, text):
    import base64
    data = base64.urlsafe_b64encode(text.encode()).decode()
    return {"payload": {"headers": [{"name": "From", "value": sender}],
                        "mimeType": "text/plain", "body": {"data": data}}}


def test_primera_respuesta_del_hilo_y_si_contesto_despues():
    from modules.engagement_service import _first_reply_in_thread
    thread = {"messages": [
        _msg("Yo <yo@example.com>", "Adjunto mi CV"),
        _msg("RRHH <rrhh@empresa.com>", "Postulate en el enlace: https://empresa.com/empleos"),
        _msg("Yo <yo@example.com>", "Listo, ya me postulé"),
    ]}
    body, sender, done = _first_reply_in_thread(thread, OWN)
    assert "empresa.com/empleos" in body and sender == "rrhh@empresa.com" and done is True


def test_hilo_sin_respuesta():
    from modules.engagement_service import _first_reply_in_thread
    thread = {"messages": [_msg("Yo <yo@example.com>", "Adjunto mi CV")]}
    assert _first_reply_in_thread(thread, OWN) is None
