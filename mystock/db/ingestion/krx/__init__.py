"""KRX OpenAPI: daily quotes for KOSPI and KOSDAQ.

client.py  call the API           -> KrxResponse
raw.py     response bytes         -> data/l1_raw/.../<MARKET>_<yyyymmdd>.json.gz
load.py    parsed rows            -> layer1a.db (fetch + krx_daily_quote)
"""
