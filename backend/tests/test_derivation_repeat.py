"""Una derivación ya guardada no se vuelve a guardar (Tecpetrol 26/12 y 27/12)."""
from contextlib import contextmanager
from types import SimpleNamespace

from modules import engagement_service


class _FakeSession:
    def __init__(self, prev):
        self.prev = prev
        self.sql = []

    def execute(self, stmt, params=None):
        sql = str(stmt)
        self.sql.append(sql)
        row = self.prev if "SELECT derivation_kind" in sql else None
        return SimpleNamespace(fetchone=lambda: row, fetchall=lambda: [])


def _run(monkeypatch, prev):
    session = _FakeSession(prev)

    @contextmanager
    def fake_get_session():
        yield session

    history = []
    monkeypatch.setattr(engagement_service, "get_session", fake_get_session)
    monkeypatch.setattr(engagement_service, "insert_history", lambda *a, **kw: history.append(kw))
    monkeypatch.setattr(engagement_service, "_plan_derivation",
                        lambda *a, **kw: {"task_status": "pendiente", "other_id": None, "other_sends": 0})
    deriv = SimpleNamespace(kind="portal", target="https://linktr.ee/Tecpetrol")
    job = {"id": 9, "contact_id": 501, "email": "rrhh@ejemplo.com"}
    status = engagement_service._store_derivation(job, deriv, None)
    return status, session, history


def test_la_misma_derivacion_no_se_repite(monkeypatch):
    status, session, history = _run(monkeypatch, ("portal", "https://linktr.ee/Tecpetrol", "pendiente"))
    assert status == "pendiente"
    assert history == []  # nada nuevo en el historial
    assert not any("reply_kind = 'derivacion'" in s for s in session.sql)  # no se reinicia la tarea
    assert any("replied_at IS NULL" in s for s in session.sql)  # sus envíos quedan como respondidos


def test_derivacion_nueva_se_guarda_y_pone_seguimiento_al_dia(monkeypatch):
    status, session, history = _run(monkeypatch, (None, None, None))
    assert status == "pendiente"
    assert len(history) == 1
    update = next(s for s in session.sql if "reply_kind = 'derivacion'" in s)
    assert "follow_up_date" in update
