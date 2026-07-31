"""Storage layer: SQLite connection, backup, and schema version runner.

- database: connect() pragmas (WAL, foreign_keys, busy_timeout) + backup helper.
- schema: ordered, checksummed, transactional DDL under schema_versions/.
- schema_versions/0001_initial.sql: full table DDL (later files evolve it).
"""
