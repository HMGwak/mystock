"""FDR market adapter tests: record conversion, raw file rules, retry behavior.

No real network: fdr.StockListing / fdr.DataReader are monkeypatched to return
DataFrames built from fixture CSVs (tests/fixtures/raw/market_*.csv).
pandas is used here only to fabricate the upstream return values; every object
crossing the adapter boundary must be plain dicts of str/None.
"""

import gzip
import hashlib
import io
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

from mystock.ingestion import market
from mystock.ingestion.market import (
    FdrClient,
    MarketFetch,
    MarketSourceError,
    ingest_ohlcv,
    ingest_snapshot,
    ohlcv_file_path,
    persist_fetch,
    snapshot_file_path,
)
from mystock.storage.database import connect
from mystock.storage.migrations import migrate

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "raw"


def snapshot_df(name: str = "market_snapshot_sample.csv") -> pd.DataFrame:
    return pd.read_csv(FIXTURES / name, dtype={"Code": str})


def ohlcv_df() -> pd.DataFrame:
    return pd.read_csv(FIXTURES / "market_ohlcv_sample.csv", index_col="Date", parse_dates=True)


def make_client(**kwargs) -> FdrClient:
    kwargs.setdefault("sleep", lambda _seconds: None)  # never wait on real time
    return FdrClient(**kwargs)


@pytest.fixture
def db_conn(tmp_path: Path):
    conn = connect(tmp_path / "db" / "mystock.db")
    migrate(conn)
    yield conn
    conn.close()


# --- record conversion (snapshot) -------------------------------------------


def test_snapshot_records_are_plain_decimal_ready_dicts(monkeypatch) -> None:
    monkeypatch.setattr(market.fdr, "StockListing", lambda market_id: snapshot_df())
    fetch = make_client().fetch_snapshot(as_of=date(2026, 7, 29))

    assert len(fetch.records) == 5
    first = fetch.records[0]
    assert type(first) is dict
    assert all(type(v) is str or v is None for v in first.values())  # no pandas leakage
    assert first == {
        "code": "005930",
        "name": "삼성전자",
        "market": "KOSPI",
        "dept": None,  # empty CSV cell (NaN) must not leak as "nan"
        "close": "207000",
        "marcap": "1210179671856000",
        "stocks": "5846278608",
    }
    # Decimal-ready: every non-None numeric field parses exactly
    for key in ("close", "marcap", "stocks"):
        assert Decimal(first[key]) > 0
    # leading zero of stock code preserved (string dtype end-to-end)
    assert first["code"].startswith("00")
    # preferred-share row carries its Dept classification
    assert fetch.records[1]["dept"] == "우선주"


def test_snapshot_missing_columns_become_none_not_error(monkeypatch) -> None:
    monkeypatch.setattr(
        market.fdr,
        "StockListing",
        lambda market_id: snapshot_df("market_snapshot_missing_cols.csv"),
    )
    fetch = make_client().fetch_snapshot(as_of=date(2026, 7, 29))

    assert len(fetch.records) == 2
    for record in fetch.records:
        assert record["dept"] is None
        assert record["marcap"] is None
        assert record["close"] is not None  # present columns still convert


def test_snapshot_raw_csv_roundtrips_all_rows(monkeypatch) -> None:
    monkeypatch.setattr(market.fdr, "StockListing", lambda market_id: snapshot_df())
    fetch = make_client().fetch_snapshot(as_of=date(2026, 7, 29))

    reread = pd.read_csv(io.BytesIO(fetch.csv_bytes), dtype={"Code": str})
    assert len(reread) == 5
    assert "Marcap" in reread.columns  # raw payload keeps full upstream frame


# --- record conversion (OHLCV) -----------------------------------------------


def test_ohlcv_records_dates_and_nan(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def fake_reader(code, start, end):
        captured.update(code=code, start=start, end=end)
        return ohlcv_df()

    monkeypatch.setattr(market.fdr, "DataReader", fake_reader)
    fetch = make_client().fetch_ohlcv("005930", date(2026, 7, 1), date(2026, 7, 29))

    assert captured == {"code": "005930", "start": "2026-07-01", "end": "2026-07-29"}
    assert len(fetch.records) == 3
    first = fetch.records[0]
    assert first["date"] == "2026-07-01"  # Date index -> ISO string
    assert first["open"] == "334500"
    assert Decimal(first["change"]) == Decimal("-0.058383")
    assert all(type(v) is str or v is None for v in first.values())
    # last fixture row has an empty Change cell -> None, never "nan"/0
    assert fetch.records[2]["change"] is None
    assert fetch.records[2]["close"] == "309500"


def test_ohlcv_empty_frame_yields_no_records(monkeypatch) -> None:
    empty = ohlcv_df().iloc[0:0]
    monkeypatch.setattr(market.fdr, "DataReader", lambda code, start, end: empty)
    fetch = make_client().fetch_ohlcv("005930", date(2026, 7, 1), date(2026, 7, 29))
    assert fetch.records == []


# --- retry behavior ------------------------------------------------------------


def test_retry_succeeds_after_transient_failures(monkeypatch) -> None:
    calls = {"n": 0}
    delays: list[float] = []

    def flaky(market_id):
        calls["n"] += 1
        if calls["n"] < 3:
            raise ConnectionError("scraping hiccup")
        return snapshot_df()

    monkeypatch.setattr(market.fdr, "StockListing", flaky)
    fetch = make_client(retry_delay_seconds=0.5, sleep=delays.append).fetch_snapshot(
        as_of=date(2026, 7, 29)
    )

    assert calls["n"] == 3
    assert delays == [0.5, 1.0]  # linear backoff between attempts
    assert len(fetch.records) == 5


def test_retry_exhaustion_raises_market_source_error(monkeypatch) -> None:
    calls = {"n": 0}

    def always_fail(code, start, end):
        calls["n"] += 1
        raise RuntimeError("upstream HTML changed")

    monkeypatch.setattr(market.fdr, "DataReader", always_fail)
    with pytest.raises(MarketSourceError, match="after 3 attempts"):
        make_client().fetch_ohlcv("005930", date(2026, 7, 1), date(2026, 7, 29))
    assert calls["n"] == 3  # exactly max_attempts, no more


def test_no_retry_on_first_success(monkeypatch) -> None:
    calls = {"n": 0}

    def ok(market_id):
        calls["n"] += 1
        return snapshot_df()

    monkeypatch.setattr(market.fdr, "StockListing", ok)
    make_client().fetch_snapshot(as_of=date(2026, 7, 29))
    assert calls["n"] == 1


def test_client_rejects_invalid_max_attempts() -> None:
    with pytest.raises(ValueError):
        FdrClient(max_attempts=0)


# --- raw file path rules -------------------------------------------------------


def test_raw_file_path_rules() -> None:
    assert snapshot_file_path(Path("data/l1_raw/market/snapshots"), date(2026, 7, 29)) == Path(
        "data/l1_raw/market/snapshots/marcap_2026-07-29.csv.gz"
    )
    assert ohlcv_file_path(Path("data/l1_raw/market/ohlcv"), "005930", date(2026, 7, 1)) == Path(
        "data/l1_raw/market/ohlcv/005930_202607.csv.gz"
    )
    # month is derived from the batch start date
    assert ohlcv_file_path(Path("/x"), "000660", date(2025, 12, 1)).name == "000660_202512.csv.gz"


# --- persistence ---------------------------------------------------------------


def fetch_stub(csv_bytes: bytes = b"Code,Name\n005930,X\n") -> MarketFetch:
    return MarketFetch(
        endpoint="fdr.StockListing(KRX-MARCAP)",
        request_fingerprint="marcap:2026-07-29",
        request_json='{"market": "KRX-MARCAP", "as_of": "2026-07-29"}',
        requested_at="2026-07-29T00:00:01.000+00:00",
        received_at="2026-07-29T00:00:02.000+00:00",
        records=[{"code": "005930", "name": "X"}],
        csv_bytes=csv_bytes,
    )


def test_persist_fetch_writes_gzip_and_raw_file_row(db_conn, tmp_path: Path) -> None:
    fetch = fetch_stub()
    path = tmp_path / "snapshots" / "marcap_2026-07-29.csv.gz"
    raw_id = persist_fetch(db_conn, fetch, file_path=path, kind="snapshot")

    # gzip file on disk, decompresses to the exact pre-gzip bytes
    assert gzip.decompress(path.read_bytes()) == fetch.csv_bytes

    row = db_conn.execute(
        "SELECT source, endpoint, request_fingerprint, storage_codec, file_path,"
        " payload_sha256, http_status FROM l1a_raw_file WHERE id = ?",
        (raw_id,),
    ).fetchone()
    assert row == (
        "market",
        "fdr.StockListing(KRX-MARCAP)",
        "marcap:2026-07-29",
        "gzip",
        str(path),
        hashlib.sha256(fetch.csv_bytes).hexdigest(),  # sha256 over PRE-gzip bytes
        200,
    )
    run = db_conn.execute(
        "SELECT source, kind, outcome FROM l1a_ingestion_run WHERE id ="
        " (SELECT ingestion_run_id FROM l1a_raw_file WHERE id = ?)",
        (raw_id,),
    ).fetchone()
    assert run == ("market", "snapshot", "complete")


def test_persist_fetch_db_failure_removes_file(db_conn, tmp_path: Path) -> None:
    fetch = fetch_stub()
    blocker = tmp_path / "blocked"
    blocker.write_text("not a dir", encoding="utf-8")  # mkdir will fail
    with pytest.raises(OSError):
        persist_fetch(db_conn, fetch, file_path=blocker / "x.csv.gz", kind="snapshot")
    assert db_conn.execute("SELECT COUNT(*) FROM l1a_raw_file").fetchone()[0] == 0
    assert db_conn.execute("SELECT COUNT(*) FROM l1a_ingestion_run").fetchone()[0] == 0


def test_ingest_snapshot_end_to_end(db_conn, monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(market.fdr, "StockListing", lambda market_id: snapshot_df())
    raw_id = ingest_snapshot(
        db_conn, make_client(), tmp_path / "snapshots", as_of=date(2026, 7, 29)
    )
    path = tmp_path / "snapshots" / "marcap_2026-07-29.csv.gz"
    assert path.exists()
    row = db_conn.execute(
        "SELECT l1a_raw_file.file_path, l1a_ingestion_run.kind FROM l1a_raw_file"
        " JOIN l1a_ingestion_run ON l1a_ingestion_run.id = l1a_raw_file.ingestion_run_id"
        " WHERE l1a_raw_file.id = ?",
        (raw_id,),
    ).fetchone()
    assert row == (str(path), "snapshot")


def test_ingest_ohlcv_end_to_end(db_conn, monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(market.fdr, "DataReader", lambda code, start, end: ohlcv_df())
    raw_id = ingest_ohlcv(
        db_conn, make_client(), tmp_path / "ohlcv", "005930", date(2026, 7, 1), date(2026, 7, 29)
    )
    path = tmp_path / "ohlcv" / "005930_202607.csv.gz"
    assert path.exists()
    assert gzip.decompress(path.read_bytes()).decode("utf-8").splitlines()[0].startswith("Date,")
    kind = db_conn.execute(
        "SELECT kind FROM l1a_ingestion_run"
        " JOIN l1a_raw_file ON l1a_ingestion_run.id = ingestion_run_id"
        " WHERE l1a_raw_file.id = ?",
        (raw_id,),
    ).fetchone()[0]
    assert kind == "ohlcv"


def test_ingest_ohlcv_source_error_persists_nothing(db_conn, monkeypatch, tmp_path: Path) -> None:
    def fail(code, start, end):
        raise ConnectionError("down")

    monkeypatch.setattr(market.fdr, "DataReader", fail)
    with pytest.raises(MarketSourceError):
        ingest_ohlcv(
            db_conn,
            make_client(),
            tmp_path / "ohlcv",
            "005930",
            date(2026, 7, 1),
            date(2026, 7, 29),
        )
    assert db_conn.execute("SELECT COUNT(*) FROM l1a_raw_file").fetchone()[0] == 0
    assert list((tmp_path / "ohlcv").glob("*.csv.gz")) == []


def test_no_pykrx_anywhere() -> None:
    src_root = Path(__file__).resolve().parents[2] / "src"
    pattern = re.compile(r"^\s*(import|from)\s+pykrx\b", re.MULTILINE)
    for py in src_root.rglob("*.py"):
        assert not pattern.search(py.read_text(encoding="utf-8")), py
