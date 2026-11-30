import os
import sys
from pathlib import Path

# Permitir `import modules.*` desde backend/
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# DATABASE_URL dummy: create_engine es lazy, los tests unitarios nunca conectan.
# NO se carga el .env real a propósito — los tests no deben tocar producción.
os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://test:test@localhost:5432/test"
)


import pytest


@pytest.fixture(autouse=True)
def _default_send_rules(monkeypatch):
    """Reglas de envío de fábrica (lunes a sábado, etc.) sin tocar la base, y
    sin feriados: los tests no deben depender de internet (antes bajaban los
    feriados reales y fallaban cuando un lunes de prueba era feriado)."""
    from modules import crm_service, send_rules
    monkeypatch.setattr(crm_service, "_get_holidays", lambda year: set())
    send_rules.set_cached_rules(send_rules.SendRules())
    yield
    send_rules.set_cached_rules(None)
