# Architecture report: domain-driven-hexagon

Commit `5c2d15a7e2d6` · 93 code files, 3561 lines, 36 modules · languages: typescript 85, sql 6, javascript 2

## Summary

The repository is a single NestJS/TypeScript monolith of ~3561 lines across 93 code files in 36 directories, organised as two vertical feature modules — user (32 files, 1111 lines) and wallet (9 files, 208 lines) — over a shared kernel in src/libs (ddd, application, api, db, ports, exceptions, types, utils, decorators) [2]. It is an explicit hexagonal/DDD design: the README is titled "Domain-Driven Hexagon" [11], domain primitives live in src/libs/ddd and modules/*/domain, while adapters sit at the edge (HTTP, GraphQL, CLI and message controllers plus SQL repositories that implement repository ports) [10][17]. CQRS is enforced by separate commands/ and queries/ folders with command.base.ts / query.base.ts and dedicated handlers [3][10], and domain events are published through EventEmitter2 injected into the repository [17]. Layer naming covers 56% of code files with only 2 imports against the declared direction presentation → application → infrastructure → domain [4], but the module graph reports 4 module-level strongly connected components plus 2 file-level cycles [5], and src/libs/ddd/index.ts is a hub with fan-in 21 (Ca=22, Ce=5) that itself sits inside a cycle [6][13].

## Architectural patterns

| Pattern | Present | Confidence | Evidence | Rationale |
|---|---|---|---|---|
| cqrs | yes | high | [3] Module dependency graph (directory → directory, number of file imports); [10] Role naming conventions (files and type names); [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence | Write and read paths are physically separated into commands/ (create-user.command.ts, create-user.service.ts) and queries/ (find-users.query-handler.ts) with base classes command.base.ts / query.base.ts and direction-specific DTOs [3][10]. |
| event_driven | yes | high | [17] src/modules/user/database/user.repository.ts; [10] Role naming conventions (files and type names); [3] Module dependency graph (directory → directory, number of file imports) | 6 Event types exist (user-created.domain-event.ts, user-address-updated.domain-event.ts) and are published via EventEmitter2 injected into UserRepository [17][10]; wallet/application/event-handlers/create-wallet-when-user-is-created.domain-event-handler.ts consumes them [3]. |
| hexagonal | yes | high | [11] README.md; [10] Role naming conventions (files and type names); [17] src/modules/user/database/user.repository.ts; [3] Module dependency graph (directory → directory, number of file imports) | The README is titled "Domain-Driven Hexagon" [11]; ports are declared in src/libs/ports and repository.port.ts / user.repository.port.ts [10], and adapters (http/graphql/cli/message controllers, SQL repositories) implement them while the domain core depends only on libs/ddd [3][17]. |
| layered | yes | high | [4] Layers and layer violations; [2] Directory tree (code files, depth ≤ 3); [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence | Folder/file naming assigns presentation (15), application (12), infrastructure (14) and domain (11) layers covering 56% of code files, with presentation → application as the dominant edge set (12 imports) [4]. |
| modular_monolith | yes | high | [2] Directory tree (code files, depth ≤ 3); [8] Hotspots (churn × complexity); [19] src/main.ts | One deployable (src/main.ts bootstrap(), src/app.module.ts) is split into vertical feature modules src/modules/user (32 files) and src/modules/wallet (9 files), each owning its own commands/queries/domain/database slices [2][8]. |
| repository | yes | high | [17] src/modules/user/database/user.repository.ts; [10] Role naming conventions (files and type names); [3] Module dependency graph (directory → directory, number of file imports) | UserRepository extends SqlRepositoryBase<UserEntity, UserModel> and implements UserRepositoryPort [17]; a generic repository port and base class exist in libs/ddd and libs/db with per-module ports [10][3]. |
| service_layer | yes | high | [10] Role naming conventions (files and type names); [8] Hotspots (churn × complexity); [4] Layers and layer violations | Business logic lives in create-user.service.ts and delete-user.service.ts which the presentation controllers call (12 presentation → application imports) [10][4]; create-user.service.ts is also the top code hotspot with 20 commits / 378 lines changed [8]. |
| microservices | no | – | [12] docker/docker-compose.yml; [8] Hotspots (churn × complexity); [19] src/main.ts | docker-compose.yml defines only postgres and pgadmin infrastructure containers [12]; there is a single app.module.ts / bootstrap() entry point and no per-service manifests or Dockerfiles [8][19]. |
| mvc | no | – | [10] Role naming conventions (files and type names); [2] Directory tree (code files, depth ≤ 3) | There are no views/templates and no model layer ("Model: 0 files"); the 5 "Controller" types are NestJS command/query entry points inside a CQRS/hexagonal layout, not an MVC triad [10]. |
| pipeline | no | – | [4] Layers and layer violations; [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence | src/libs/application/interceptors contains a single file (1 file, 61 lines) rather than an ordered chain of stages, and no ETL steps or workflow graph appear in the tree or module graph [2][3]. |

## Design problems

### 1. Four module-level dependency cycles make the layering unenforceable (high, cycle)

- **Measured:** 4 strongly connected components: user → commands/create-user → user (6 modules), wallet → application/event-handlers → wallet (3 modules), libs/ddd ↔ libs/utils (2), user/domain ↔ user/domain/events (2); plus 2 file-level cycles
- **Impact:** Any change in the domain or in a command handler can ripple through the whole module, so the declared presentation → application → infrastructure → domain rule cannot be checked or trusted; refactoring and independent testing of a slice require touching several modules at once.
- **Suggested refactoring:** Break each SCC by introducing explicit dependency direction: (a) extract the shared primitives used by both libs/ddd and libs/utils into a leaf package (e.g. src/libs/kernel) so utils no longer imports ddd; (b) move user/domain/events out of the domain folder's import cycle by having events depend only on libs/ddd base types, not back on the aggregate; (c) split src/modules/user into application (commands/, queries/) and presentation (http/graphql/cli controllers) packages so commands/create-user no longer imports the module root.
- **Evidence:** [5] Dependency cycles (Tarjan SCC); [3] Module dependency graph (directory → directory, number of file imports)

### 2. src/libs/ddd/index.ts is a barrel hub that couples every module to one file (high, coupling)

- **Measured:** src/libs/ddd/index.ts fan-in 21 (highest in the repo), Ca=22 Ce=5, I=0.185 A=0.615 D=0.2 and "in a cycle"; src/libs/exceptions/index.ts fan-in 14
- **Impact:** The barrel re-exports 7 heterogeneous concerns (aggregate-root.base, command.base, domain-event.base, entity.base, mapper.interface, repository.port, value-object.base) [13], so every edit to any of them touches all 21 dependents, and the file is itself part of a cycle with libs/utils.
- **Suggested refactoring:** Delete the barrel and import concrete modules (e.g. `import { Command } from 'libs/ddd/command.base'`); split src/libs/ddd into libs/domain-primitives (entity, aggregate-root, value-object, domain-event) and libs/application-contracts (command.base, query.base, mapper.interface, repository.port) so application code does not depend on the same package as the domain core.
- **Evidence:** [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence; [13] src/libs/ddd/index.ts; [14] src/libs/exceptions/index.ts

### 3. Layer labels do not match real responsibilities; 2 imports violate the declared direction (high, layering)

- **Measured:** 2 violations: application/interceptors/exception.interceptor.ts → api/api-error.response.ts (application→presentation) and db/sql-repository.base.ts → application/context/AppRequestContext.ts (infrastructure→application); presentation→presentation 12 imports, application→application 3; src/modules/user/commands/create-user is labelled "presentation" (I=0.846, A=0.0) yet contains create-user.servic
- **Impact:** The layer taxonomy cannot be used as a guardrail: the same folder holds services and controllers, DTOs are duplicated per transport (dtos/ vs dtos/graphql/), and an example folder (commands/create-user/graphql-example with its own dtos labelled "application") ships inside a production command module [3][6].
- **Suggested refactoring:** Split src/modules/user/commands/create-user into application/ (create-user.command.ts, create-user.service.ts) and presentation/ (create-user.http.controller.ts, .graphql-resolver.ts, .cli.controller.ts, .message.controller.ts); move ApiErrorResponse into a shared kernel package so interceptors stop importing from presentation; delete or relocate commands/create-user/graphql-example out of the production module.
- **Evidence:** [4] Layers and layer violations; [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence; [10] Role naming conventions (files and type names)

### 4. Static AppRequestContext is a hidden global dependency carrying transaction state (medium, coupling)

- **Measured:** src/libs/application/context: Ca=7 Ce=0, I=0.0, D=1.0 (zone of pain); RequestContextService exposes static getContext/setRequestId/getTransactionConnection/setTransactionConnection/cleanTransactionConnection; imported by infrastructure (sql-repository.base.ts) and application interceptors
- **Impact:** Request-scoped state is reachable from anywhere without appearing in any constructor signature, so repositories and services are implicitly coupled to a global; tests must mutate static state, concurrency between requests is unsafe, and the same import creates an infrastructure→application layer violation.
- **Suggested refactoring:** Make RequestContextService an injectable Nest provider (constructor-injected into sql-repository.base.ts and the interceptor), define a TransactionContextPort in src/libs/ports so infrastructure depends on a port instead of the application context, and remove all static members.
- **Evidence:** [15] src/libs/application/context/AppRequestContext.ts; [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence; [4] Layers and layer violations

### 5. Repository ↔ mapper file cycles, and infrastructure publishes domain events (medium, cycle)

- **Measured:** 2 file-level cycles: user.repository.ts → user.mapper.ts → user.repository.ts and wallet.repository.ts → wallet.mapper.ts; UserRepository constructor takes (pool, mapper, EventEmitter2)
- **Impact:** Persistence is both the event publisher and the mapper's collaborator, so a change to mapping or to event publishing forces edits in two files that import each other; domain events leak into the infrastructure adapter, making the repository untestable without an event bus.
- **Suggested refactoring:** Have user.mapper.ts depend only on DTO/entity types (no repository import); introduce an OutboxEventPublisher port in src/libs/ports and publish domain events from create-user.service.ts after the unit of work commits, removing EventEmitter2 from UserRepository's constructor.
- **Evidence:** [5] Dependency cycles (Tarjan SCC); [17] src/modules/user/database/user.repository.ts

### 6. wallet reaches into user's domain internals (medium, coupling)

- **Measured:** src/modules/wallet/application/event-handlers → src/modules/user/domain/events (1 edge), inside a 3-module SCC wallet → application/event-handlers → wallet
- **Impact:** The two feature modules are not independent: any rename or shape change of user-created.domain-event.ts breaks wallet, and the modules cannot be extracted or deployed separately later.
- **Suggested refactoring:** Define an integration-event contract (e.g. src/libs/contracts/user-created.integration-event.ts) that both modules depend on; have user publish the integration event from its application layer and wallet subscribe to that contract instead of importing user/domain/events.
- **Evidence:** [3] Module dependency graph (directory → directory, number of file imports); [5] Dependency cycles (Tarjan SCC)

### 7. Zone-of-pain clusters: stable, heavily depended-on shared code with no abstraction (medium, dependency)

- **Measured:** libs/application/context (I=0.0, D=1.0, Ca=7 Ce=0), libs/ports (I=0.0, D=1.0, Ca=3 Ce=0), libs/types (I=0.0, D=1.0), src/libs (I=0.0, D=1.0), src/configs (I=0.2, D=0.8), libs/exceptions (I=0.071, D=0.804)
- **Impact:** These packages are the most expensive to change yet expose no seams: every consumer is hard-wired to them, so a single edit propagates through many modules and cannot be substituted or mocked.
- **Suggested refactoring:** Introduce ports for the cross-cutting concerns (extend src/libs/ports with logger.port.ts-style contracts already used by libs/db), move src/configs behind a ConfigService port, and break the utils↔ddd cycle by extracting pure helpers into a leaf package that nothing imports back.
- **Evidence:** [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence

### 8. Architecture-enforcement config is the hottest file in the repository (medium, hotspot)

- **Measured:** .dependency-cruiser.js: 4 commits, 607 lines changed, complexity 54, score 0.2 (highest); create-user.service.ts: 20 commits, 378 lines changed, score 0.056
- **Impact:** The rules that are supposed to protect the architecture are themselves unstable and being retrofitted commit by commit, which suggests cycles are discovered reactively rather than prevented; create-user.service.ts accumulating changes indicates a growing service with no internal seams.
- **Suggested refactoring:** Version-pin the dependency-cruiser rule set in a shared package and run it as a blocking CI check (no manual edits per PR); split create-user.service.ts into collaborators behind ports (user validation, address update, event publishing) so each change touches one small unit.
- **Evidence:** [8] Hotspots (churn × complexity); [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence

## Diagrams

### System context (C4)

```mermaid
C4Context
title System context: Domain-Driven Hexagon
Person(dev, "Developer", "Software engineer who runs the application locally, interacts via HTTP/GraphQL endpoints or CLI commands.")
System(sys, "Domain-Driven Hexagon", "A reference implementation demonstrating Domain-Driven Design and the Hexagonal Architecture pattern using NodeJS, Type…")
Rel(dev, sys, "HTTP / GraphQL / CLI requests")
```

### Containers (C4)

```mermaid
C4Container
title Containers: Domain-Driven Hexagon
Person(dev, "Developer", "Software engineer who runs the application locally, interacts via HTTP/GraphQL endpoints or CLI commands.")
System_Boundary(sys_b, "Domain-Driven Hexagon") {
  Container(app, "Application Server", "NodeJS / TypeScript / NestJS", "Main application entry point src/ containing the hexagonal architecture: libs DDD primitives, DB access via Slonik, API…")
  ContainerDb(db, "PostgreSQL Database", "PostgreSQL Alpine Docker image", "Relational database accessed via Slonik. Contains migrations and seeds for the User and Wallet bounded contexts.")
  Container(pgadmin, "pgAdmin", "Docker dpage/pgadmin4", "Database administration tool for managing the PostgreSQL instance during development.")
}
Rel(dev, app, "HTTP / GraphQL / CLI requests", "HTTP/JSON")
Rel(app, db, "SQL queries via Slonik", "TCP/PostgreSQL wire protocol")
Rel(dev, pgadmin, "Database administration", "HTTP")
```

### Components: Application Server (C4)

```mermaid
C4Component
title Components: Application Server
Container_Boundary(app_b, "Application Server") {
  Component(app__root, "root", "NodeJS / TypeScript / NestJS", "2 files, 605 lines")
  Component(app_database, "database", "NodeJS / TypeScript / NestJS", "3 files, 73 lines, infrastructure layer")
  Component(app_database_migrations, "database/migrations", "NodeJS / TypeScript / NestJS", "4 files, 23 lines, infrastructure layer")
  Component(app_database_seeds, "database/seeds", "NodeJS / TypeScript / NestJS", "2 files, 32 lines, infrastructure layer")
  Component(app_src, "src", "NodeJS / TypeScript / NestJS", "2 files, 68 lines")
  Component(app_src_configs, "src/configs", "NodeJS / TypeScript / NestJS", "2 files, 40 lines")
  Component(app_src_libs, "src/libs", "NodeJS / TypeScript / NestJS", "37 files, 1401 lines, presentation layer")
  Component(app_src_modules, "src/modules", "NodeJS / TypeScript / NestJS", "41 files, 1319 lines, domain layer")
}
Rel(app_src, app_src_configs, "imports 1")
Rel(app_src, app_src_libs, "imports 2")
Rel(app_src, app_src_modules, "imports 2")
Rel(app_src_configs, app_src_libs, "imports 1")
Rel(app_src_modules, app_src_configs, "imports 3")
Rel(app_src_modules, app_src_libs, "imports 43")
```

### Components: pgAdmin (C4)

```mermaid
C4Component
title Components: pgAdmin
Container_Boundary(pgadmin_b, "pgAdmin") {
  Component(pgadmin__root, "root", "Docker dpage/pgadmin4", "2 files, 605 lines")
  Component(pgadmin_database, "database", "Docker dpage/pgadmin4", "3 files, 73 lines, infrastructure layer")
  Component(pgadmin_database_migrations, "database/migrations", "Docker dpage/pgadmin4", "4 files, 23 lines, infrastructure layer")
  Component(pgadmin_database_seeds, "database/seeds", "Docker dpage/pgadmin4", "2 files, 32 lines, infrastructure layer")
  Component(pgadmin_src, "src", "Docker dpage/pgadmin4", "2 files, 68 lines")
  Component(pgadmin_src_configs, "src/configs", "Docker dpage/pgadmin4", "2 files, 40 lines")
  Component(pgadmin_src_libs, "src/libs", "Docker dpage/pgadmin4", "37 files, 1401 lines, presentation layer")
  Component(pgadmin_src_modules, "src/modules", "Docker dpage/pgadmin4", "41 files, 1319 lines, domain layer")
}
Rel(pgadmin_src, pgadmin_src_configs, "imports 1")
Rel(pgadmin_src, pgadmin_src_libs, "imports 2")
Rel(pgadmin_src, pgadmin_src_modules, "imports 2")
Rel(pgadmin_src_configs, pgadmin_src_libs, "imports 1")
Rel(pgadmin_src_modules, pgadmin_src_configs, "imports 3")
Rel(pgadmin_src_modules, pgadmin_src_libs, "imports 43")
```

### Module dependencies (red = cycle)

```mermaid
flowchart LR
  m_src_libs_ddd["src/libs/ddd"]
  m_src_modules_user["src/modules/user"]
  m_src_libs_exceptions["src/libs/exceptions"]
  m_src_modules_user_domain["src/modules/user/domain"]
  m_src_modules_user_commands_create_user["src/modules/user/commands/create-user"]
  m_src_modules_user_database["src/modules/user/database"]
  m_src_libs_api["src/libs/api"]
  m_src_modules_user_queries_find_users["src/modules/user/queries/find-users"]
  m_src_libs_application_context["src/libs/application/context"]
  m_src_libs_db["src/libs/db"]
  m_src_modules_user_domain_value_objects["src/modules/user/domain/value-objects"]
  m_src_modules_wallet["src/modules/wallet"]
  m_src_modules_wallet_database["src/modules/wallet/database"]
  m_src_modules_wallet_domain["src/modules/wallet/domain"]
  m_src_modules_user_commands_create_user_["src/modules/user/commands/create-user/graphql-example"]
  m_src_modules_user_commands_delete_user["src/modules/user/commands/delete-user"]
  m_src["src"]
  m_src_configs["src/configs"]
  m_src_libs["src/libs"]
  m_src_libs_utils["src/libs/utils"]
  m_src_modules_wallet_application_event_h["src/modules/wallet/application/event-handlers"]
  m_src_libs_application_interceptors["src/libs/application/interceptors"]
  m_src_modules_user_domain_events["src/modules/user/domain/events"]
  m_src_modules_user_dtos["src/modules/user/dtos"]
  m_src_libs_ports["src/libs/ports"]
  m_src_modules_user_dtos_graphql["src/modules/user/dtos/graphql"]
  m_src_modules_wallet_domain_events["src/modules/wallet/domain/events"]
  m_src_libs_api_graphql["src/libs/api/graphql"]
  m_src_libs_types["src/libs/types"]
  m_src_modules_user_commands_create_user__2["src/modules/user/commands/create-user/graphql-example/dtos"]
  m_src -->|1| m_src_configs
  m_src -->|1| m_src_libs_application_context
  m_src -->|1| m_src_libs_application_interceptors
  m_src -->|1| m_src_modules_user
  m_src -->|1| m_src_modules_wallet
  m_src_configs -->|1| m_src_libs_utils
  m_src_libs_api -->|1| m_src_libs_ddd
  m_src_libs_application_interceptors -->|1| m_src_libs_api
  m_src_libs_application_interceptors -->|1| m_src_libs_application_context
  m_src_libs_application_interceptors -->|1| m_src_libs_exceptions
  m_src_libs_db -->|1| m_src_libs_application_context
  m_src_libs_db -->|1| m_src_libs_ddd
  m_src_libs_db -->|1| m_src_libs_exceptions
  m_src_libs_db -->|1| m_src_libs_ports
  m_src_libs_db -->|1| m_src_libs_types
  m_src_libs_ddd -->|4| m_src_libs
  m_src_libs_ddd -->|3| m_src_libs_application_context
  m_src_libs_ddd -->|4| m_src_libs_exceptions
  m_src_libs_ddd -->|1| m_src_libs_ports
  m_src_libs_ddd -->|2| m_src_libs_utils
  m_src_libs_exceptions -->|1| m_src_libs_application_context
  m_src_libs_utils -->|2| m_src_libs_ddd
  m_src_modules_user -->|1| m_src_libs_ddd
  m_src_modules_user -->|4| m_src_modules_user_commands_create_user
  m_src_modules_user -->|1| m_src_modules_user_commands_create_user_
  m_src_modules_user -->|2| m_src_modules_user_commands_delete_user
  m_src_modules_user -->|2| m_src_modules_user_database
  m_src_modules_user -->|1| m_src_modules_user_domain
  m_src_modules_user -->|1| m_src_modules_user_domain_value_objects
  m_src_modules_user -->|1| m_src_modules_user_dtos
  m_src_modules_user -->|3| m_src_modules_user_queries_find_users
  m_src_modules_user_commands_create_user -->|1| m_src_configs
  m_src_modules_user_commands_create_user -->|3| m_src_libs_api
  m_src_modules_user_commands_create_user -->|3| m_src_libs_ddd
  m_src_modules_user_commands_create_user -->|1| m_src_libs_exceptions
  m_src_modules_user_commands_create_user -->|1| m_src_libs_ports
  m_src_modules_user_commands_create_user -->|1| m_src_modules_user
  m_src_modules_user_commands_create_user -->|1| m_src_modules_user_database
  m_src_modules_user_commands_create_user -->|3| m_src_modules_user_domain
  m_src_modules_user_commands_create_user -->|1| m_src_modules_user_domain_value_objects
  m_src_modules_user_commands_create_user_ -->|1| m_src_libs_ddd
  m_src_modules_user_commands_create_user_ -->|1| m_src_modules_user_commands_create_user
  m_src_modules_user_commands_create_user_ -->|2| m_src_modules_user_commands_create_user__2
  m_src_modules_user_commands_create_user_ -->|1| m_src_modules_user_domain
  m_src_modules_user_commands_delete_user -->|1| m_src_configs
  m_src_modules_user_commands_delete_user -->|1| m_src_libs_api
  m_src_modules_user_commands_delete_user -->|2| m_src_libs_exceptions
  m_src_modules_user_commands_delete_user -->|1| m_src_modules_user
  m_src_modules_user_commands_delete_user -->|1| m_src_modules_user_database
  m_src_modules_user_database -->|1| m_src_libs_db
  m_src_modules_user_database -->|1| m_src_libs_ddd
  m_src_modules_user_database -->|1| m_src_modules_user
  m_src_modules_user_database -->|3| m_src_modules_user_domain
  m_src_modules_user_domain -->|1| m_src_libs_ddd
  m_src_modules_user_domain -->|1| m_src_libs_exceptions
  m_src_modules_user_domain -->|4| m_src_modules_user_domain_events
  m_src_modules_user_domain -->|2| m_src_modules_user_domain_value_objects
  m_src_modules_user_domain_events -->|4| m_src_libs_ddd
  m_src_modules_user_domain_events -->|1| m_src_modules_user_domain
  m_src_modules_user_domain_value_objects -->|1| m_src_libs
  m_src_modules_user_domain_value_objects -->|1| m_src_libs_ddd
  m_src_modules_user_domain_value_objects -->|1| m_src_libs_exceptions
  m_src_modules_user_dtos -->|2| m_src_libs_api
  m_src_modules_user_dtos_graphql -->|1| m_src_libs_api
  m_src_modules_user_dtos_graphql -->|1| m_src_libs_api_graphql
  m_src_modules_user_queries_find_users -->|1| m_src_configs
  m_src_modules_user_queries_find_users -->|3| m_src_libs_api
  m_src_modules_user_queries_find_users -->|5| m_src_libs_ddd
  m_src_modules_user_queries_find_users -->|3| m_src_modules_user_database
  m_src_modules_user_queries_find_users -->|1| m_src_modules_user_dtos
  m_src_modules_user_queries_find_users -->|1| m_src_modules_user_dtos_graphql
  m_src_modules_wallet -->|1| m_src_libs_ddd
  m_src_modules_wallet -->|1| m_src_modules_wallet_application_event_h
  m_src_modules_wallet -->|2| m_src_modules_wallet_database
  m_src_modules_wallet -->|1| m_src_modules_wallet_domain
  m_src_modules_wallet_application_event_h -->|1| m_src_modules_user_domain_events
  m_src_modules_wallet_application_event_h -->|1| m_src_modules_wallet
  m_src_modules_wallet_application_event_h -->|1| m_src_modules_wallet_database
  m_src_modules_wallet_application_event_h -->|1| m_src_modules_wallet_domain
  m_src_modules_wallet_database -->|1| m_src_libs_db
  m_src_modules_wallet_database -->|1| m_src_libs_ddd
  m_src_modules_wallet_database -->|1| m_src_modules_wallet
  m_src_modules_wallet_database -->|2| m_src_modules_wallet_domain
  m_src_modules_wallet_domain -->|1| m_src_libs_ddd
  m_src_modules_wallet_domain -->|2| m_src_libs_exceptions
  m_src_modules_wallet_domain -->|1| m_src_modules_wallet_domain_events
  m_src_modules_wallet_domain_events -->|1| m_src_libs_ddd
  linkStyle 19,21,23,24,25,26,30,36,37,41,47,48,51,55,58,68,72,73,76,77,81 stroke:#d33,stroke-width:2px
```

## Static facts

### Dependency cycles

- src/modules/user → src/modules/user/commands/create-user → src/modules/user (6 modules)
- src/modules/wallet → src/modules/wallet/application/event-handlers → src/modules/wallet (3 modules)
- src/libs/ddd → src/libs/utils → src/libs/ddd (2 modules)
- src/modules/user/domain → src/modules/user/domain/events → src/modules/user/domain (2 modules)

File-level import cycles: 2.

### Module metrics

| Module | Files | Ca | Ce | I | A | D | Zone | Layer |
|---|---|---|---|---|---|---|---|---|
| src/libs/ddd | 9 | 22 | 5 | 0.185 | 0.615 | 0.2 | – | – |
| src/modules/user | 3 | 4 | 15 | 0.789 | 0.0 | 0.211 | – | – |
| src/libs/exceptions | 4 | 13 | 1 | 0.071 | 0.125 | 0.804 | pain | – |
| src/modules/user/domain | 3 | 7 | 7 | 0.5 | 0.0 | 0.5 | – | domain |
| src/modules/user/commands/create-user | 6 | 2 | 11 | 0.846 | 0.0 | 0.154 | – | presentation |
| src/modules/user/database | 2 | 7 | 5 | 0.417 | 0.333 | 0.25 | – | infrastructure |
| src/libs/api | 5 | 9 | 1 | 0.1 | 0.167 | 0.733 | pain | presentation |
| src/modules/user/queries/find-users | 4 | 1 | 8 | 0.889 | 0.0 | 0.111 | – | presentation |
| src/libs/application/context | 2 | 7 | 0 | 0.0 | 0.0 | 1.0 | pain | application |
| src/libs/db | 1 | 2 | 5 | 0.714 | 1.0 | 0.714 | – | infrastructure |
| src/modules/user/domain/value-objects | 1 | 4 | 3 | 0.429 | 0.0 | 0.571 | – | domain |
| src/modules/wallet | 3 | 3 | 4 | 0.571 | 0.0 | 0.429 | – | – |
| src/modules/wallet/database | 2 | 3 | 4 | 0.571 | 0.0 | 0.429 | – | infrastructure |
| src/modules/wallet/domain | 2 | 4 | 3 | 0.429 | 0.25 | 0.321 | – | domain |
| src/modules/user/commands/create-user/graphql-example | 1 | 1 | 5 | 0.833 | 0.0 | 0.167 | – | presentation |
| src/modules/user/commands/delete-user | 2 | 1 | 5 | 0.833 | 0.0 | 0.167 | – | presentation |
| src | 2 | 0 | 5 | 1.0 | 0.0 | 0.0 | – | – |
| src/configs | 2 | 4 | 1 | 0.2 | 0.0 | 0.8 | pain | – |
| src/libs | 1 | 5 | 0 | 0.0 | 0.0 | 1.0 | pain | – |
| src/libs/utils | 3 | 3 | 2 | 0.4 | 0.0 | 0.6 | – | – |
| src/modules/wallet/application/event-handlers | 1 | 1 | 4 | 0.8 | 0.0 | 0.2 | – | application |
| src/libs/application/interceptors | 1 | 1 | 3 | 0.75 | 0.0 | 0.25 | – | application |
| src/modules/user/domain/events | 4 | 2 | 2 | 0.5 | 0.0 | 0.5 | – | domain |
| src/modules/user/dtos | 2 | 2 | 2 | 0.5 | 0.0 | 0.5 | – | – |
| src/libs/ports | 1 | 3 | 0 | 0.0 | 0.0 | 1.0 | pain | – |
| src/modules/user/dtos/graphql | 2 | 1 | 2 | 0.667 | 0.0 | 0.333 | – | presentation |
| src/modules/wallet/domain/events | 1 | 1 | 1 | 0.5 | 0.0 | 0.5 | – | domain |
| src/libs/api/graphql | 1 | 1 | 0 | 0.0 | 1.0 | 0.0 | – | presentation |
| src/libs/types | 6 | 1 | 0 | 0.0 | 0.0 | 1.0 | – | – |
| src/modules/user/commands/create-user/graphql-example/dtos | 2 | 1 | 0 | 0.0 | 0.0 | 1.0 | – | application |

_… and 6 more._

### Layers

Coverage 56% of code files; 2 violation(s).

| From | Layer | To | Layer |
|---|---|---|---|
| src/libs/application/interceptors/exception.interceptor.ts | application | src/libs/api/api-error.response.ts | presentation |
| src/libs/db/sql-repository.base.ts | infrastructure | src/libs/application/context/AppRequestContext.ts | application |

### God classes

_None._

### Long functions

_None._

### Hotspots (churn × complexity)

| File | Commits | Complexity | Score |
|---|---|---|---|
| .dependency-cruiser.js | 4 | 54 | 0.2 |
| src/modules/user/commands/create-user/create-user.service.ts | 20 | 3 | 0.056 |
| src/libs/ddd/entity.base.ts | 3 | 11 | 0.031 |
| src/modules/user/commands/create-user/create-user.http.controller.ts | 17 | 2 | 0.031 |
| src/modules/user/domain/user.entity.ts | 4 | 8 | 0.03 |
| src/libs/db/sql-repository.base.ts | 2 | 15 | 0.028 |
| src/modules/user/queries/find-users/find-users.query-handler.ts | 7 | 4 | 0.026 |
| src/libs/ddd/command.base.ts | 5 | 5 | 0.023 |
| src/libs/ddd/domain-event.base.ts | 4 | 4 | 0.015 |
| src/libs/guard.ts | 1 | 16 | 0.015 |

_… and 5 more._

### Dependencies

52 declared packages.

- **Possibly unused:** @nestjs/platform-express, apollo-server-core, apollo-server-express, graphql, jest-cucumber, reflect-metadata, rimraf, uuid

### Drift since the previous snapshot

- New module cycles: 0; resolved: 0
- Layer violations: +2

---
_Generated with 2 LLM call(s), 20054 tokens, in 112 s. Patterns and problems are the model's interpretation of the facts above; check the cited evidence._
