"""DART OpenAPI: corporation roster, profiles, and financial statements.

client.py  call the API   -> DartEnvelope / CorpListResponse
raw.py     response bytes -> data/l1_raw/dart/{corplist,company,financials}/...
load.py    parsed rows    -> layer1a.db (fetch, dart_corp, dart_company, dart_financial_row)
"""
