"""Storage layer: SQLite connection, backup, and the SQL migration runner.

- database: connect() pragmas (WAL, foreign_keys, busy_timeout) + backup helper.
- migrations: ordered, checksummed, transactional SQL file runner.
- migrations/0001_initial.sql: full 16-table DDL.
"""
