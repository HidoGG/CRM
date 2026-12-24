"""Recordatorio diario: el total real, no el tope de la lista."""
from datetime import date

from modules.engagement_service import reminder_text


def test_total_real_y_cuantos_faltan():
    due = [{"company": "YPF", "email": "a@ypf.com", "next_action": "seguir", "follow_up_date": "2026-12-20"}]
    subject, body = reminder_text(due, 45, date(2026, 12, 24))
    assert subject == "CRM: 45 seguimiento(s) pendiente(s) — 2026-12-24"
    assert "Tenés 45" in body and "… y 44 más" in body
    assert "seguimiento — vencía 2026-12-20" in body


def test_sin_resto_no_dice_mas():
    due = [{"company": None, "name": "Juan", "email": "j@x.com", "next_action": "portal", "follow_up_date": "2026-12-24"}]
    _, body = reminder_text(due, 1, date(2026, 12, 24))
    assert "más" not in body.split("\n\n")[1] and "Juan" in body and "postular en el portal" in body
