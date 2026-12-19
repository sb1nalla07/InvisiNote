# InvisiNote
Scope is FR-01 through FR-05 in docs/spec.md. Use Python 3.14.
Run python -m pytest -q and python -m ruff check . from the root.
Tests use a new disposable PostgreSQL cluster. Never target a real database in tests.
Use synthetic text only. Never read or commit local .env files, user content or audio.
Telegram identity is server-side. Check owner and version in every action.
Do not retry an uncertain Telegram delivery. Avoid logging tokens and message bodies.
No external calls in tests and no paid AI fallback. Review using docs/dot-qa.md.
