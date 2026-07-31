"""Skeleton smoke tests: the package imports and the CLI prints help."""

import pytest

from mystock.presentation.cli import main


def test_cli_main_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    assert "usage: mystock" in out
