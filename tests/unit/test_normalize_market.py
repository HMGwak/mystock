"""Market normalization tests: snapshot/OHLCV loads, append rules, readers.

The fixture CSVs are the same ones the adapter tests use; here they are read
with the stdlib csv module into the plain-dict record contract (str | None
values) - the exact shape FdrClient emits at the adapter boundary. No pandas.
"""

import json
import logging
import sqlite3
from csv import DictReader
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from mystock.ingestion.market import MarketFetch, persist_fetch
from mystock.ingestion.normalize_market import (
    NORMALIZER_VERSION,
    latest_observation,
    most_recent_observation,
    normalize_ohlcv,
    normalize_snapshot,
)
from mystock.storage.database import connect
from mystock.storage.migrations import migrate

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "raw"
T0 = "2026-07-29T09:00:00.000+00:00"
SNAPSHOT_DATE = date(2026, 7, 29)


class Clock:
    """Controllable timestamp source; tests advance it explicitly (no real time)."""

    def __init__(self, start: str = T0) -> None:
        self.now = start

    def __call__(self) -> str:
        return self.now


@pytest.fixture
def db_conn(tmp_path: Path):
    conn = connect(tmp_path / "db" / "mystock.db")
    migrate(conn)
    yield conn
    conn.close()


def _cell(value: str | None) -> str | None:
    return value if value else None


def load_snapshot_records(name: str = "market_snapshot_sample.csv") -> list[dict[str, str | None]]:
    with (FIXTURES / name).open(newline="", encoding="utf-8") as fh:
        return [
            {
                "code": _cell(row.get("Code")),
                "name": _cell(row.get("Name")),
                "market": _cell(row.get("Market")),
                "dept": _cell(row.get("Dept")),
                "close": _cell(row.get("Close")),
                "marcap": _cell(row.get("Marcap")),
                "stocks": _cell(row.get("Stocks")),
            }
            for row in DictReader(fh)
        ]


def load_ohlcv_records() -> list[dict[str, str | None]]:
    with (FIXTURES / "market_ohlcv_sample.csv").open(newline="", encoding="utf-8") as fh:
        return [
            {
                "date": _cell(row.get("Date")),
                "open": _cell(row.get("Open")),
                "high": _cell(row.get("High")),
                "low": _cell(row.get("Low")),
                "close": _cell(row.get("Close")),
                "volume": _cell(row.get("Volume")),
                "change": _cell(row.get("Change")),
            }
            for row in DictReader(fh)
        ]


def make_raw_file(conn, tmp_path: Path, fingerprint: str, name: str = "raw.csv.gz") -> int:
    """Register a market l1a_raw_file row (with a real gzip file) via the adapter path."""
    fetch = MarketFetch(
        endpoint="fdr.StockListing(KRX-MARCAP)",
        request_fingerprint=fingerprint,
        request_json="{}",
        requested_at=T0,
        received_at=T0,
        records=[],
        csv_bytes=b"raw,bytes\n",
    )
    return persist_fetch(conn, fetch, file_path=tmp_path / "l1" / name, kind="snapshot")


def seed_security(conn, code: str, *, name: str | None = None, market: str = "KOSPI") -> int:
    """Insert a corporation-linked security (as the DART corplist ingest would)."""
    cursor = conn.execute(
        "INSERT INTO l1b_corporation (corp_code, corp_name, created_at) VALUES (?, ?, ?)",
        ("9" + code + "0", name or code, T0),
    )
    cursor = conn.execute(
        "INSERT INTO l1b_security (corporation_id, stock_code, security_name, market, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (cursor.lastrowid, code, name or code, market, T0),
    )
    conn.commit()
    return cursor.lastrowid


def snapshot_record(code: str, **overrides) -> dict[str, str | None]:
    record: dict[str, str | None] = {
        "code": code,
        "name": f"name-{code}",
        "market": "KOSPI",
        "dept": None,
        "close": "1000",
        "marcap": "1000000",
        "stocks": "1000",
    }
    record.update(overrides)
    return record


def observations(conn, security_id: int) -> list[tuple]:
    return conn.execute(
        "SELECT security_id, trade_date, close_text, market_cap_text, listed_shares_text,"
        " currency, observed_at FROM l1b_market_observation WHERE security_id = ? ORDER BY id",
        (security_id,),
    ).fetchall()


def security_row(conn, code: str) -> tuple:
    return conn.execute(
        "SELECT corporation_id, stock_code, security_name, market, listed_shares_text"
        " FROM l1b_security WHERE stock_code = ?",
        (code,),
    ).fetchone()


# --- snapshot loading ----------------------------------------------------------


def test_snapshot_fixture_rows_and_values(db_conn, tmp_path: Path) -> None:
    records = load_snapshot_records()
    ids = {r["code"]: seed_security(db_conn, r["code"], name=r["name"]) for r in records}
    raw_id = make_raw_file(db_conn, tmp_path, "marcap:2026-07-29")

    result = normalize_snapshot(db_conn, raw_id, SNAPSHOT_DATE, records, clock=Clock())

    assert result.outcome == "data"
    assert result.inserted_rows == 5
    assert result.skipped is False
    assert result.new_security_codes == ()
    assert db_conn.execute("SELECT COUNT(*) FROM l1b_market_observation").fetchone()[0] == 5

    samsung = observations(db_conn, ids["005930"])
    assert len(samsung) == 1
    assert samsung[0] == (
        ids["005930"],
        "2026-07-29",
        "207000",  # close as canonical Decimal TEXT
        "1210179671856000",  # marcap: source value used, never close*shares
        "5846278608",
        "KRW",
        T0,  # observed_at from the injected clock
    )
    # preferred-share row landed on its own security
    pref = observations(db_conn, ids["005935"])
    assert pref[0][2:5] == ("151000", "121158051653000", "802371203")

    # latest snapshot shares reflected onto security current state
    assert security_row(db_conn, "005930")[4] == "5846278608"
    assert security_row(db_conn, "066970")[4] == "27141000"


def test_normalization_run_written_with_detail(db_conn, tmp_path: Path) -> None:
    seed_security(db_conn, "005930")
    raw_id = make_raw_file(db_conn, tmp_path, "marcap:2026-07-29")
    result = normalize_snapshot(
        db_conn, raw_id, SNAPSHOT_DATE, [snapshot_record("005930")], clock=Clock()
    )

    run = db_conn.execute(
        "SELECT id, raw_file_id, normalizer_version, outcome, detail_json,"
        " started_at, finished_at FROM l1a_normalization_run"
    ).fetchone()
    assert run[0] == result.run_id
    assert run[1:4] == (raw_id, NORMALIZER_VERSION, "data")
    detail = json.loads(run[4])
    assert detail["kind"] == "snapshot"
    assert detail["records"] == 1
    assert detail["inserted"] == 1
    assert detail["new_securities"] == []
    assert run[5] == T0 and run[6] == T0


def test_empty_records_outcome_no_data(db_conn, tmp_path: Path) -> None:
    raw_id = make_raw_file(db_conn, tmp_path, "marcap:2026-07-29")
    result = normalize_snapshot(db_conn, raw_id, SNAPSHOT_DATE, [], clock=Clock())

    assert result.outcome == "no_data"
    assert result.inserted_rows == 0
    assert db_conn.execute("SELECT COUNT(*) FROM l1b_market_observation").fetchone()[0] == 0
    outcome = db_conn.execute("SELECT outcome FROM l1a_normalization_run").fetchone()[0]
    assert outcome == "no_data"


def test_missing_values_stay_null_never_zero(db_conn, tmp_path: Path) -> None:
    # Fixture variant without Marcap/Dept columns: adapter emits None for them.
    records = load_snapshot_records("market_snapshot_missing_cols.csv")
    for r in records:
        seed_security(db_conn, r["code"], name=r["name"])
    raw_id = make_raw_file(db_conn, tmp_path, "marcap:2026-07-29")

    result = normalize_snapshot(db_conn, raw_id, SNAPSHOT_DATE, records, clock=Clock())

    assert result.inserted_rows == 2
    for row in db_conn.execute(
        "SELECT close_text, market_cap_text, listed_shares_text FROM l1b_market_observation"
    ):
        assert row[1] is None  # missing marcap -> NULL
        assert row[0] is not None and row[0] != "0"  # present close intact
        assert row[2] is not None and row[2] != "0"  # present shares intact
    # security current state: no non-NULL shares observation -> stays NULL
    assert security_row(db_conn, "005930")[4] == "5846278608"
    assert security_row(db_conn, "035420")[4] == "164225000"


def test_malformed_values_flagged_never_stored(db_conn, tmp_path: Path) -> None:
    sid = seed_security(db_conn, "005930")
    seed_security(db_conn, "000660")
    raw_id = make_raw_file(db_conn, tmp_path, "marcap:2026-07-29")
    records = [
        snapshot_record("005930", close="207,000", marcap="-100", stocks="abc"),
        snapshot_record("", close="5"),  # missing code -> skipped
        snapshot_record("000660", close=None, marcap=None, stocks=None),  # empty -> skipped
    ]

    result = normalize_snapshot(db_conn, raw_id, SNAPSHOT_DATE, records, clock=Clock())

    assert result.inserted_rows == 1
    (row,) = observations(db_conn, sid)
    assert row[2] == "207000"  # commas stripped -> canonical text
    assert row[3] is None  # negative marcap -> NULL, never 0 or the negative value
    assert row[4] is None  # unparseable shares -> NULL
    assert "negative_marcap:005930:'-100'" in result.flags
    assert "invalid_listed_shares:005930:'abc'" in result.flags
    assert "missing_code" in result.flags
    assert "empty_row:000660" in result.flags
    # skipped rows left no observations behind
    assert db_conn.execute("SELECT COUNT(*) FROM l1b_market_observation").fetchone()[0] == 1


def test_duplicate_rows_within_one_file_first_wins(db_conn, tmp_path: Path) -> None:
    sid = seed_security(db_conn, "005930")
    raw_id = make_raw_file(db_conn, tmp_path, "marcap:2026-07-29")
    records = [
        snapshot_record("005930", close="207000"),
        snapshot_record("005930", close="999999"),
    ]

    result = normalize_snapshot(db_conn, raw_id, SNAPSHOT_DATE, records, clock=Clock())

    assert result.inserted_rows == 1
    assert "duplicate_row:005930" in result.flags
    (row,) = observations(db_conn, sid)
    assert row[2] == "207000"  # first occurrence kept deterministically


# --- unknown codes ---------------------------------------------------------------


def test_unknown_stock_code_creates_unlinked_security_and_logs(
    db_conn, tmp_path: Path, caplog
) -> None:
    raw_id = make_raw_file(db_conn, tmp_path, "marcap:2026-07-29")
    record = snapshot_record("999999", name="신규상장", market="KOSDAQ")

    with caplog.at_level(logging.WARNING, logger="mystock.ingestion.normalize_market"):
        result = normalize_snapshot(db_conn, raw_id, SNAPSHOT_DATE, [record], clock=Clock())

    assert result.new_security_codes == ("999999",)
    sec = security_row(db_conn, "999999")
    assert sec[0] is None  # corporation_id NULL: not linked to any DART corporation
    assert sec[2:] == ("신규상장", "KOSDAQ", "1000")  # name/market from snapshot, shares refreshed
    assert any("999999" in message for message in caplog.messages)  # flag log emitted
    # observation points at the newly created security
    new_id = db_conn.execute("SELECT id FROM l1b_security WHERE stock_code = '999999'").fetchone()[
        0
    ]
    assert len(observations(db_conn, new_id)) == 1


def test_ohlcv_unknown_code_creates_stub_security(db_conn, tmp_path: Path) -> None:
    raw_id = make_raw_file(db_conn, tmp_path, "ohlcv:123456:2026-07")
    records = [{"date": "2026-07-01", "close": "100"}]

    result = normalize_ohlcv(db_conn, raw_id, "123456", records, clock=Clock())

    assert result.new_security_codes == ("123456",)
    sec = security_row(db_conn, "123456")
    assert sec[0] is None and sec[2] == "123456" and sec[3] is None  # no name/market context


# --- OHLCV loading ----------------------------------------------------------------


def test_ohlcv_fixture_rows_store_close_only(db_conn, tmp_path: Path) -> None:
    sid = seed_security(db_conn, "005930", name="삼성전자")
    raw_id = make_raw_file(db_conn, tmp_path, "ohlcv:005930:2026-07")

    result = normalize_ohlcv(db_conn, raw_id, "005930", load_ohlcv_records(), clock=Clock())

    assert result.outcome == "data"
    assert result.inserted_rows == 3
    rows = observations(db_conn, sid)
    assert [r[1] for r in rows] == ["2026-07-01", "2026-07-02", "2026-07-03"]
    assert [r[2] for r in rows] == ["314500", "286000", "309500"]
    assert all(r[3] is None and r[4] is None for r in rows)  # marcap/shares always NULL
    assert all(r[5] == "KRW" for r in rows)
    # OHLCV never touches security current-state shares
    assert security_row(db_conn, "005930")[4] is None


def price_daily_rows(conn, security_id: int) -> list[tuple]:
    return conn.execute(
        "SELECT trade_date, open_text, high_text, low_text, close_text, volume_text,"
        " amount_text, marcap_text, listed_shares_text, source, first_ingested_at"
        " FROM l1b_price_daily WHERE security_id = ? ORDER BY trade_date",
        (security_id,),
    ).fetchall()


def test_ohlcv_fixture_populates_wide_price_daily(db_conn, tmp_path: Path) -> None:
    sid = seed_security(db_conn, "005930", name="삼성전자")
    raw_id = make_raw_file(db_conn, tmp_path, "ohlcv:005930:2026-07")

    result = normalize_ohlcv(db_conn, raw_id, "005930", load_ohlcv_records(), clock=Clock())

    assert result.outcome == "data"
    rows = price_daily_rows(db_conn, sid)
    assert [r[0] for r in rows] == ["2026-07-01", "2026-07-02", "2026-07-03"]
    # open / high / low / close / volume all populated from the fixture
    assert rows[0][1:6] == ("334500", "339000", "311500", "314500", "24968382")
    assert rows[1][1:6] == ("290000", "304000", "281500", "286000", "38905074")
    assert rows[2][1:6] == ("288500", "313000", "283500", "309500", "31520538")
    # amount/marcap/listed_shares stay NULL (no snapshot coverage); source is fdr
    assert all(r[6] is None and r[7] is None and r[8] is None for r in rows)
    assert all(r[9] == "fdr" for r in rows)
    assert all(r[10] == T0 for r in rows)


def test_ohlcv_wide_first_write_wins_across_files(db_conn, tmp_path: Path) -> None:
    """A second raw covering the same dates never overwrites l1b_price_daily."""
    sid = seed_security(db_conn, "005930")
    first_id = make_raw_file(db_conn, tmp_path, "ohlcv:005930:2026-07", name="a.csv.gz")
    normalize_ohlcv(
        db_conn,
        first_id,
        "005930",
        [{"date": "2026-07-01", "open": "1", "high": "2", "low": "3",
          "close": "100", "volume": "10"}],
        clock=Clock(),
    )
    second_id = make_raw_file(db_conn, tmp_path, "ohlcv:005930:2026-07b", name="b.csv.gz")
    result = normalize_ohlcv(
        db_conn,
        second_id,
        "005930",
        [{"date": "2026-07-01", "open": "9", "high": "9", "low": "9",
          "close": "999", "volume": "99"}],
        clock=Clock(),
    )

    assert result.outcome == "data"  # observation appended; wide row ignored
    rows = price_daily_rows(db_conn, sid)
    assert len(rows) == 1
    assert rows[0][1:6] == ("1", "2", "3", "100", "10")  # first write survived


def test_ohlcv_wide_marcap_join_fills_snapshot_dates_only(db_conn, tmp_path: Path) -> None:
    """Snapshot-covered dates get marcap/shares; older dates stay NULL."""
    sid = seed_security(db_conn, "005930", name="삼성전자")
    snap_id = make_raw_file(db_conn, tmp_path, "marcap:2026-07-03", name="snap.csv.gz")
    normalize_snapshot(
        db_conn,
        snap_id,
        date(2026, 7, 3),
        [snapshot_record("005930", close="309500", marcap="1847000000000000",
                         stocks="5969782550")],
        clock=Clock(),
    )
    raw_id = make_raw_file(db_conn, tmp_path, "ohlcv:005930:2026-07", name="ohlcv.csv.gz")

    normalize_ohlcv(db_conn, raw_id, "005930", load_ohlcv_records(), clock=Clock())

    rows = {r[0]: r for r in price_daily_rows(db_conn, sid)}
    # 2026-07-03 is covered by the snapshot: marcap + listed shares backfilled
    assert rows["2026-07-03"][7] == "1847000000000000"
    assert rows["2026-07-03"][8] == "5969782550"
    # older dates have no snapshot coverage: NULL
    assert rows["2026-07-01"][7] is None and rows["2026-07-01"][8] is None
    assert rows["2026-07-02"][7] is None and rows["2026-07-02"][8] is None


def test_ohlcv_bad_date_skipped(db_conn, tmp_path: Path) -> None:
    seed_security(db_conn, "005930")
    raw_id = make_raw_file(db_conn, tmp_path, "ohlcv:005930:2026-07")
    records = [
        {"date": "2026-13-99", "close": "100"},  # invalid month/day
        {"date": None, "close": "100"},  # missing date
        {"date": "2026-07-01", "close": "314500"},
    ]

    result = normalize_ohlcv(db_conn, raw_id, "005930", records, clock=Clock())

    assert result.inserted_rows == 1
    assert sum(flag.startswith("bad_date:005930") for flag in result.flags) == 2
    rows = observations(db_conn, db_conn.execute("SELECT id FROM l1b_security").fetchone()[0])
    assert rows[0][1:3] == ("2026-07-01", "314500")


# --- append-only duplicate rule + readers ------------------------------------------


def test_duplicate_security_date_appends_and_latest_observed_at_wins(
    db_conn, tmp_path: Path
) -> None:
    sid = seed_security(db_conn, "005930")
    raw1 = make_raw_file(db_conn, tmp_path, "marcap:2026-07-29:a", "a.csv.gz")
    raw2 = make_raw_file(db_conn, tmp_path, "marcap:2026-07-29:b", "b.csv.gz")
    clock = Clock("2026-07-29T09:00:00.000+00:00")
    normalize_snapshot(
        db_conn, raw1, SNAPSHOT_DATE, [snapshot_record("005930", close="207000")], clock=clock
    )
    clock.now = "2026-07-29T10:00:00.000+00:00"  # a later fetch of the same trade date
    normalize_snapshot(
        db_conn, raw2, SNAPSHOT_DATE, [snapshot_record("005930", close="207500")], clock=clock
    )

    # append-only: two rows, no UPDATE
    assert len(observations(db_conn, sid)) == 2

    latest = latest_observation(db_conn, sid, SNAPSHOT_DATE)
    assert latest is not None
    assert latest.close == Decimal("207500")
    assert latest.observed_at == "2026-07-29T10:00:00.000+00:00"
    assert latest.currency == "KRW"
    # security current state also follows the newest observation
    assert security_row(db_conn, "005930")[4] == "1000"


def test_renormalize_same_raw_file_is_deterministic_noop(db_conn, tmp_path: Path) -> None:
    records = load_snapshot_records()
    for r in records:
        seed_security(db_conn, r["code"], name=r["name"])
    raw_id = make_raw_file(db_conn, tmp_path, "marcap:2026-07-29")
    clock = Clock()

    first = normalize_snapshot(db_conn, raw_id, SNAPSHOT_DATE, records, clock=clock)
    clock.now = "2026-07-29T11:00:00.000+00:00"  # stale rerun attempt, later clock
    second = normalize_snapshot(db_conn, raw_id, SNAPSHOT_DATE, records, clock=clock)

    assert second.skipped is True
    assert second.run_id == first.run_id
    assert second.outcome == first.outcome == "data"
    assert second.inserted_rows == first.inserted_rows == 5
    # nothing was written again
    assert db_conn.execute("SELECT COUNT(*) FROM l1b_market_observation").fetchone()[0] == 5
    assert db_conn.execute("SELECT COUNT(*) FROM l1a_normalization_run").fetchone()[0] == 1
    observed_ats = {r[0] for r in db_conn.execute("SELECT observed_at FROM l1b_market_observation")}
    assert observed_ats == {T0}


def test_most_recent_observation_picks_latest_trade_date(db_conn, tmp_path: Path) -> None:
    sid = seed_security(db_conn, "005930")
    raw_id = make_raw_file(db_conn, tmp_path, "ohlcv:005930:2026-07")
    normalize_ohlcv(db_conn, raw_id, "005930", load_ohlcv_records(), clock=Clock())

    recent = most_recent_observation(db_conn, sid)
    assert recent is not None
    assert recent.trade_date == date(2026, 7, 3)
    assert recent.close == Decimal("309500")
    assert recent.market_cap is None and recent.listed_shares is None

    assert latest_observation(db_conn, sid, date(2026, 7, 4)) is None  # no data for date


def test_security_shares_never_regress_on_out_of_order_ingest(db_conn, tmp_path: Path) -> None:
    seed_security(db_conn, "005930")
    raw_new = make_raw_file(db_conn, tmp_path, "marcap:2026-07-29", "new.csv.gz")
    raw_old = make_raw_file(db_conn, tmp_path, "marcap:2026-07-01", "old.csv.gz")
    normalize_snapshot(
        db_conn,
        raw_new,
        date(2026, 7, 29),
        [snapshot_record("005930", stocks="5000")],
        clock=Clock(),
    )
    # an older snapshot ingested afterwards must not regress the current state
    normalize_snapshot(
        db_conn,
        raw_old,
        date(2026, 7, 1),
        [snapshot_record("005930", stocks="4000")],
        clock=Clock(),
    )

    assert security_row(db_conn, "005930")[4] == "5000"
    # history is preserved in l1b_market_observation regardless
    sid = db_conn.execute("SELECT id FROM l1b_security WHERE stock_code = '005930'").fetchone()[0]
    assert {r[1] for r in observations(db_conn, sid)} == {"2026-07-01", "2026-07-29"}


def test_newer_snapshot_missing_shares_keeps_older_state(db_conn, tmp_path: Path) -> None:
    seed_security(db_conn, "005930")
    raw1 = make_raw_file(db_conn, tmp_path, "marcap:2026-07-01", "a.csv.gz")
    raw2 = make_raw_file(db_conn, tmp_path, "marcap:2026-07-29", "b.csv.gz")
    normalize_snapshot(
        db_conn, raw1, date(2026, 7, 1), [snapshot_record("005930", stocks="5000")], clock=Clock()
    )
    # newer snapshot without a shares value must not blank the known state
    normalize_snapshot(
        db_conn, raw2, SNAPSHOT_DATE, [snapshot_record("005930", stocks=None)], clock=Clock()
    )

    assert security_row(db_conn, "005930")[4] == "5000"


# --- failure handling ----------------------------------------------------------------


def test_unexpected_failure_records_error_run_and_raises(db_conn, tmp_path: Path) -> None:
    seed_security(db_conn, "005930")
    raw_id = make_raw_file(db_conn, tmp_path, "marcap:2026-07-29")
    db_conn.execute("DROP TABLE l1b_market_observation")  # force a mid-load failure
    db_conn.commit()

    with pytest.raises(sqlite3.OperationalError):
        normalize_snapshot(
            db_conn, raw_id, SNAPSHOT_DATE, [snapshot_record("005930")], clock=Clock()
        )

    run = db_conn.execute(
        "SELECT outcome, detail_json FROM l1a_normalization_run WHERE raw_file_id = ?", (raw_id,)
    ).fetchone()
    assert run[0] == "error"
    assert "OperationalError" in json.loads(run[1])["error"]
    # the failed attempt is terminal for this version: rerun is a no-op skip
    # (the skip path returns before touching any other table)
    rerun = normalize_snapshot(
        db_conn, raw_id, SNAPSHOT_DATE, [snapshot_record("005930")], clock=Clock()
    )
    assert rerun.skipped is True and rerun.outcome == "error"
    assert db_conn.execute("SELECT COUNT(*) FROM l1a_normalization_run").fetchone()[0] == 1
