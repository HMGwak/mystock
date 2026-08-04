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

CREATE TABLE IF NOT EXISTS "CR_current_ratio" (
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

CREATE TABLE IF NOT EXISTS "QR_quick_ratio" (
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

CREATE TABLE IF NOT EXISTS "EQ_equity_ratio" (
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

CREATE TABLE IF NOT EXISTS "GPM_gross_profit_margin" (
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

CREATE TABLE IF NOT EXISTS "NPM_net_profit_margin" (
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

CREATE TABLE IF NOT EXISTS "ROA_return_on_ending_assets" (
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

CREATE TABLE IF NOT EXISTS "CFO_cfo_margin" (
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

CREATE TABLE IF NOT EXISTS "CX_capex_ratio" (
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

CREATE TABLE IF NOT EXISTS "ICR_interest_coverage_ratio" (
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

CREATE TABLE IF NOT EXISTS "CASH_cash_ratio" (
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

CREATE TABLE IF NOT EXISTS "CLR_current_liabilities_ratio" (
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

CREATE TABLE IF NOT EXISTS "COGS_cost_of_sales_ratio" (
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

CREATE TABLE IF NOT EXISTS "SGA_sga_ratio" (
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

CREATE TABLE IF NOT EXISTS "FCFM_fcf_margin" (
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

CREATE TABLE IF NOT EXISTS "CFD_cfo_to_debt_ratio" (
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

CREATE TABLE IF NOT EXISTS "TAT_total_asset_turnover" (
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

CREATE TABLE IF NOT EXISTS "ITO_inventory_turnover" (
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

CREATE TABLE IF NOT EXISTS "RTO_receivables_turnover" (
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

CREATE TABLE IF NOT EXISTS "FCF_free_cash_flow" (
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

CREATE TABLE IF NOT EXISTS "PER_price_earnings_ratio" (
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

CREATE TABLE IF NOT EXISTS "PBR_price_to_book_ratio" (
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

CREATE TABLE IF NOT EXISTS "PSR_price_to_sales_ratio" (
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

CREATE TABLE IF NOT EXISTS "PCR_price_to_cfo_ratio" (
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

CREATE TABLE IF NOT EXISTS "ROAE_return_on_average_equity" (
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

CREATE TABLE IF NOT EXISTS "ROAA_return_on_average_assets" (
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

CREATE TABLE IF NOT EXISTS "TCR_total_cost_ratio" (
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

CREATE TABLE IF NOT EXISTS "SGP_sga_to_gross_profit" (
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

CREATE TABLE IF NOT EXISTS "BDR_borrowings_to_assets" (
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

CREATE TABLE IF NOT EXISTS "FCC_flow_cash_coverage" (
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

CREATE TABLE IF NOT EXISTS "SCC_stock_cash_coverage" (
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

CREATE TABLE IF NOT EXISTS "ROIC_return_on_invested_capital" (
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

CREATE TABLE IF NOT EXISTS "WACC_wacc" (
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

CREATE TABLE IF NOT EXISTS "RGRW_revenue_yoy_growth" (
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

CREATE TABLE IF NOT EXISTS "OPGW_operating_profit_yoy_growth" (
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

CREATE TABLE IF NOT EXISTS "NIGW_net_income_yoy_growth" (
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

CREATE TABLE IF NOT EXISTS "SPREAD_roic_wacc_spread" (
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
