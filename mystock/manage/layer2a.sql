-- Layer 2a: one atomic current snapshot derived exclusively from Layer 1b.

CREATE TABLE IF NOT EXISTS "DE_debt_to_equity_ratio" (
    corp_code           TEXT NOT NULL,
    period_end          TEXT NOT NULL,
    reprt_code          TEXT NOT NULL,
    value_text          TEXT,
    status              TEXT NOT NULL
        CHECK (status IN ('ok','missing','not_applicable','invalid_input')),
    reason_code         TEXT,
    unit                TEXT NOT NULL,
    formula_inputs_json TEXT NOT NULL CHECK (json_valid(formula_inputs_json)),
    PRIMARY KEY (corp_code, period_end, reprt_code)
) STRICT;

CREATE TABLE IF NOT EXISTS "OPM_operating_profit_margin" (
    corp_code           TEXT NOT NULL,
    period_end          TEXT NOT NULL,
    reprt_code          TEXT NOT NULL,
    value_text          TEXT,
    status              TEXT NOT NULL
        CHECK (status IN ('ok','missing','not_applicable','invalid_input')),
    reason_code         TEXT,
    unit                TEXT NOT NULL,
    formula_inputs_json TEXT NOT NULL CHECK (json_valid(formula_inputs_json)),
    PRIMARY KEY (corp_code, period_end, reprt_code)
) STRICT;

CREATE TABLE IF NOT EXISTS "ROE_return_on_ending_equity" (
    corp_code           TEXT NOT NULL,
    period_end          TEXT NOT NULL,
    reprt_code          TEXT NOT NULL,
    value_text          TEXT,
    status              TEXT NOT NULL
        CHECK (status IN ('ok','missing','not_applicable','invalid_input')),
    reason_code         TEXT,
    unit                TEXT NOT NULL,
    formula_inputs_json TEXT NOT NULL CHECK (json_valid(formula_inputs_json)),
    PRIMARY KEY (corp_code, period_end, reprt_code)
) STRICT;
