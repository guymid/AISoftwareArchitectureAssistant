# Shop

A small layered shop service used as a test fixture.

## Architecture

The API layer calls services, services call repositories. Repositories talk to the database.

## Running

Run `uvicorn shop.api.app:app`.
