---
applyTo: "**/*.py"
---

# Python module guidance

- Keep LLM output limited to validated DSL/contracts; calculations stay in deterministic Python.
- Preserve type hints and Pydantic models; reject unknown fields.
- Prefer pure functions for analytics transforms; isolate I/O at edges.
- Do not hardcode API keys, passwords, or connection strings.
- When changing behavior, update or add focused tests under `tests/`.
