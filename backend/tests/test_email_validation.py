"""Validación de emails del importador (sin red: los MX se simulan)."""
from modules.email_validation import (
    levenshtein,
    looks_like_public_domain,
    suggest_domain,
    validate_candidates,
)
from modules.ocr_service import infer_company

KNOWN = {"halliburton.com": 12, "ypf.com": 30, "tsh.com.ar": 3}


def _cand(email, decision="approve", company="X"):
    return {"email": email, "decision": decision, "reason": "", "company": company}


def test_levenshtein():
    assert levenshtein("hallburton.com", "halliburton.com") == 1
    assert levenshtein("gmai.com", "gmail.com") == 1
    assert levenshtein("abc", "abc") == 0


def test_sugerencias_de_dominio():
    known = {**KNOWN, "gmail.com": 10_000}
    assert suggest_domain("hallburton.com", known) == "halliburton.com"
    assert suggest_domain("gmai.com", known) == "gmail.com"
    assert suggest_domain("tsh.com.an", known) == "tsh.com.ar"
    assert suggest_domain("halliburton.com", known) is None   # ya es conocido
    assert suggest_domain("pampaenergia.com", known) is None  # nada parecido


def test_dominios_publicos_y_errores_de_ocr():
    assert looks_like_public_domain("gmail.com")
    assert looks_like_public_domain("gmai.com")
    assert looks_like_public_domain("omail.com")
    assert not looks_like_public_domain("ypf.com")
    assert infer_company("gmai.com") is None
    assert infer_company("hotmail.com") is None
    assert infer_company("ypf.com") == "YPF"


def test_validacion_completa():
    cands = [
        _cand("rrhh@hallburton.com"),           # existe pero parecido → destildado
        _cand("seleccion@gmai.com", company="Gmai"),  # no existe → sugerencia
        _cand("info@noexiste-xyz.com"),          # no existe, sin sugerencia → inválido
        _cand("juan@ypf.con"),                   # casi igual a uno existente (typo)
        _cand("ok@pampaenergia.com"),            # todo bien
    ]
    mx = {"hallburton.com": True, "gmai.com": False, "noexiste-xyz.com": False,
          "ypf.con": False, "pampaenergia.com": True}
    out = {c["email"]: c for c in validate_candidates(cands, KNOWN, {"juan@ypf.com"}, mx=mx)}

    hb = out["rrhh@hallburton.com"]
    assert hb["suggested_email"] == "rrhh@halliburton.com" and hb["decision"] == "pending"

    gm = out["seleccion@gmai.com"]
    assert gm["suggested_email"] == "seleccion@gmail.com"
    assert gm["decision"] == "pending" and gm["company"] is None
    assert any("rebotar" in w for w in gm["warnings"])

    assert out["info@noexiste-xyz.com"]["decision"] == "invalid"
    assert out["juan@ypf.con"]["decision"] == "duplicate"

    ok = out["ok@pampaenergia.com"]
    assert ok["decision"] == "approve" and ok["warnings"] == [] and ok["suggested_email"] is None


def test_empresa_que_ya_reboto_queda_destildada():
    cands = [{"email": "sofia.castillo@weatherford.com", "decision": "approve"},
             {"email": "rrhh@ypf.com", "decision": "approve"}]
    out = {c["email"]: c for c in validate_candidates(
        cands, {"weatherford.com": 3, "ypf.com": 5}, set(), mx={},
        bounced_domains={"weatherford.com": 7})}
    w = out["sofia.castillo@weatherford.com"]
    assert w["decision"] == "pending" and "7 casillas" in w["reason"]
    assert any("ya rebotaron" in x for x in w["warnings"])
    assert out["rrhh@ypf.com"]["decision"] == "approve"


def test_casillas_casi_iguales_del_mismo_dominio():
    from modules.email_validation import similar_mailboxes
    existing = ["recepcioncv.nqn@clear.com.ar", "tgil@clear.com.ar", "recepcioncvnqn@otra.com"]
    assert similar_mailboxes("recepcioncvnqn@clear.com.ar", existing) == ["recepcioncv.nqn@clear.com.ar"]
    # una letra de diferencia (6+ letras)
    assert similar_mailboxes("recursos.humano@x.com", ["recursoshumanos@x.com"]) == ["recursoshumanos@x.com"]
    # cortas o distintas: no avisa
    assert similar_mailboxes("rrhh2@x.com", ["rrhh@x.com"]) == []
    assert similar_mailboxes("tgil@clear.com.ar", existing) == []
