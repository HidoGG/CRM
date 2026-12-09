"""Reenvíos del Asistente: solo días hábiles (sin sábados con el cronograma lunes a viernes)."""
from datetime import datetime

from modules import career_resend, send_rules
from modules.crm_service import ART_TZ


def _weekdays_mon_fri():
    send_rules.set_cached_rules(send_rules.SendRules(weekdays=frozenset({0, 1, 2, 3, 4})))


def test_slots_saltan_fin_de_semana():
    _weekdays_mon_fri()
    # Jueves 10/12/2026 07:00 → 3 días hábiles: jueves, viernes y lunes (no sábado)
    now = datetime(2026, 12, 10, 7, 0, tzinfo=ART_TZ)
    slots = career_resend.build_schedule_slots(3, ["08:00"], now_art=now)
    days = [s.astimezone(ART_TZ).strftime("%a %d") for s in slots]
    assert days == ["Thu 10", "Fri 11", "Mon 14"]


def test_reenvio_de_sabado_pasa_al_lunes_misma_hora():
    _weekdays_mon_fri()
    saturday = datetime(2026, 12, 12, 13, 0, tzinfo=ART_TZ)
    moved = career_resend.next_business_slot(saturday).astimezone(ART_TZ)
    assert (moved.weekday(), moved.day, moved.hour, moved.minute) == (0, 14, 13, 0)


def test_feriado_tambien_se_saltea(monkeypatch):
    _weekdays_mon_fri()
    from modules import crm_service
    monkeypatch.setattr(crm_service, "_get_holidays", lambda year: {"2026-12-14"})
    friday = datetime(2026, 12, 11, 8, 0, tzinfo=ART_TZ)
    moved = career_resend.next_business_slot(friday).astimezone(ART_TZ)
    assert moved.day == 15  # lunes feriado → martes
