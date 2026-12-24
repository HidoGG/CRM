"""Parsers de alertas de Gmail. Los HTML son SINTÉTICOS: copian la estructura
de cada portal (nov. 2026) sin datos reales de ningún mail."""
from modules import gmail_alerts as ga


BUMERAN = """
<html><head><style>.x{color:red}</style></head><body>
<a href="https://delivery.bumeran.com/X?id=1=logo"></a>
<p>Hola, te acercamos estos empleos</p>
<a href="https://delivery.bumeran.com/X?id=1=AAA">
  <div>Publicado hace 6 días</div><div>Supervisor de Mantenimiento - Neuquén</div>
  <div>La Empresa SA</div><div>Neuquén, Neuquén</div><div>Full-time</div><div>Presencial</div>
  <div>Apto discapacidad</div><span>Postulación rápida</span>
</a>
<a href="https://delivery.bumeran.com/X?id=1=BBB">
  <div>Publicado hace 14 días</div><div>Enfermero</div><div>Clínica X</div>
  <div>Capital Federal, Buenos Aires</div><div>Full-time</div><span>Postularme</span>
</a>
<a href="https://delivery.bumeran.com/X?id=1=CCC">
  <div>Publicado hace 2 días</div><div>Operario de pulling</div>
  <div>Añelo, Neuquén</div><div>Full-time</div><span>Postularme</span>
</a>
<a href="https://delivery.bumeran.com/X?id=1=UNSUB"><span>Gestionar preferencias</span></a>
<p>Si no quieres recibir más estos correos, puedes cancelar tu suscripción.</p>
</body></html>
"""


def test_bumeran_saca_cada_aviso_y_no_los_links_de_baja():
    offers = ga.parse_bumeran(BUMERAN)
    assert [o["title"] for o in offers] == [
        "Supervisor de Mantenimiento - Neuquén", "Enfermero", "Operario de pulling",
    ]
    first = offers[0]
    assert first["company"] == "La Empresa SA"
    assert first["location"] == "Neuquén, Neuquén"
    assert first["posted_text"] == "Publicado hace 6 días"
    assert first["url"].endswith("AAA")
    # Aviso confidencial: sin empresa, el lugar no se confunde con la empresa
    assert offers[2]["company"] == "Confidencial"
    assert offers[2]["location"] == "Añelo, Neuquén"
    assert all("UNSUB" not in (o["url"] or "") for o in offers)


HALLIBURTON = """
<table><tr><td>Job Matches:<br/><b>
<span class="agentjoblink_bullet"></span> <a class="agentjoblink"
 href="https://jobs.halliburton.com/job/Neuquen-Argentina-X/111/?from=email&amp;utm_source=J2WEmail">Argentina - Neuqu&eacute;n - Wireline Engineer Sr - Wireline and Perforating - Neuquen, Q, AR, 8300</a><br/>
<span class="agentjoblink_bullet"></span> <a class="agentjoblink"
 href="https://jobs.halliburton.com/job/Comodoro-X/222/">Argentina - Comodoro Rivadavia - Field Operator - Comodoro Rivadavia, U, AR, 9000</a>
</b><a class="agentunsubscribelink" href="https://jobs.halliburton.com/unsubscribe/?x=1">Click here to unsubscribe.</a>
</td></tr></table>
"""


def test_halliburton_titulo_y_provincia():
    offers = ga.parse_halliburton(HALLIBURTON)
    assert len(offers) == 2
    assert offers[0]["title"] == "Wireline Engineer Sr - Wireline and Perforating"
    assert offers[0]["location"] == "Neuquén, Neuquén"
    assert offers[0]["company"] == "Halliburton"
    assert offers[1]["location"] == "Comodoro Rivadavia, Chubut"
    assert ga.in_zone(offers[1]["location"], offers[1]["title"]) is False


SLB = """
<div><img alt="SLB Careers"/><p>SLB Careers</p>
<p>This job is a
   match</p><p>Based on your profile and preferences.</p>
<table><tr><td><p>Operador de Campo</p><table><tr><td><p>Neuquén, Argentina</p></td></tr></table>
<p>Relevant Skills</p><span>Operations</span><span>Pozo</span>
<a href="https://slb.eightfold.ai/vsimp?d=abc&amp;n=https%3A%2F%2Fslb.eightfold.ai%2Fcareers%3Fpid%3D123%26utm_source%3Dx"><span>Apply Now</span></a>
</td></tr></table>
<a href="https://slb.eightfold.ai/vsimp?d=zz&amp;n=https%3A%2F%2Fslb.eightfold.ai%2Funsubscribe">unsubscribe</a>
</div>
"""


def test_slb_saca_el_link_real_sin_abrirlo():
    offers = ga.parse_slb(SLB)
    assert len(offers) == 1
    assert offers[0]["title"] == "Operador de Campo"
    assert offers[0]["location"] == "Neuquén, Argentina"
    assert offers[0]["url"] == "https://slb.eightfold.ai/careers?pid=123&utm_source=x"
    assert offers[0]["company"] == "SLB"


BAKER = """
<html><body><p>Your personal job alert found the following jobs.</p>
<p><span><a href="https://bakerhughes.wd5.myworkdayjobs.com/BakerHughes/job/AR-NEUQUEN/Field-Engineer_R1?shared_id=x">LEAD
      Field Engineer - WLS</a> (AR-NEUQUEN-RUTA 7 KM 5)</span></p>
<a href=" https://wd5.myworkday.com/wday/unsubscribe/x"> Unsubscribe </a>
</body></html>
"""


def test_baker_titulo_y_lugar():
    offers = ga.parse_baker(BAKER)
    assert len(offers) == 1
    assert offers[0]["title"] == "LEAD Field Engineer - WLS"
    assert offers[0]["location"] == "Neuquen"
    assert ga.in_zone(offers[0]["location"]) is True


COMPUTRABAJO = """
<html><body>
<a href="https://go.computrabajo.com/go/goa?url=https%3a%2f%2far.computrabajo.com%3futm_source%3DEmail&amp;tl=g_home">logo</a>
<a href="https://go.computrabajo.com/go/goa?url=https%3A%2F%2Far.computrabajo.com%2Fofertas-de-trabajo%2Foferta-de-trabajo-de-operario-ABC123%3Futm_source%3DEmail&amp;oi=ABC"><div><table><tr><td>
<!--[if mso]><a href="https://go.computrabajo.com/duplicado"><![endif]--><strong>Operario de Planta</strong><!--[if mso]></a><![endif]-->
</td></tr><tr><td>Empresa Uno<span><img alt="verificada"/><span>Empresa 100% verificada</span></span></td></tr>
<tr><td>Cipolletti, Río Negro</td></tr><tr><td>Ayer</td></tr></table></div></a>
<a href="https://go.computrabajo.com/go/goa?url=https%3a%2f%2far.computrabajo.com%2fofertas-de-trabajo%2f%3fprov%3d8&amp;tl=o_grid">Ver más empleos</a>
<a href="https://candidato.ar.computrabajo.com/ba.aspx?eml=X">Eliminar alerta</a>
</body></html>
"""


def test_computrabajo_link_real_y_sin_duplicados_de_outlook():
    offers = ga.parse_computrabajo(COMPUTRABAJO)
    assert len(offers) == 1
    o = offers[0]
    assert o["title"] == "Operario de Planta"
    assert o["company"] == "Empresa Uno"
    assert o["location"] == "Cipolletti, Río Negro"
    assert o["posted_text"] == "Ayer"
    assert o["url"] == "https://ar.computrabajo.com/ofertas-de-trabajo/oferta-de-trabajo-de-operario-ABC123"


INDEED = """
<html><body><p>Hola: parece que tu experiencia podría ser ideal.</p>
<a href="https://cts.indeed.com/v3/AAA">Ver empleo</a>
<a href="https://cts.indeed.com/v3/BBB">Este empleo es una mala coincidencia</a>
<a href="https://cts.indeed.com/v3/AAA"><span>Operario en planta</span></a>
<div>YPF</div><div>Añelo, Neuquén</div><div>Vista previa de la descripción</div>
<a href="https://cts.indeed.com/v3/ZZZ">Cancelar suscripción</a>
</body></html>
"""


def test_indeed_corta_en_el_ultimo_en():
    assert ga._split_indeed_subject("Operario en planta en YPF") == ("Operario en planta", "YPF")
    assert ga._split_indeed_subject("Portero") == ("Portero", "")
    offers = ga.parse_indeed(INDEED, "Operario en planta en YPF")
    assert offers == [{
        "title": "Operario en planta", "company": "YPF", "location": "Añelo, Neuquén",
        "url": "https://cts.indeed.com/v3/AAA", "posted_text": "",
    }]


def test_identificar_portal_por_remitente_y_asunto():
    assert ga.identify_portal("Bumeran <no_reply@bumeran.com>", "¡Postulate a X y otros 10 avisos...!").id == "bumeran"
    # Códigos de acceso y confirmaciones de Bumeran: NO son alertas
    assert ga.identify_portal("no_reply@bumeran.com", "Tu código de acceso es: 123") is None
    assert ga.identify_portal("no_reply@bumeran.com", "Ya recibieron tu postulación") is None
    assert ga.identify_portal("sin-respuesta@computrabajo.com", "Recuperación de clave") is None
    assert ga.identify_portal("x@desconocido.com", "Oferta") is None


def test_puntaje_por_palabras_clave():
    assert ga.keyword_hits("Operario de Pulling - Mantenimiento hidráulico") == [
        "pulling", "hidráulica", "mantenimiento",
    ]
    assert ga.keyword_hits("Enfermero") == []
    assert "gas" in ga.keyword_hits("Técnico Oil & Gas")
    assert ga.keyword_hits("Gasista") == []  # "gas" como palabra, no dentro de otra


def test_zona():
    assert ga.in_zone("Anelo, Neuquén") is True
    assert ga.in_zone("General Roca, Río Negro") is True
    assert ga.in_zone("Paraná, Entre Ríos") is False
    assert ga.in_zone("", "Supervisor - Neuquén") is True
    assert ga.in_zone("", "Supervisor") is None  # sin dato: se deja


def test_solo_etiquetas_de_alertas():
    assert ga.is_alert_label("Búsqueda laboral/Alertas Bumeran")
    assert not ga.is_alert_label("Búsqueda laboral/Respuestas")
    assert not ga.is_alert_label("Búsqueda laboral/Respuestas/Automáticas")
    assert not ga.is_alert_label("Búsqueda laboral/Postulaciones")
    assert not ga.is_alert_label("INBOX")


# ── Tanda 3: casos reales de dic. 2026 ──────────────────────────────────────

BUMERAN_NUEVO = """
<a href="https://delivery.bumeran.com/X?id=1=DDD">
  <div>Nuevo</div><div>Publicado ayer</div><div>Operario de Logistica en San Justo</div>
  <div>ADECCO RECURSOS HUMANOS ARGENTINA SA</div><div>San Justo, Buenos Aires</div>
  <div>Full-time</div><div>Presencial</div><div>Apto discapacidad</div><span>Postularme</span>
</a>
"""


def test_bumeran_la_etiqueta_nuevo_no_es_el_puesto():
    # Caso #44: quedaba título "Nuevo" y empresa "Operario de Logistica en San Justo"
    [o] = ga.parse_bumeran(BUMERAN_NUEVO)
    assert o["title"] == "Operario de Logistica en San Justo"
    assert o["company"] == "ADECCO RECURSOS HUMANOS ARGENTINA SA"
    assert o["location"] == "San Justo, Buenos Aires"
    assert o["posted_text"] == "Publicado ayer"
    assert ga.in_zone(o["location"], o["title"]) is False


def test_halliburton_formatos_de_dic_2026():
    # #32: el puesto quedaba en el lugar ("Neuquen: Field Professional II MWD")
    assert ga._split_halliburton(
        "Argentina - Neuquen: Field Professional II MWD - Sperry Drilling - Neuquen, Q, AR, 8300"
    ) == ("Field Professional II MWD - Sperry Drilling", "Neuquen, Neuquén")
    # #33: sin "Argentina -" adelante → el lugar quedaba pegado al puesto
    assert ga._split_halliburton(
        "BD10-ESG-Fld Svc Rep-Fluid Perf III - Neuquen, Q, AR, 8300"
    ) == ("BD10-ESG-Fld Svc Rep-Fluid Perf III", "Neuquen, Neuquén")
    assert ga._split_halliburton(
        "Argentina - Neuquen - Drilling Fluids Engineer - Baroid - Neuquen, Q, AR, 8300"
    ) == ("Drilling Fluids Engineer - Baroid", "Neuquen, Neuquén")


INDEED_PEGADO = """
<a href="https://cts.indeed.com/v3/AAA"><span>INSPECTOR CALIDAD</span></a>
<div>YPF · Neuquén, Neuquén</div><div>Vista previa</div>
"""


def test_indeed_saca_la_empresa_pegada_al_lugar():
    # #27, #29, #34, #43: lugar "YPF · Neuquén, Neuquén"
    [o] = ga.parse_indeed(INDEED_PEGADO, "INSPECTOR CALIDAD en YPF")
    assert o["location"] == "Neuquén, Neuquén"
    assert ga.clean_location("Weatherford · Neuquén, Neuquén") == "Neuquén, Neuquén"
    assert ga.clean_location("Plottier, Neuquén") == "Plottier, Neuquén"


def test_zona_mira_el_puesto_si_no_hay_lugar():
    assert ga.in_zone("", "Operario de Logistica en San Justo") is False
    assert ga.in_zone("", "Preparador de pedidos Centro de Distribucion Isidro Casanova") is False
    assert ga.in_zone("", "Operario Zona Berazategui") is False
    assert ga.in_zone("", "Operador en San Martín de los Andes") is True
    assert ga.in_zone("", "Field Operator") is None


def test_palabras_clave_nuevas():
    # #29 TRS quedaba con 0 coincidencias
    hits = ga.keyword_hits("Field Operador 2 - Tubular Running Services")
    assert "operador de campo" in hits and "tubulares" in hits
    assert "tubulares" in ga.keyword_hits("Field Operador 2 - TRS (Servicios de Bajada de Tubulares en Boca de Pozo)")
    assert "flowback" in ga.keyword_hits("Operador de Servicios Especiales - Flowback y Well Testing")
    assert "MWD / DD" in ga.keyword_hits("Field Professional II MWD - Sperry Drilling")
    assert "enganchador" in ga.keyword_hits("Enganchador de perforación")
    assert ga.keyword_hits("Técnico de Laboratorio") == ["técnico"]
    assert ga.keyword_hits("Operarias de limpieza") == []


# ── Formatos de dic. 2026 (HTML sintético con la estructura de cada portal) ──

INDEED_JOBALERT = """
<a href="https://ar.indeed.com/?co=AR&from=ja"><img alt="Logo"/></a>
<a class="standard-text-link" href="https://cts.indeed.com/v3/AAA">Buscar empleos</a>
<h2>7 empleos de mantenimiento en Neuquén, Neuquén</h2>
<h2><a class="strong-text-link" href="https://ar.indeed.com/rc/clk/dl?jk=5d9473e4d8a4369e&from=ja&qd=XX&tk=1&bb=YY">SUPERVISOR PRODUCCION</a></h2>
<p>Empresa Uno</p><p>Añelo, Neuquén</p><p>Recién publicado</p>
<h2><a class="strong-text-link" href="https://ar.indeed.com/rc/clk/dl?jk=1a23a220b2a77177&from=ja&qd=ZZ">Operador de Planta</a></h2>
<p>Empresa Dos</p><p>Neuquén, Neuquén</p><p>$ 900.000 por mes</p><p>hace 4 días</p>
<h2><a class="strong-text-link" href="https://ar.indeed.com/rc/clk/dl?jk=40d300aeff93f723&from=ja">Vendedor</a></h2>
<p>Córdoba, Córdoba</p><p>hace 2 días</p>
<a class="primary-button" href="https://ar.indeed.com/jobs?q=mantenimiento&l=Neuqu%C3%A9n">Ver todos los empleos</a>
<a href="https://subscriptions.indeed.com/alerts/cancel?token=T">Cancelar suscripción</a>
"""


def test_indeed_alerta_con_varios_avisos_y_link_fijo():
    offers = ga.parse_indeed_jobalert(INDEED_JOBALERT, "SUPERVISOR PRODUCCION en Empresa Uno. 1 empleo petróleo en Añelo, Neuquén")
    assert [o["title"] for o in offers] == ["SUPERVISOR PRODUCCION", "Operador de Planta", "Vendedor"]
    first = offers[0]
    assert first["company"] == "Empresa Uno"
    assert first["location"] == "Añelo, Neuquén"
    assert first["posted_text"] == "Recién publicado"
    # El link de rastreo (cambia en cada mail) se reemplaza por el fijo del aviso
    assert first["url"] == "https://ar.indeed.com/viewjob?jk=5d9473e4d8a4369e"
    assert offers[1]["location"] == "Neuquén, Neuquén" and offers[1]["posted_text"] == "hace 4 días"
    # Sin empresa: el lugar no se toma como empresa
    assert offers[2]["company"] == "Confidencial" and offers[2]["location"] == "Córdoba, Córdoba"


def test_indeed_cada_remitente_con_su_lector():
    portal = ga.identify_portal("Indeed <donotreply@jobalert.indeed.com>", "Algo en YPF. 1 empleo")
    assert portal.id == "indeed"
    assert portal.parser_for("Indeed <donotreply@jobalert.indeed.com>") is ga.parse_indeed_jobalert
    assert portal.parser_for("donotreply@match.indeed.com") is ga.parse_indeed


SLB_EIGHTFOLD = """
<div>SLB</div><a href="https://slb.eightfold.ai/vsimp?d=X&n=https%3A%2F%2Fslb.eightfold.ai%2Fcandidate%2Flogin">Sign in</a>
<b> 2 new jobs for your job alert </b>
<a href="https://slb.eightfold.ai/careers/563499734668955?utm_source=saved_search&domain=slb.com&query_id=Q">Ingeniería de Campo Coiled Tubing</a>
<table><tr><td><div>Neuquen, Argentina</div></td></tr></table>
<span>Operations</span><span>Microsoft Excel</span>
<a href="https://slb.eightfold.ai/careers/563499734670565?utm_source=saved_search&domain=slb.com">Supervisión de campo Coiled Tubing</a>
<div>Neuquen, Argentina</div>
<a href="https://slb.eightfold.ai/careers?utm_source=saved_search">View Relevant Jobs For You</a>
<a href="https://slb.eightfold.ai/vsimp?d=Y&n=https%3A%2F%2Fslb.eightfold.ai%2Funsubscribe">Unsubscribe</a>
"""


def test_slb_formato_eightfold():
    offers = ga.parse_slb_any(SLB_EIGHTFOLD)
    assert [o["title"] for o in offers] == ["Ingeniería de Campo Coiled Tubing", "Supervisión de campo Coiled Tubing"]
    assert offers[0]["company"] == "SLB"
    assert offers[0]["location"] == "Neuquen, Argentina"
    assert offers[0]["url"] == "https://slb.eightfold.ai/careers/563499734668955"


def test_slb_remitente_nuevo_y_codigos_afuera():
    assert ga.identify_portal("SLB Careers <noreply@eightfold.ai>", "2 new job(s) for: Jobs in Neuquen").id == "slb"
    assert ga.identify_portal("confirm@eightfold.ai", "Your verification code") is None
    # El formato viejo sigue funcionando con el mismo lector
    assert ga.parse_slb_any(SLB) == ga.parse_slb(SLB)


JOBS2WEB_PAE = """
Su alerta de puesto coincide con los siguientes puestos en <a class="agentsitelink" href="https://jobs.example-energy.com/?from=email">jobs.example-energy.com</a>.
<b>Puestos </b><br/>
<span class="agentjoblink_bullet"></span> <a class="agentjoblink" href="https://jobs.example-energy.com/job/Neuquen-Ingeniero/1451354733/?from=email&amp;refid=1&amp;eid=AAA&amp;locale=es_ES">Ingeniero/a de Completion &amp; Workover - Neuqu&eacute;n - [Neuquen], AR</a><br/>
<span class="agentjoblink_bullet"></span> <a class="agentjoblink" href="https://jobs.example-energy.com/job/X/222/?eid=BBB">SSR REAL TIME DRILLING OPS ENGINEER - Argentina</a><br/>
<a class="agentmodifylink" href="https://career5.successfactors.eu/careers?x=1">Gestionar sus alertas de puestos</a>
<a class="agentunsubscribelink" href="https://jobs.example-energy.com/unsubscribe/?x=1">Cancelar suscripción </a>
"""


def test_jobs2web_pae_y_pluspetrol():
    offers = ga._jobs2web_parser("Pan American Energy")(JOBS2WEB_PAE)
    assert len(offers) == 2
    assert offers[0]["title"] == "Ingeniero/a de Completion & Workover"
    assert offers[0]["location"] == "Neuquén"
    assert offers[0]["company"] == "Pan American Energy"
    # Sin eid/refid (cambian en cada mail): la alerta diaria y la semanal son la misma oferta
    assert offers[0]["url"] == "https://jobs.example-energy.com/job/Neuquen-Ingeniero/1451354733/"
    assert offers[1]["title"] == "SSR REAL TIME DRILLING OPS ENGINEER"
    assert offers[1]["location"] == ""  # solo dice "Argentina": lugar sin dato
    assert ga.in_zone(offers[1]["location"], offers[1]["title"]) is not False  # no se descarta por zona


def test_jobs2web_remitentes():
    assert ga.identify_portal("panenergyp-jobnotification@noreply12.jobs2web.com", "Nuevos puestos").id == "pae"
    assert ga.identify_portal("pluspetr02-jobnotification@noreply62.jobs2web.com", "Nuevos puestos").id == "pluspetrol"


WEATHERFORD = """
<td>Hello Gabriel,<br><br>We have new jobs that might interest you. Have a look.<br><br>
<a style="color: black;" href="https://fa-exmi-saasfaprod1.fa.ocs.oraclecloud.com:443/hcmRestApi/recruiting/hcmRecCmtTracking?uid=AAA">Field Operador 2 - Tubular Running Services</a><br>
<a style="color: black;" href="https://fa-exmi-saasfaprod1.fa.ocs.oraclecloud.com:443/hcmRestApi/recruiting/hcmRecCmtTracking?uid=BBB">R&amp;M Technician</a><br>
You can also view all the jobs available at our company.<br><br>
<a href="https://fa-exmi-saasfaprod1.fa.ocs.oraclecloud.com:443/hcmRestApi/recruiting/hcmRecCmtTracking?uid=CCC">See all opportunities</a>
If you don't want to receive these job notifications, click <a href="https://fa-exmi-saasfaprod1.fa.ocs.oraclecloud.com:443/x?uid=DDD">unsubscribe</a>.</td>
"""


def test_weatherford_solo_alertas():
    offers = ga.parse_weatherford(WEATHERFORD)
    assert [o["title"] for o in offers] == ["Field Operador 2 - Tubular Running Services", "R&M Technician"]
    assert offers[0]["company"] == "Weatherford"
    sender = "Weatherford Careers <weatherford.careers@weatherford.com>"
    assert ga.identify_portal(sender, "New job opportunities at Weatherford").id == "weatherford"
    # Mismo remitente: códigos, confirmaciones y rechazos NO son alertas
    assert ga.identify_portal(sender, "Confirm your identity") is None
    assert ga.identify_portal(sender, "Weatherford Application Status Update: FIELD OPERATOR II - 1") is None


def test_busqueda_de_gmail_agrupa_cada_portal():
    # Cada portal va entre paréntesis: el OR interno de SLB no se mezcla con las etiquetas
    query = ga._portals_query()
    for portal in ga.PORTALS:
        assert portal.query.startswith("(") and portal.query.endswith(")")
        assert portal.query in query


def test_mails_ignorados_agrupados_por_remitente():
    items = [
        {"sender": "Bumeran <no_reply@bumeran.com>", "subject": "gabriel, este es tu resumen semanal"},
        {"sender": "no_reply@bumeran.com", "subject": "Otro resumen"},
        {"sender": "Alguien <x@empresa.com>", "subject": "Hola"},
    ]
    result = ga.summarize_ignored(items)
    assert result[0] == {"sender": "no_reply@bumeran.com", "subject": "gabriel, este es tu resumen semanal", "count": 2}
    assert result[1]["sender"] == "x@empresa.com"


def test_aviso_de_alerta_activada_no_es_alerta():
    from modules.gmail_alerts import identify_portal
    assert identify_portal("Indeed <donotreply@jobalert.indeed.com>",
                           "Se ha activado tu alerta para empleos de petróleo en Añelo, Neuquén") is None
    assert identify_portal("Indeed <donotreply@jobalert.indeed.com>",
                           "Operador de planta en YPF y 3 empleos más") is not None
