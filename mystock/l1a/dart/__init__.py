"""DART OpenAPI: corporation roster, profiles, financial statements, dividends.

client.py    call the API   -> DartEnvelope / CorpListResponse
raw.py       response bytes -> data/l1_raw/dart/{corplist,company,financials,dividends}/...
load.py      parsed rows    -> layer1a.db (fetch, dart_corp, dart_company,
                                  dart_financial_row, dart_dividend)
backfill.py  listed universe x (year, report) financials collection, resumable
dividends.py listed universe x year alotMatter (dividend) collection, resumable
"""
