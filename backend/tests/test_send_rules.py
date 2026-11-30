"""Reglas de envío (Etapa 1): límite por contacto, recordatorio, respuestas,
auto-respuestas, empresa por día y días de la semana."""
from datetime import datetime, timedelta, timezone

from modules import send_rules
from modules.send_rules import (
    AUTOREPLY_PAUSE_DAYS,
    SendRules,
    evaluate_send,
    parse_weekdays,
    rules_from_schedule,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
R = SendRules()
OK_CONTACT = {"next_action": "enviar", "status": "mantener", "bounced_at": None,
              "replied_at": None, "reply_kind": None, "alternative_email": None,
              "email": "rrhh@empresa.com"}
JOB = {"created_at": NOW - timedelta(days=1)}
NO_STATS = {"sends": 0, "last_sent_at": None, "domain_sent_today": False}


def test_primer_envio_permitido():
    assert evaluate_send(OK_CONTACT, JOB, NO_STATS, R, NOW).ok


def test_tercer_envio_bloqueado_y_cancela():
    v = evaluate_send(OK_CONTACT, JOB, {**NO_STATS, "sends": 2}, R, NOW)
    assert not v.ok and v.reason == "limite" and v.retry_after is None


def test_recordatorio_antes_de_30_dias_se_reprograma():
    stats = {**NO_STATS, "sends": 1, "last_sent_at": NOW - timedelta(days=10)}
    v = evaluate_send(OK_CONTACT, JOB, stats, R, NOW)
    assert v.reason == "espera" and v.retry_after == NOW + timedelta(days=20)


def test_recordatorio_a_los_30_dias_sale():
    stats = {**NO_STATS, "sends": 1, "last_sent_at": NOW - timedelta(days=31)}
    assert evaluate_send(OK_CONTACT, JOB, stats, R, NOW).ok


def test_respuesta_real_despues_del_job_bloquea():
    c = {**OK_CONTACT, "replied_at": NOW - timedelta(hours=2), "reply_kind": "real"}
    assert evaluate_send(c, JOB, NO_STATS, R, NOW).reason == "respondio"


def test_respuesta_sin_tipo_cuenta_como_real():
    c = {**OK_CONTACT, "replied_at": NOW - timedelta(hours=2), "reply_kind": None}
    assert evaluate_send(c, JOB, NO_STATS, R, NOW).reason == "respondio"


def test_reactivado_despues_de_responder_puede_salir():
    c = {**OK_CONTACT, "replied_at": NOW - timedelta(days=5), "reply_kind": "real"}
    assert evaluate_send(c, JOB, NO_STATS, R, NOW).ok  # el job es posterior


def test_autorespuesta_no_corta_el_recordatorio():
    c = {**OK_CONTACT, "replied_at": NOW - timedelta(days=20), "reply_kind": "auto"}
    stats = {**NO_STATS, "sends": 1, "last_sent_at": NOW - timedelta(days=31)}
    job = {"created_at": NOW - timedelta(days=31)}
    assert evaluate_send(c, job, stats, R, NOW).ok


def test_autorespuesta_reciente_posterga_14_dias():
    c = {**OK_CONTACT, "replied_at": NOW - timedelta(days=2), "reply_kind": "auto"}
    v = evaluate_send(c, JOB, NO_STATS, R, NOW)
    assert v.reason == "fuera_de_oficina"
    assert v.retry_after == NOW - timedelta(days=2) + timedelta(days=AUTOREPLY_PAUSE_DAYS)


def test_autorespuesta_con_otro_mail_va_a_revision():
    c = {**OK_CONTACT, "replied_at": NOW - timedelta(hours=2), "reply_kind": "auto",
         "alternative_email": "nueva@empresa.com"}
    v = evaluate_send(c, JOB, NO_STATS, R, NOW)
    assert v.reason == "mail_alternativo" and v.retry_after is None


def test_reanudado_con_mail_alternativo_viejo_no_vuelve_a_revision():
    """Corrección de la v3: si Gabriel lo reanudó DESPUÉS de la auto-respuesta,
    el job nuevo es posterior y no debe rebotar otra vez a Revisar."""
    c = {**OK_CONTACT, "replied_at": NOW - timedelta(days=30), "reply_kind": "auto",
         "alternative_email": "nueva@empresa.com"}
    assert evaluate_send(c, JOB, NO_STATS, R, NOW).ok


def test_rebotado_nunca():
    c = {**OK_CONTACT, "bounced_at": NOW - timedelta(days=1)}
    assert evaluate_send(c, JOB, NO_STATS, R, NOW).reason == "rebote"


def test_sacar_portal_y_fuera_de_cola_nunca():
    for st in ("sacar", "portal"):
        assert not evaluate_send({**OK_CONTACT, "status": st}, JOB, NO_STATS, R, NOW).ok
    c = {**OK_CONTACT, "next_action": "revisar_manual"}
    assert evaluate_send(c, JOB, NO_STATS, R, NOW).reason == "fuera_de_cola"


def test_misma_empresa_hoy_se_pasa_a_manana():
    v = evaluate_send(OK_CONTACT, JOB, {**NO_STATS, "domain_sent_today": True}, R, NOW)
    assert v.reason == "dominio_hoy" and v.retry_after == NOW + timedelta(days=1)


def test_dominio_publico_no_cuenta_como_empresa():
    c = {**OK_CONTACT, "email": "juan@gmail.com"}
    assert evaluate_send(c, JOB, {**NO_STATS, "domain_sent_today": True}, R, NOW).ok


def test_limite_diario_automatico_8_a_17_cada_20_min_es_27():
    r = rules_from_schedule({"start_hour_art": 8, "end_hour_art": 17, "interval_minutes": 20})
    assert r.daily_limit == 27
    r2 = rules_from_schedule({"start_hour_art": 8, "end_hour_art": 17,
                              "interval_minutes": 20, "daily_limit": 10})
    assert r2.daily_limit == 10


def test_dias_convencion_python_lunes_es_0():
    assert parse_weekdays("0,1,2,3,4,5") == frozenset({0, 1, 2, 3, 4, 5})
    assert parse_weekdays("") == frozenset({0, 1, 2, 3, 4, 5})
    assert parse_weekdays("0,9,x") == frozenset({0})


def test_dia_habil_respeta_dias_configurados(monkeypatch):
    from modules import crm_service
    from modules.crm_service import ART_TZ, _is_sending_day
    monkeypatch.setattr(crm_service, "_get_holidays", lambda year: set())
    lunes = datetime(2026, 11, 30, 10, tzinfo=ART_TZ)
    domingo = datetime(2026, 11, 29, 10, tzinfo=ART_TZ)
    assert _is_sending_day(lunes)
    assert not _is_sending_day(domingo)
    # Solo lunes ('0'): el martes deja de ser hábil
    send_rules.set_cached_rules(SendRules(weekdays=frozenset({0})))
    assert _is_sending_day(lunes)
    assert not _is_sending_day(lunes + timedelta(days=1))
