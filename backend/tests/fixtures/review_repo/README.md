# Accounts service

A small user-accounts API. `app/api` holds the HTTP routes and their authentication
dependencies, `app/services` the use cases, `app/repositories` the SQL access, `app/domain` the
business types and `app/db` the database connection.

Run it with `uvicorn app.api.routes:app`.
