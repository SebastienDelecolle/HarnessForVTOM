import string

from harness_for_vtom.i18n import EN, FR, Messages


def _fields(template: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(template) if name}


def test_catalogs_have_same_keys_and_placeholders() -> None:
    assert set(EN) == set(FR)
    for key in EN:
        assert _fields(EN[key]) == _fields(FR[key]), key


def test_language_selection() -> None:
    assert Messages("fr")("cleared") == "Conversation effacée."
    assert Messages("fr-FR").language == "fr"
    assert Messages("de")("cleared") == "Conversation cleared."
    assert Messages()("cost_known", cost=0.5) == "cost $0.5000"
