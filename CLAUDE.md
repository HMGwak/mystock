# mystock

The contributor guide for this repository is [AGENTS.md](AGENTS.md). Read it before making changes.

It is the single source of truth for:

- project layout, commands, and verification expectations
- **data flow and layer boundaries** — the one-way `L1a -> L1b -> L2` rule, for both data and module imports
- data and security constraints (API keys, raw-source preservation, `NULL` handling)
- physical database schemas and candidate/cutover safety

Do not consult a separate architecture document; active structure and layer
definitions are maintained directly in `AGENTS.md`.
