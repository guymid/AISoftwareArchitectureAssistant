# Architecture report: spring-petclinic

Commit `1a87d2987d2c` · 54 code files, 12784 lines, 15 modules · languages: java 30, html 12, sql 7, scss 4, css 1

## Summary

The repository is a single Spring Boot monolith of 54 code files / 12784 lines (30 Java, 12 HTML, 7 SQL, 4 SCSS) organised as a classic MVC web application with feature packages owner/vet/system plus a shared model package [1][10]. Dependencies flow inward: owner→model (4 imports), vet→model (3), root→model (2), root→vet (1), and the graph reports 0 module-level and 0 file-level cycles [3][5]. Layer analysis assigns domain/presentation/infrastructure to only 37% of code files, with 0 violations against presentation → application → infrastructure → domain, but no application layer appears anywhere in the evidence [4]. Data access is Spring Data JPA behind three *Repository types (OwnerRepository, PetTypeRepository, VetRepository) plus per-vendor schema.sql for h2/mysql/postgres [9][10][6]. The domain model is anemic — BaseEntity/NamedEntity/Person expose only getters/setters and toString/isNew — and sits in a zone of pain (Ca=7, Ce=0, I=0.0, A=0.0, D=1.0) [6][13][14][15]. Change pressure concentrates in the owner feature: PetController (24 commits, complexity 20, score 1.0), Owner.java (21/15), OwnerController (24/12), VisitController (17/6) [8].

## Architectural patterns

| Pattern | Present | Confidence | Evidence | Rationale |
|---|---|---|---|---|
| layered | yes | high | [3] Module dependency graph (directory → directory, number of file imports); [4] Layers and layer violations; [10] Role naming conventions (files and type names) | Folder/naming assigns domain (model), presentation (owner/vet/system controllers) and infrastructure (resources/db/h2/mysql/postgres) to 37% of code files with 0 imports against the allowed direction [4]; the module graph shows all edges pointing inward to model [3]. |
| mvc | yes | high | [10] Role naming conventions (files and type names); [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence; [9] Dependencies (manifests) | Six *Controller types (OwnerController, PetController, VisitController, VetController) plus Thymeleaf templates grouped by view (templates/owners, pets, vets, fragments) and a model package [10][6]; spring-boot-starter-webmvc and -thymeleaf are declared [9]. |
| repository | yes | high | [10] Role naming conventions (files and type names); [9] Dependencies (manifests) | Three repository abstractions named *Repository (OwnerRepository, PetTypeRepository, VetRepository) sit behind spring-boot-starter-data-jpa [10][9]; the model package is their only dependency target [3]. |
| modular_monolith | yes | medium | [3] Module dependency graph (directory → directory, number of file imports); [2] Directory tree (code files, depth ≤ 3); [11] README.md | One deployable (single src/main tree, single Spring Boot run command) split into business modules owner/vet/system/model with explicit inter-module edges [3][2][11]; the slices are thin (owner 12 files/1142 lines, vet 6/310, system 5/206) [6]. |
| cqrs | no | – | [10] Role naming conventions (files and type names); [3] Module dependency graph (directory → directory, number of file imports) | No command/query handler or read-model package appears in the naming evidence (only Controller/Repository/Entity/Schema) and the module graph shows no separate query side [10][3]. |
| event_driven | no | – | [9] Dependencies (manifests); [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence | No event bus, pub/sub, queue or domain-event type is visible; the only cross-cutting infrastructure declared is caching (caffeine, javax.cache) and JPA persistence [9][6]. |
| hexagonal | no | – | [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence; [3] Module dependency graph (directory → directory, number of file imports) | No ports/adapters are visible: the domain package has 0 abstract types and Ca=7/Ce=0 (it is a concrete shared kernel, not an interface-owning core) [6]; dependencies run presentation→model rather than through inwards-facing ports [3]. |
| microservices | no | – | [11] README.md; [12] docker-compose.yml | One deployable Spring Boot app run with ./mvnw spring-boot:run and explicitly 'There is no Dockerfile in this project' [11]; docker-compose.yml contains only mysql and postgres sidecars, no application services [12]. |
| pipeline | no | – | [3] Module dependency graph (directory → directory, number of file imports); [10] Role naming conventions (files and type names) | No ETL steps, workflow graph or middleware chain appears; the module graph is a simple inward-pointing dependency tree and the only SQL is vendor schema files [3][10]. |
| service_layer | no | – | [8] Hotspots (churn × complexity); [10] Role naming conventions (files and type names) | No *Service type appears in the naming evidence or in the 300-commit hotspot list, where every touched Java file is a controller, entity, repository, validator or formatter [8][10]; business rules therefore live in the web layer. |

## Design problems

### 1. Shared-kernel 'model' package is a zone of pain with anemic entities (high, coupling)

- **Measured:** model: 4 files, 183 lines, Ca=7 Ce=0, I=0.0 A=0.0 D=1.0 (zone of pain); fan-in NamedEntity=4, Person=3, BaseEntity=2; incoming imports owner→model 4, vet→model 3, root→model 2
- **Impact:** Every feature module depends on the same concrete base classes that contain no behaviour (only getId/setId/isNew/getName/getFirstName/getLastName), so any change to identity or naming ripples into owner, vet and the root package while all business rules are pushed outwards into controllers.
- **Suggested refactoring:** Move Owner/Pet/Visit/Vet entities into their feature modules (owner/, vet/) and keep only genuinely shared value objects in model; add behaviour to the aggregates (e.g. Vet.getNrOfSpecialties already exists — extend with invariant checks) instead of leaving them as data holders.
- **Evidence:** [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence; [3] Module dependency graph (directory → directory, number of file imports); [13] src/main/java/org/springframework/samples/petclinic/model/NamedEntity.java; [14] src/main/java/org/springframework/samples/petclinic/model/Person.java; [15] src/main/java/org/springframework/samples/petclinic/model/BaseEntity.java

### 2. No application/service layer: business logic lives in the presentation layer (high, layering)

- **Measured:** 6 Controller types; allowed direction presentation → application → infrastructure → domain but no application layer exists in the evidence; validation/formatting (PetValidator, PetTypeFormatter) sits inside the owner presentation package
- **Impact:** Rules such as pet-type parsing and visit validation are only reachable through HTTP requests, cannot be unit-tested or reused, and every new use case must add controller code — which is exactly where change pressure lands.
- **Suggested refactoring:** Introduce an application layer (e.g. owner/application with OwnerService, PetService, VisitService) between the controllers and repositories; move PetValidator and PetTypeFormatter into it so controllers become thin adapters.
- **Evidence:** [4] Layers and layer violations; [10] Role naming conventions (files and type names); [8] Hotspots (churn × complexity)

### 3. Change hotspot concentration in the owner feature (medium, hotspot)

- **Measured:** PetController 24 commits / 254 lines changed / complexity 20 / score 1.0; Owner.java 21/243/15/0.656; OwnerController 24/158/12/0.6; VisitController 17/113/6/0.212 — the four top Java hotspots are all in owner/
- **Impact:** The most frequently modified files are also the most complex, so regressions and merge conflicts cluster in one package while the rest of the codebase stays cold.
- **Suggested refactoring:** Split PetController's create/update flows into a service (see above), extract form mapping out of the controller, and add characterisation tests around the Owner aggregate before refactoring.
- **Evidence:** [8] Hotspots (churn × complexity)

### 4. Unpinned and duplicated dependency declarations (medium, dependency)

- **Measured:** 22 unpinned prod dependencies listed, including repeated entries for spring-boot-starter-cache, -data-jpa, -thymeleaf, -validation, -webmvc, javax.cache:cache-api and jakarta.xml.bind:jakarta.xml.bind-api; 45 declared packages (26 prod / 12 test / 7 runtime)
- **Impact:** Builds are not reproducible and versions can drift between the Maven and Gradle wrappers that the README documents [11]; duplicated declarations make it unclear which entry is authoritative.
- **Suggested refactoring:** Pin everything through a single dependencyManagement/BOM (spring-boot-dependencies), deduplicate the repeated starter/cache-api/jaxb entries, and keep one source of truth for versions.
- **Evidence:** [9] Dependencies (manifests)

### 5. Triplicated vendor schema files (medium, other)

- **Measured:** 3 schema.sql files (db/h2/schema.sql, db/mysql/schema.sql, db/postgres/schema.sql; 3 files, 123 lines total) plus 3 compose database services
- **Impact:** Any model change must be replicated in three vendor dialects or the schemas drift silently from the JPA entities.
- **Suggested refactoring:** Adopt Flyway/Liquibase with one canonical migration stream (vendor-specific scripts only where truly required), or validate against JPA metadata (ddl-auto=validate) so schema changes are derived rather than hand-maintained.
- **Evidence:** [10] Role naming conventions (files and type names); [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence; [12] docker-compose.yml

### 6. Test coverage is thin relative to the highest-change files (medium, other)

- **Measured:** 20 test files vs 54 code files (37%); top hotspot PetController has complexity 20 and 24 commits; Owner.java complexity 15 with 21 commits
- **Impact:** The most volatile and most complex classes are the least likely to be protected by tests, which raises regression risk exactly where refactoring is planned.
- **Suggested refactoring:** Add characterization tests for PetController/OwnerController and unit tests for Owner/Pet invariants before extracting the service layer.
- **Evidence:** [1] Repository overview; [8] Hotspots (churn × complexity)

### 7. Layer model covers only 37% of the code and leaves generated assets unassigned (low, rule)

- **Measured:** Layer assignment by folder/file naming covers 37% of code files (domain 4, presentation 6, infrastructure 10); src/main/resources/static/resources/css/petclinic.css is 9542 lines and unassigned
- **Impact:** Architectural rules cannot be enforced for most of the codebase, and a 9542-line generated stylesheet sits in the source tree alongside hand-written SCSS (4 files, 392 lines).
- **Suggested refactoring:** Define explicit layers (domain/application/infrastructure/presentation) with ArchUnit tests over the declared packages, and move generated/minified CSS to a build output directory instead of src/main/resources/static.
- **Evidence:** [4] Layers and layer violations; [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence

### 8. Root bootstrap package is an unstable dependency hub (low, coupling)

- **Measured:** org.springframework.samples.petclinic: 3 files, 110 lines, Ca=0 Ce=3, I=1.0 D=0.0; outgoing imports model (2) and vet (1)
- **Impact:** The application entry-point package is maximally unstable and depends on two feature modules, so any feature change forces edits in the bootstrap package.
- **Suggested refactoring:** Keep only @SpringBootApplication plus configuration classes at the root; move PetClinicRuntimeHints and other infrastructure concerns into an infrastructure/config module.
- **Evidence:** [6] Module metrics (Martin): Ca/Ce = files outside importing in / imported out, I = instability, A = abstractness, D = distance from main sequence; [3] Module dependency graph (directory → directory, number of file imports)

## Diagrams

### System context (C4)

```mermaid
C4Context
title System context: Spring PetClinic
Person(visitor, "Clinic Visitor / Customer", "End user who browses the clinic website to find vets, owners, and pet services.")
Person(admin, "Clinic Administrator", "Operator who manages owners, pets, vets, and visits through the web UI.")
System(sys, "Spring PetClinic", "A Spring Boot web application for managing a veterinary clinic, built with Java 17+, Maven/Gradle, and supporting H2 de…")
System_Ext(h2_db, "H2 In-Memory Database", "Default in-memory database used at startup populated with seed data. Console exposed at /h2-console.")
System_Ext(mysql_db, "MySQL Database", "Optional persistent database backend mysql-connector-j dependency docker-compose service .")
System_Ext(postgres_db, "PostgreSQL Database", "Optional persistent database backend postgresql driver dependency docker-compose service .")
Rel(visitor, sys, "Browse clinic website")
Rel(admin, sys, "Manage clinic data")
Rel(sys, h2_db, "Persist and query clinic data default")
Rel(sys, mysql_db, "Persist and query clinic data optional profile")
Rel(sys, postgres_db, "Persist and query clinic data optional profile")
```

### Containers (C4)

```mermaid
C4Container
title Containers: Spring PetClinic
Person(visitor, "Clinic Visitor / Customer", "End user who browses the clinic website to find vets, owners, and pet services.")
Person(admin, "Clinic Administrator", "Operator who manages owners, pets, vets, and visits through the web UI.")
System_Boundary(sys_b, "Spring PetClinic") {
  Container(web_app, "Spring Boot Web Application", "Java 17+, Spring Boot spring-boot-starter-webmvc, spring-bo", "Monolithic web application serving HTML pages via Thymeleaf templates and REST endpoints. Contains controllers OwnerCon…")
}
System_Ext(h2_db, "H2 In-Memory Database", "Default in-memory database used at startup populated with seed data. Console exposed at /h2-console.")
System_Ext(mysql_db, "MySQL Database", "Optional persistent database backend mysql-connector-j dependency docker-compose service .")
System_Ext(postgres_db, "PostgreSQL Database", "Optional persistent database backend postgresql driver dependency docker-compose service .")
Rel(visitor, web_app, "Browse clinic website", "HTTPS/HTML")
Rel(admin, web_app, "Manage clinic data", "HTTPS/HTML")
Rel(web_app, h2_db, "Persist and query clinic data default", "JPA/H2 in-memory")
Rel(web_app, mysql_db, "Persist and query clinic data optional profile", "JPA/MySQL")
Rel(web_app, postgres_db, "Persist and query clinic data optional profile", "JPA/PostgreSQL")
```

### Components: Spring Boot Web Application (C4)

```mermaid
C4Component
title Components: Spring Boot Web Application
Container_Boundary(web_app_b, "Spring Boot Web Application") {
  Component(web_app_org_springframework_samples_petc, "org/springframework/samples/petclinic", "Java 17+, Spring Boot spring-boot-start…", "3 files, 110 lines")
  Component(web_app_org_springframework_samples_petc_2, "org/springframework/samples/petclinic/model", "Java 17+, Spring Boot spring-boot-start…", "4 files, 183 lines, domain layer")
  Component(web_app_org_springframework_samples_petc_3, "org/springframework/samples/petclinic/owner", "Java 17+, Spring Boot spring-boot-start…", "12 files, 1142 lines, presentation layer")
  Component(web_app_org_springframework_samples_petc_4, "org/springframework/samples/petclinic/system", "Java 17+, Spring Boot spring-boot-start…", "5 files, 206 lines, presentation layer")
  Component(web_app_org_springframework_samples_petc_5, "org/springframework/samples/petclinic/vet", "Java 17+, Spring Boot spring-boot-start…", "6 files, 310 lines, presentation layer")
}
Rel(web_app_org_springframework_samples_petc, web_app_org_springframework_samples_petc_2, "imports 2")
Rel(web_app_org_springframework_samples_petc, web_app_org_springframework_samples_petc_5, "imports 1")
Rel(web_app_org_springframework_samples_petc_3, web_app_org_springframework_samples_petc_2, "imports 4")
Rel(web_app_org_springframework_samples_petc_5, web_app_org_springframework_samples_petc_2, "imports 3")
```

### Module dependencies (red = cycle)

```mermaid
flowchart LR
  m_src_main_java_org_springframework_samp["src/main/java/org/springframework/samples/petclinic/model"]
  m_src_main_java_org_springframework_samp_2["src/main/java/org/springframework/samples/petclinic"]
  m_src_main_java_org_springframework_samp_3["src/main/java/org/springframework/samples/petclinic/owner"]
  m_src_main_java_org_springframework_samp_4["src/main/java/org/springframework/samples/petclinic/vet"]
  m_src_main_java_org_springframework_samp_5["src/main/java/org/springframework/samples/petclinic/system"]
  m_src_main_resources_db_h2["src/main/resources/db/h2"]
  m_src_main_resources_db_mysql["src/main/resources/db/mysql"]
  m_src_main_resources_db_postgres["src/main/resources/db/postgres"]
  m_src_main_resources_static_resources_cs["src/main/resources/static/resources/css"]
  m_src_main_resources_templates["src/main/resources/templates"]
  m_src_main_resources_templates_fragments["src/main/resources/templates/fragments"]
  m_src_main_resources_templates_owners["src/main/resources/templates/owners"]
  m_src_main_resources_templates_pets["src/main/resources/templates/pets"]
  m_src_main_resources_templates_vets["src/main/resources/templates/vets"]
  m_src_main_scss["src/main/scss"]
  m_src_main_java_org_springframework_samp_2 -->|2| m_src_main_java_org_springframework_samp
  m_src_main_java_org_springframework_samp_2 -->|1| m_src_main_java_org_springframework_samp_4
  m_src_main_java_org_springframework_samp_3 -->|4| m_src_main_java_org_springframework_samp
  m_src_main_java_org_springframework_samp_4 -->|3| m_src_main_java_org_springframework_samp
```

## Static facts

### Dependency cycles

_No module cycles._

File-level import cycles: 0.

### Module metrics

| Module | Files | Ca | Ce | I | A | D | Zone | Layer |
|---|---|---|---|---|---|---|---|---|
| src/main/java/org/springframework/samples/petclinic/model | 4 | 7 | 0 | 0.0 | 0.0 | 1.0 | pain | domain |
| src/main/java/org/springframework/samples/petclinic | 3 | 0 | 3 | 1.0 | 0.0 | 0.0 | – | – |
| src/main/java/org/springframework/samples/petclinic/owner | 12 | 0 | 3 | 1.0 | 0.182 | 0.182 | – | presentation |
| src/main/java/org/springframework/samples/petclinic/vet | 6 | 1 | 2 | 0.667 | 0.2 | 0.133 | – | presentation |
| src/main/java/org/springframework/samples/petclinic/system | 5 | 0 | 0 | – | 0.0 | – | – | presentation |
| src/main/resources/db/h2 | 2 | 0 | 0 | – | 0.0 | – | – | infrastructure |
| src/main/resources/db/mysql | 3 | 0 | 0 | – | 0.0 | – | – | infrastructure |
| src/main/resources/db/postgres | 2 | 0 | 0 | – | 0.0 | – | – | infrastructure |
| src/main/resources/static/resources/css | 1 | 0 | 0 | – | 0.0 | – | – | – |
| src/main/resources/templates | 2 | 0 | 0 | – | 0.0 | – | – | – |
| src/main/resources/templates/fragments | 3 | 0 | 0 | – | 0.0 | – | – | – |
| src/main/resources/templates/owners | 4 | 0 | 0 | – | 0.0 | – | – | – |
| src/main/resources/templates/pets | 2 | 0 | 0 | – | 0.0 | – | – | – |
| src/main/resources/templates/vets | 1 | 0 | 0 | – | 0.0 | – | – | – |
| src/main/scss | 4 | 0 | 0 | – | 0.0 | – | – | – |

### Layers

Coverage 37% of code files; 0 violation(s).

_None._

### God classes

_None._

### Long functions

_None._

### Hotspots (churn × complexity)

| File | Commits | Complexity | Score |
|---|---|---|---|
| src/main/java/org/springframework/samples/petclinic/owner/PetController.java | 24 | 20 | 1.0 |
| src/main/java/org/springframework/samples/petclinic/owner/Owner.java | 21 | 15 | 0.656 |
| src/main/java/org/springframework/samples/petclinic/owner/OwnerController.java | 24 | 12 | 0.6 |
| src/main/java/org/springframework/samples/petclinic/owner/VisitController.java | 17 | 6 | 0.212 |
| src/main/resources/static/resources/css/petclinic.css | 9 | 9 | 0.169 |
| src/main/resources/templates/vets/vetList.html | 6 | 13 | 0.163 |
| src/main/resources/templates/owners/ownersList.html | 6 | 12 | 0.15 |
| src/main/resources/templates/fragments/inputField.html | 6 | 7 | 0.087 |
| src/main/resources/templates/fragments/layout.html | 14 | 2 | 0.058 |
| src/main/java/org/springframework/samples/petclinic/owner/PetTypeFormatter.java | 6 | 4 | 0.05 |

_… and 5 more._

### Dependencies

45 declared packages.

- **Unpinned:** org.springframework.boot:spring-boot-starter-cache, org.springframework.boot:spring-boot-starter-data-jpa, org.springframework.boot:spring-boot-starter-thymeleaf, org.springframework.boot:spring-boot-starter-webmvc, org.springframework.boot:spring-boot-starter-validation, javax.cache:cache-api, jakarta.xml.bind:jakarta.xml.bind-api, org.springframework.boot:spring-boot-starter-actuator, org.webjars:webjars-locator-lite, com.github.ben-manes.caffeine:caffeine, com.h2database:h2, com.mysql:mysql-connector-j, org.postgresql:postgresql, org.springframework.boot:spring-boot-starter-actuator, org.springframework.boot:spring-boot-starter-cache, org.springframework.boot:spring-boot-starter-data-jpa, org.springframework.boot:spring-boot-starter-thymeleaf, org.springframework.boot:spring-boot-starter-validation, org.springframework.boot:spring-boot-starter-webmvc, javax.cache:cache-api

---
_Generated with 2 LLM call(s), 15227 tokens, in 107 s. Patterns and problems are the model's interpretation of the facts above; check the cited evidence._
