# ADR 001: Layered architecture

## Decision

We use three layers: api, services, repositories. The api layer must never import repositories directly.
