from sufler.names import NameAlert


def alert() -> NameAlert:
    return NameAlert(("Artur", "Артур"))


def test_cap_05_name_alert_holds_the_sentence() -> None:
    alerts = alert().mentions("Fine. Artur, what is the rollback plan? Then lunch.", "12:00:00.0")
    assert [(a.name, a.text, a.t) for a in alerts] == [
        ("Artur", "Artur, what is the rollback plan?", "12:00:00.0")
    ]


def test_cap_05_no_alert_for_a_similar_word() -> None:
    assert alert().mentions("Arturo and the partur left. Артура нет", "12:00:00.0") == []
    assert [a.name for a in alert().mentions("Привет, Артур!", "12:00:02.0")] == ["Артур"]
