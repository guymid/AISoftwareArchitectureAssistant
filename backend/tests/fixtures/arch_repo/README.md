# Orders service (architecture fixture)

A tiny layered service: `app/api` (HTTP routes) calls `app/services`, which uses
`app/repositories` for persistence and `app/domain` for the business types.

Seeded defects for the analysis tests: a dependency cycle (api → services → repositories → api),
a layer violation (a repository imports the API layer), a god class (`app/domain/big.py`) and a
version conflict between `pyproject.toml` and `requirements.txt`.
