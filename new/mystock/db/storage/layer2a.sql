-- Layer 2a: one atomic current snapshot derived exclusively from Layer 1b.
CREATE TABLE IF NOT EXISTS indicator_value (
    corp_code          TEXT NOT NULL,
    period_end         TEXT NOT NULL,
    reprt_code         TEXT NOT NULL,
    indicator_code     TEXT NOT NULL,
    value_text         TEXT,
    status             TEXT NOT NULL
        CHECK (status IN ('ok','missing','not_applicable','invalid_input')),
    reason_code        TEXT,
    unit               TEXT NOT NULL,
    formula_inputs_json TEXT NOT NULL CHECK (json_valid(formula_inputs_json)),
    PRIMARY KEY (corp_code, period_end, reprt_code, indicator_code)
) STRICT;
