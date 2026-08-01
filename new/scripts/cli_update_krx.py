"""Interactive CLI for the KRX daily-quote update path.

    uv run python scripts/cli_update_krx.py

1) 갱신 - 마지막 적재일(포함)부터 오늘까지 라이브로 채운다.
2) 기간 값 대체 - YYYYMMDD 두 개를 받아 그 구간을 라이브로 재적재한다.
   코드는 준비돼 있지만 update_krx._REPLACE_ENABLED가 False라 실제로는
   동작하지 않는다 (안내 메시지만 출력하고 끝).
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from update_krx import replace_range, update  # noqa: E402

from mystock.config import Settings  # noqa: E402
from mystock.db.ingestion.krx.client import KrxClient  # noqa: E402
from mystock.db.storage.connection import open_layer1a  # noqa: E402


def _parse_yyyymmdd(text: str) -> date:
    text = text.strip()
    return date(int(text[:4]), int(text[4:6]), int(text[6:8]))


def main() -> int:
    settings = Settings()
    if settings.krx_api_key is None:
        print("KRX_API_KEY가 설정되지 않았습니다 (.env).", file=sys.stderr)
        return 2

    print("1) 갱신 (마지막 적재일 ~ 오늘)")
    print("2) 기간 값 대체 (YYYYMMDD~YYYYMMDD) - 현재 비활성화")
    choice = input("선택: ").strip()

    conn = open_layer1a(settings.layer1a_db)
    try:
        with KrxClient(settings.krx_api_key.get_secret_value()) as client:
            if choice == "1":
                update(conn, client, settings.krx_raw_dir, settings.data_root)
            elif choice == "2":
                start_text = input("시작일(YYYYMMDD): ")
                end_text = input("종료일(YYYYMMDD): ")
                replace_range(
                    conn,
                    client,
                    settings.krx_raw_dir,
                    settings.data_root,
                    _parse_yyyymmdd(start_text),
                    _parse_yyyymmdd(end_text),
                )
            else:
                print(f"알 수 없는 선택: {choice!r}", file=sys.stderr)
                return 2
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
