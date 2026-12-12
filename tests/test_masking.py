from harness_for_vtom.config import MaskingConfig, MaskingRule
from harness_for_vtom.masking import Masker


def _masker() -> Masker:
    cfg = MaskingConfig(
        custom=[MaskingRule(name="h", pattern=r"\bsrv-[a-z0-9-]+\b", placeholder="HOST")]
    )
    return Masker.from_config(cfg)


def test_roundtrip() -> None:
    m = _masker()
    text = "Job failed on srv-db-01 (10.1.2.3), mail ops@example.com, host db.prod.example.com"
    masked = m.mask(text)
    for secret in ("srv-db-01", "10.1.2.3", "ops@example.com", "db.prod.example.com"):
        assert secret not in masked
    assert m.unmask(masked) == text


def test_same_value_same_placeholder() -> None:
    m = _masker()
    assert m.mask("10.0.0.1 10.0.0.1 10.0.0.2") == "<IP_1> <IP_1> <IP_2>"


def test_unmask_tool_arguments() -> None:
    m = _masker()
    masked = m.mask("srv-app-02")
    args = {"host": masked, "list": [masked], "n": 3}
    assert m.unmask_obj(args) == {"host": "srv-app-02", "list": ["srv-app-02"], "n": 3}


def test_placeholders_not_masked_again() -> None:
    m = _masker()
    once = m.mask("10.0.0.1")
    assert m.mask(once) == once


def test_reset_clears_mapping() -> None:
    m = _masker()
    masked = m.mask("10.0.0.1")
    m.reset()
    assert m.unmask(masked) == masked


def test_disabled() -> None:
    m = Masker.from_config(MaskingConfig(enabled=False))
    assert m.mask("10.0.0.1") == "10.0.0.1"
