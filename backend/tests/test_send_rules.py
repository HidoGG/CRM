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


def test_empresa_que_ya_reboto_va_a_revisar():
    # Caso Weatherford: otras casillas de la empresa rebotaron → la nueva no sale.
    v = evaluate_send(OK_CONTACT, JOB, {**NO_STATS, "domain_bounces": 7}, R, NOW)
    assert not v.ok and v.reason == "empresa_rebota" and v.retry_after is None


def test_empresa_que_reboto_no_frena_el_recordatorio_de_una_casilla_que_ya_llego():
    stats = {**NO_STATS, "sends": 1, "last_sent_at": NOW - timedelta(days=31),
             "domain_bounces": 3}
    assert evaluate_send(OK_CONTACT, JOB, stats, R, NOW).ok


def test_rebotes_de_gmail_no_frenan_otras_casillas_de_gmail():
    c = {**OK_CONTACT, "email": "juan@gmail.com"}
    assert evaluate_send(c, JOB, {**NO_STATS, "domain_bounces": 5}, R, NOW).ok


def test_empresa_que_ya_respondio_frena_a_las_otras_casillas():
    # Caso TETRA: contestaron desde otra casilla de la empresa.
    v = evaluate_send(OK_CONTACT, JOB, {**NO_STATS, "company_replies": 1}, R, NOW)
    assert not v.ok and v.reason == "empresa_respondio" and v.retry_after is None


def test_respuestas_en_gmail_no_frenan_a_otros_de_gmail():
    c = {**OK_CONTACT, "email": "ana@gmail.com"}
    assert evaluate_send(c, JOB, {**NO_STATS, "company_replies": 3}, R, NOW).ok


def test_empresa_con_2_mails_en_30_dias_espera():
    oldest = NOW - timedelta(days=10)
    stats = {**NO_STATS, "company_sends_window": 2, "company_window_oldest": oldest}
    v = evaluate_send(OK_CONTACT, JOB, stats, R, NOW)
    assert not v.ok and v.reason == "empresa_30_dias" and v.retry_after == oldest + timedelta(days=30)


def test_empresa_con_1_mail_en_30_dias_puede_recibir_otro():
    stats = {**NO_STATS, "company_sends_window": 1, "company_window_oldest": NOW - timedelta(days=3)}
    assert evaluate_send(OK_CONTACT, JOB, stats, R, NOW).ok


def test_limite_por_empresa_no_aplica_a_gmail():
    c = {**OK_CONTACT, "email": "pepe@gmail.com"}
    stats = {**NO_STATS, "company_sends_window": 9, "company_window_oldest": NOW}
    assert evaluate_send(c, JOB, stats, R, NOW).ok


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


def test_estimacion_de_horarios_respeta_ritmo_ventana_y_tope(monkeypatch):
    from modules import crm_service
    from modules.crm_service import ART_TZ, estimate_send_times
    monkeypatch.setattr(crm_service, "_get_holidays", lambda year: set())
    rules = SendRules(interval_minutes=20, start_hour=8, end_hour=17, daily_limit=3)
    send_rules.set_cached_rules(rules)
    now = datetime(2026, 12, 1, 9, 0, tzinfo=ART_TZ).astimezone(timezone.utc)  # martes 9:00
    pending = [{"id": i, "scheduled_at": now - timedelta(hours=1)} for i in range(1, 6)]
    est = estimate_send_times(pending, rules, sent_today=1, last_sent=now - timedelta(minutes=5), now=now)
    art = {k: v.astimezone(ART_TZ) for k, v in est.items()}
    # Último envío 8:55 → el próximo no antes de 9:15; después cada 20 min.
    assert (art[1].hour, art[1].minute) == (9, 15)
    assert (art[2].hour, art[2].minute) == (9, 35)
    # Tope 3/día (ya salió 1 hoy): el 3.º pasa al día siguiente a las 8:00.
    assert art[3].day == 2 and (art[3].hour, art[3].minute) == (8, 0)
    # El miércoles entran 3: los envíos 3, 4 y 5 (8:00, 8:20, 8:40).
    assert art[5].day == 2 and (art[5].hour, art[5].minute) == (8, 40)
    # Un 6.º ya pasaría al jueves.
    more = estimate_send_times(pending + [{"id": 6, "scheduled_at": now}], rules,
                               sent_today=1, last_sent=now - timedelta(minutes=5), now=now)
    assert more[6].astimezone(ART_TZ).day == 3


# ── Empresa excluida y dominio sin correo (dic. 2026) ──────────────────────

def test_empresa_excluida_nunca_sale():
    v = evaluate_send(OK_CONTACT, JOB, {**NO_STATS, "company_excluded": True}, R, NOW)
    assert not v.ok and v.reason == "empresa_excluida" and v.retry_after is None


def test_dominio_sin_correo_frena_aunque_ya_haya_recibido_mails():
    # Caso DLS / Petrex: la casilla había recibido un mail y se la reactivó a
    # mano, pero el dominio ya no existe → no sale.
    stats = {**NO_STATS, "sends": 1, "last_sent_at": NOW - timedelta(days=40),
             "domain_accepts_mail": False}
    v = evaluate_send(OK_CONTACT, JOB, stats, R, NOW)
    assert not v.ok and v.reason == "dominio_sin_correo"


def test_dominio_que_no_se_pudo_verificar_no_frena():
    assert evaluate_send(OK_CONTACT, JOB, {**NO_STATS, "domain_accepts_mail": None}, R, NOW).ok


def test_dominio_publico_no_se_revisa():
    gmail = {**OK_CONTACT, "email": "alguien@gmail.com"}
    assert evaluate_send(gmail, JOB, {**NO_STATS, "domain_accepts_mail": False}, R, NOW).ok


def test_motivo_de_mail_postergado():
    from datetime import datetime, timezone
    from modules.crm_service import deferral_note
    note = deferral_note("empresa_30_dias", {"company_sends_window": 4}, datetime(2026, 12, 28, 11, 0, tzinfo=timezone.utc))
    assert note == ("En espera: la empresa ya recibió 4 mails en los últimos 30 días (máximo 2). "
                    "Se reintenta el 28/12 08:00 hs.")
    assert "un mail hoy" in deferral_note("dominio_hoy", {}, datetime(2026, 12, 28, 11, 0, tzinfo=timezone.utc))


def test_reintento_cuando_se_libera_el_cupo_de_la_empresa():
    """clear.com.ar 28/12: 4 mails en 30 días, máximo 2 → vencen 3; el reintento
    es cuando vence el 3.º (rsanchez, 28/11 18:40 UTC), no el 1.º."""
    from datetime import datetime, timezone
    from modules.send_rules import company_quota_frees_at
    t = lambda d, h, m: datetime(2026, 11, d, h, m, tzinfo=timezone.utc)
    times = [t(26, 19, 20), t(27, 19, 20), t(28, 18, 40), t(30, 12, 0)]
    stats = {"company_sends_window": 4, "company_window_times": times, "company_window_oldest": times[0]}
    assert company_quota_frees_at(stats, t(30, 13, 0)) == datetime(2026, 12, 28, 18, 40, tzinfo=timezone.utc)
    # con 2 (justo el máximo) alcanza con que venza el más viejo
    stats2 = {"company_sends_window": 2, "company_window_times": times[2:], "company_window_oldest": times[2]}
    assert company_quota_frees_at(stats2, t(30, 13, 0)) == datetime(2026, 12, 28, 18, 40, tzinfo=timezone.utc)
