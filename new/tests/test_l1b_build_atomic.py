"""The full L1b CLI build publishes all steps atomically."""

from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace

import pytest

from mystock.db.storage.connection import open_layer1a, open_layer1b
from mystock.presentation import cli


def test_l1b_build_rolls_back_earlier_steps_when_a_later_step_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    l1a_path = tmp_path / "layer1a.db"
    open_layer1a(l1a_path).close()
    l1b_path = tmp_path / "layer1b.db"
    settings = SimpleNamespace(layer1a_db=l1a_path, layer1b_db=l1b_path)

    def first_step(conn, _path, *, commit: bool) -> int:
        assert commit is False
        conn.execute("INSERT INTO meta_l1b (key, value) VALUES ('first_step', 'written')")
        return 1

    def failing_step(_conn, _path, *, commit: bool) -> int:
        assert commit is False
        raise RuntimeError("later derive failure")

    monkeypatch.setattr(cli, "Settings", lambda: settings)
    monkeypatch.setattr(cli, "_L1B_STEPS", {"first": first_step, "fail": failing_step})

    with pytest.raises(RuntimeError, match="later derive failure"):
        cli._cmd_l1b_build(argparse.Namespace(only=None))

    conn = open_layer1b(l1b_path)
    try:
        assert (
            conn.execute("SELECT value FROM meta_l1b WHERE key = 'first_step'").fetchone() is None
        )
    finally:
        conn.close()


def test_l1b_build_commits_all_real_steps_in_one_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    l1a_path = tmp_path / "layer1a.db"
    open_layer1a(l1a_path).close()
    l1b_path = tmp_path / "layer1b.db"
    monkeypatch.setattr(
        cli, "Settings", lambda: SimpleNamespace(layer1a_db=l1a_path, layer1b_db=l1b_path)
    )

    assert cli._cmd_l1b_build(argparse.Namespace(only=None)) == 0
