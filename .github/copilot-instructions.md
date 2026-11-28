# Copilot instructions — 1C data assistant (NL2DSL)

## Product

- NL2DSL analytics over 1C sales snapshots: LLM outputs typed JSON-DSL only; pandas executes calculations.
- Trust over capability: prefer honest refusal/clarification over a plausible wrong number.
- Understanding belongs to the model; arithmetic, ranking, and deltas belong to deterministic code.
- Public demos use synthetic data only. Never add real credentials, personal data, or live connection strings to the repo.

## Architecture constraints

- Keep `extra="forbid"` on Pydantic contracts; do not loosen validation to “make it work”.
- Do not let the LLM invent SQL or compute business totals in free text.
- Prefer existing modules under `src/` over new parallel pipelines.
- Document non-trivial design choices in ADR / decision log when changing architecture.

## Interaction with the developer

- Follow `AGENTS.md`: blocking questions must use interactive choice (`ask_user_question`), not a trailing list of open questions.
- Do not start mutating work without an explicit go-ahead when the user only asked to analyze/propose.

## Engineering defaults

- Python 3.12; keep CI green (`pytest`, lint, secret scans).
- No secrets in code, logs, commits, or examples — use env var names only.
- Prefer minimal, reversible diffs; avoid drive-by refactors.
- Tests and golden cases must stay deterministic; update fixtures deliberately.
