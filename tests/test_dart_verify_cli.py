from mystock import cli
from mystock.config import Settings


def test_dart_verify_runs_supported_workflow(monkeypatch) -> None:
    observed: list[tuple[Settings, frozenset[str]]] = []

    def fake_verify(settings: Settings, skip: frozenset[str]) -> bool:
        observed.append((settings, skip))
        return True

    monkeypatch.setattr(cli, "verify_all", fake_verify)

    assert cli.main(["dart", "verify", "--skip", "corp,company"]) == 0
    assert observed[0][1] == frozenset({"corp", "company"})


def test_dart_verify_returns_failure_for_mismatch(monkeypatch) -> None:
    def fake_verify(_settings: Settings, _skip: frozenset[str]) -> bool:
        return False

    monkeypatch.setattr(cli, "verify_all", fake_verify)

    assert cli.main(["dart", "verify"]) == 1
