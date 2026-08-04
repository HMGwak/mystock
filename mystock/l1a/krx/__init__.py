"""KRX OpenAPI: daily quotes and index prices for KOSPI and KOSDAQ.

client.py  call the API           -> KrxResponse
raw.py     response bytes         -> data/l1_raw/.../<MARKET>_<yyyymmdd>.json.gz
load.py    parsed quote rows      -> layer1a.db (fetch + krx_daily_quote)
index.py   parsed index rows      -> layer1a.db (fetch + krx_index_daily),
                                     raw as IDX_<INDEX>_<yyyymmdd>.json.gz
"""
