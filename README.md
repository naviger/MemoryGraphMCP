# MemoryGraphMCP

MemoryGraphMCP is a stateless Model Context Protocol server for secure long-term engineering memory stored in ArangoDB.

It exposes MCP resources, tools, and prompts for retrieval and code generation workflows while keeping all persistent state in ArangoDB.

## What it provides

- MCP resources for architecture, design language, security, and domain model guidance
- Search tools for lexical, semantic, hybrid, and graph-based retrieval
- Prompts for generating FastAPI services, React components, and ArangoDB repositories
- FastAPI hosting with MCP mounted at `/mcp`
- JWT bearer authentication for HTTP access
- A project-scoped architecture graph linking decisions, constraints, goals, tasks, source code, and tests
- A containerized React UI for project navigation, evidence review, search, and guidance publishing
- Local GitHub Actions import, read-only source control history, and an approval-driven CI fix workflow
- OpenTelemetry and structlog instrumentation hooks

## Architecture

The code follows Clean Architecture:

- MCP layer: request/response adapters and component registration
- Application layer: orchestration and use cases
- Domain layer: models, contracts, and policies
- Persistence layer: ArangoDB repository implementations

Business logic stays in services, not in MCP tool handlers.

## Development

The project targets Python 3.13+ and is designed to run with `uv`.

```bash
uv sync --extra dev
uv run pytest
uv run memorygraphmcp
```

## Configuration

Set environment variables with the `MGMCP_` prefix.

Common settings:

- `MGMCP_ARANGO_URL`
- `MGMCP_ARANGO_DATABASE`
- `MGMCP_ARANGO_USERNAME`
- `MGMCP_ARANGO_PASSWORD`
- `MGMCP_ARANGO_ROOT_PASSWORD`
- `MGMCP_JWT_SECRET_KEY`
- `MGMCP_JWT_PUBLIC_KEY`
- `MGMCP_OTEL_EXPORTER_OTLP_ENDPOINT`

If you prefer the existing local `.env` file, the settings loader also accepts the Arango variables already present there:

- `ARANGO_HOST`
- `ARANGO_DATABASE`
- `ARANGO_USERNAME`
- `ARANGO_PASSWORD`

## ArangoDB Enterprise UI setup

Create the storage objects in ArangoDB Enterprise UI before starting the server:

1. Open the database `architecture`.
2. Create a document collection named `memory_documents`.
3. Create an edge collection named `memory_edges`.
4. Create a document collection named `memory_vectors` for vector payloads and embeddings.
5. Create an ArangoSearch view named `memory_search` and link it to `memory_documents`.
6. Create a second ArangoSearch view named `memory_vectors_view` if you want a separate vector-friendly search surface.
7. In the document collection, add the fields you plan to search and traverse, including `title`, `content`, `kind`, `tags`, `source`, and any embedding/vector fields your ingestion pipeline writes.
8. In the edge collection, ensure each edge document has `_from`, `_to`, and `relation` so graph traversal tools can follow relationships.

If your deployment uses a separate security model, keep the `architect` user limited to the `architecture` database and grant only the collection and view permissions required by the server.

## Deployment

A Dockerfile is included for containerized deployment. The mounted FastAPI app serves the MCP server at `/mcp` and a health endpoint at `/healthz`.

## MCP resources

- `memory://architecture`
- `memory://design-language`
- `memory://security`
- `memory://domain-model`

## MCP tools

- `search_memory`
- `search_architecture`
- `search_adrs`
- `search_design_language`
- `search_domain_concepts`
- `semantic_search`
- `hybrid_search`
- `find_related_entities`

## MCP prompts

- `generate_fastapi_service`
- `generate_react_component`
- `generate_arangodb_repository`


## Architecture graph and project guidance

Projects and source repositories are separate nodes. A project can span multiple
repositories. The Python AST indexer records files, modules, classes, functions,
methods, service and repository classes, FastAPI routes, and tests. It infers
code relationships where supported by the source. Use explicit relationships such
as `implements` and `validated_by` to connect decisions to their implementation
and test evidence. Edges record direction, source, confidence, and timestamps.
See the [architecture metamodel](docs/architecture-metamodel.md) and run
`python -m scripts.index_architecture --help` for indexing options.

The source Repository key is the identity of an index. Its display name can
change while indexed symbols and their graph links keep their keys. To index an
exact Git tree, pass the existing repository key and a commit ref. Add the
GitHub slug for commit-addressed source and line links.

```sh
python -m scripts.index_architecture /path/to/checkout \
  --repository "Repository display name" --repository-key REPOSITORY_KEY \
  --commit HEAD --github-repository owner/repo
```

Commit capture also pins indexed evidence to the captured SHA. Entity details
show the indexed source revision and can show an earlier cited revision retained
on a manually recorded relationship. Ask the Graph labels code and test links as
current graph evidence even when the question has an as-of date. An as-of query
uses dated ADRs and does not reconstruct historical graph topology. Older
unversioned indexes acquire provenance when refreshed from a commit.


Use `add_observation` to attach a sourced, timestamped summary and confidence score
to graph entities. Use `save_architectural_constraint` to record a rule, its scope,
authority, enforcement status, governed entities, and validating tests.
Use `save_project_goal(goal)` with a goal key, name, and `project_key`. Add
status, success criteria, and supporting `adr_keys`, `service_keys`, or
`task_keys` as needed. Supply graph entity keys for these links. Updating an
existing goal replaces its managed links and preserves separately cited links.

Use `add_conversation_summary(conversation)` with a summary of up to 4,000
characters, an optional source reference, and graph keys for decisions, risks,
and tasks that surfaced in the conversation. Provide a stable key when the
client may retry. The server records the timestamp and, when authentication is
enabled, the writer. The conversation links record where outcomes surfaced.
The ADR record carries the decision's acceptance status.

Reviewers with project write access can resolve inferred relationships from
**Project → Review → Suggested relationships**. Repeated suggestions for
the same relationship appear once. Accept confirms the suggestion, reject
records the decision, and replace confirms the corrected relationship. Each
decision records the reviewer, time, rationale, and cited suggestion. See
**Recent suggestion decisions** for the audit trail.

For a paired comparison of repository-only and MemoryGraphMCP-assisted work,
see the [small retrieval and delivery pilot](docs/pilot/README.md).

## Semantic Retrieval

Semantic search is server-driven. Clients can still pass embeddings, but they no longer need to.

Supported embedding modes:

- `ollama`: calls an Ollama endpoint at `MGMCP_EMBEDDING_BASE_URL`
- `deterministic`: local fallback provider for offline or failure cases

If `MGMCP_EMBEDDING_STRICT_MODE=false`, the server falls back to deterministic embeddings when the primary provider fails and logs the fallback explicitly.

Server-generated queries compare vectors from the same provider, model, version, and dimension. Retrieval uses lexical search when no compatible vectors are available. Clients supplying their own vectors are responsible for matching the corpus's embedding model.

Re-embed an existing corpus after changing provider, model, version, or dimension, or to add model metadata to legacy embeddings:

```bash
python -m scripts.reembed_memory --documents --vectors
```

Validate that semantic mode is active by checking the startup logs for `embedding_provider_selected` and by running `semantic_search` without supplying an embedding array.

## Migration Guide

To enable semantic mode on an existing deployment:

1. Set `MGMCP_EMBEDDING_PROVIDER=ollama` or leave the deterministic fallback as the default.
2. Set `MGMCP_EMBEDDING_MODEL`, `MGMCP_EMBEDDING_DIMENSION`, and `MGMCP_EMBEDDING_BASE_URL`.
3. Run `python -m scripts.reembed_memory --documents --vectors`.
4. Call `semantic_search` or `hybrid_search` without an embedding array and confirm the returned metadata includes `retrieval_mode`, `embedding_provider_used`, and `fallback_used`.

## Architectural decision records

An ADR has a unique key, a title, a status, a decision, a rationale, consequences, and an ISO date (`YYYY-MM-DD`). The statuses are `proposed`, `accepted`, `superseded`, and `rejected`.

- Use `create_adr(record, project_key)` to store and link an ADR in a project
  you can write. The status defaults to `proposed`. Use the returned
  `architecture_entity_key` in the implementing commit's
  `implemented_adr_keys` when closing the task.
- Use `set_adr_status(key, status)` to accept or reject a proposed ADR.
- Use `supersede_adr(source_key, target_key)` to replace an accepted ADR with another accepted ADR. The operation creates a directed `superseded_by` edge and marks the original `superseded` in the same transaction. Retrying the same link is safe.
- Use `get_adr(key)` to read a structured record, `search_adrs(query)` to search ADRs, or `find_related_entities(entity_id)` with the original ADR's returned `id` to follow its replacement.

With authentication enabled, ADR writes require a `writer` or `admin` role in the token's top-level `roles` list or Keycloak's `realm_access.roles` list. Existing free-text memories tagged with `kind: adr` remain available through `search_adrs`.

## Temporal memory

Memory documents and structured ADRs accept four optional fields:

| Field | Meaning |
| --- | --- |
| `effective_date` | First day the record applies, inclusive |
| `expiration_date` | First day the record stops applying, exclusive |
| `last_validated` | Most recent day the claim was checked against evidence |
| `confidence` | Confidence in the claim on a scale from 0 to 1 |

Dates use `YYYY-MM-DD`. Missing bounds are open, and missing validation or confidence indicates unknown. An expiration date must be later than the effective date.

Use `as_of` on lexical, semantic, or hybrid search to find records that applied on a particular day. For example, an agent answering “What is the current authentication strategy?” can call `search_adrs` with `query: "authentication"` and `as_of` set to today's date. Dated searches include undated legacy records. They exclude structured proposals and rejections. A superseded ADR can appear in historical results when it has an expiration date. When an accepted replacement has an explicit effective date, supersession uses that date to close the original ADR's window unless it already ends earlier.

Omitting `as_of` searches across the corpus, including expired records. Validation date and confidence are returned as evidence signals and do not affect eligibility or ranking.

### Revalidation

Call `revalidate_memory(key, evidence, confidence=None)` with one or more citations, such as a source URL or a commit and file reference. The tool requires a verified `writer` or `admin` token. It records the token's subject, the server's UTC timestamp, and the citations in the record's validation history. It also sets `last_validated` and `next_review_due`. Include `confidence` (0–1) when the cited evidence warrants a new score. The history records both `previous_confidence` and `new_confidence`. Omitting the score keeps the existing confidence, and scores remain unknown if none has been recorded.

Tag an ADR with `security` for a 30-day review interval. Other records use 90 days. New ADRs have an initial review deadline based on their last validation date, when supplied, or their decision date. Existing records get a deadline when revalidated. Review deadlines are independent of the effective date and expiration date. Revalidation preserves both dates and the ADR status.

### ADR conflict detection

Set `conflict_scope` on new ADRs, or use `set_adr_conflict_scope` to label an existing structured ADR. Provide a shared decision topic and at least one scope label. For example:

```json
{
  "topic": "authentication strategy",
  "system": "customer api",
  "environment": "production"
}
```

Call `find_adr_conflicts(key, as_of)` on a retrieved ADR. It reports potentially conflicting decisions within the same topic and namespace. Records must share a system or environment label. If both records specify a system or environment, different values for that field make their scopes disjoint. Labels ignore case and surrounding whitespace.

Decisions must overlap in time. An expiration date is exclusive, so a replacement that starts when its predecessor expires does not conflict with it. Omitting `as_of` checks historical and current overlaps. Missing date bounds remain open. Only accepted ADRs and superseded ADRs with a recorded end date participate.

Each result includes both ADRs, the overlap dates, their original source references when available, and their revalidation history with evidence citations. Different decision text flags a **potential** conflict. The agent should use the decisions and citations to determine whether their implications differ.

Creating an accepted ADR or accepting a proposal checks its entire validity window in the same transaction. Both tools return a `conflict_check` report with up to 20 pairs. Each pair includes both ADRs, the overlap dates, and their citations. Acceptance proceeds so the writer can decide how to resolve the findings. A report with `missing_scope` means the ADR needs scope labels before it can be compared. If `has_more` is true, use `find_adr_conflicts` with a larger limit.

### Listing unresolved ADR conflicts

Use `list_adr_conflicts` to review the entire corpus without starting from an ADR key. Optional `system` and `environment` filters match the pair's scope labels, ignoring case and surrounding whitespace. Combine them to narrow the list. Use `as_of` (`YYYY-MM-DD`) for conflicts that overlap on that date, or omit it to include historical and future overlaps.

Each unresolved pair appears once, with both records, their overlap dates, and citations from both records' validation histories. Results are ordered by most recent overlap start, then by ADR key. Use `limit` (default 20, maximum 100) and `offset` to page through the results.

### Resolving ADR conflicts

A writer or admin can call `resolve_adr_conflict(source_key, target_key, action, rationale)` on a flagged pair. Use `supersede` when the target ADR replaces the source. The resolution and the supersession edge are committed together, and an explicit replacement effective date closes the source's validity window under the normal supersession rules. Use `coexist` to keep both ADRs and document why their decisions can apply together.

The receipt contains both keys, the original overlap, the action, the rationale, the verified resolver's identity, and the server's UTC timestamp. Resolved pairs no longer appear in automatic or manual conflict reports. Use `get_adr_conflict_resolution` with the two keys in either order to retrieve the receipt. Retrying the same resolution returns the original receipt.

### Reviewing resolved ADR conflicts

Use `list_resolved_adr_conflicts` with optional `system`, `environment`, `as_of`, `limit`, and `offset`. Here `as_of` filters the original overlap, including the first day and excluding the end date. Each result shows both ADRs, the original overlap, the resolution action, who resolved it, when, and the rationale. Results use the same overlap-first ordering as the unresolved list.

New resolutions retain the scope labels as recorded at resolution time. Earlier resolutions use the current ADR scope labels for filtering.

### Review queue

Call `get_review_queue` for two lists: `overdue_validations` and `unresolved_adr_conflicts`. Overdue validations include applicable records with a scheduled review date earlier than the review date. They show the deadline, last validation and cited evidence when available. Conflict results include both ADRs, their overlap, and cited evidence for both records.

By default, the queue uses the current UTC date for overdue reviews and includes unresolved conflicts across all overlap dates. Pass `as_of` to evaluate due dates and limit conflicts to that date. Use `limit` for each section, and `validation_offset` and `conflict_offset` to page them independently. Writers can act on entries with `revalidate_memory` or `resolve_adr_conflict`.

### Review web client

Project Overview provides a task-first workspace with state filters, Goals, Risks, and Constraints.
See [recoverable capture and task execution](docs/recoverable-capture-and-task-execution.md) for lag,
replay, backfill, local drafting, and agent setup.

The React client is packaged in the `review-ui` container. Docker Compose starts it with the stack. Set `MGMCP_REVIEW_PORT` to change the host port. [Open the local review UI](http://127.0.0.1:3200).

For an existing stack, run `docker compose up -d --build memorygraphmcp review-ui` to create the UI service and load changes. The `docker compose restart` command restarts containers that already exist.

For the regular local stack, run `python scripts/local_deploy.py status` to compare
local HEAD, GitHub main, and the revision labels on the running API and UI.
From a clean local `main` at the current remote tip, run
`python scripts/local_deploy.py deploy`. It builds only tracked source from that
commit, replaces the API and UI, and restores the previous Compose configuration
and images if verification fails. The command uses the existing local deployment
Compose JSON and accepts `--compose-file` for a different location. It retains the
existing database, network, mounts, and authentication settings.


The validation queue and record details group the stored content confidence,
review status, and citations. Validity dates are shown separately. A review
becomes overdue after its due date. An expired record can still have a current
validation. Open the full record for its confidence history. The detail view also shows linked ADRs, services, source files, and tests. Architecture links come from the graph, so an existing ADR needs a graph entry and explicit links to show its related code and tests. Supersession links from the ADR lifecycle appear directly.

Sign in through OIDC or connect with a bearer token accepted by the configured
issuer and audience. Readers can inspect the queue and its evidence. Writers
and admins can cite evidence and optionally update confidence during
revalidation, or resolve an ADR conflict with a rationale. The container
serves the UI and proxies the review API on the same origin.

- **Home** lists projects with CI health, created and last edited dates, open
  tasks, proposed ADRs, overdue reviews, unresolved conflicts, and the last
  successful code index. Counts open the relevant project tab. When project
  dates are missing, the table uses the earliest and latest known records.
- **Projects** uses the project from the header throughout the UI. Overview
  shows counts and open work. The Code tab groups classes and top-level
  functions by repository and file, with methods under their class. Searchable
  functions and methods appear under their containing file. The inspector
  previews decisions, code, and search results, links to full records, and
  opens Graph centered on the selected item via **Explore relationships**.
  Returning from a record restores search filters, expanded files, and selection.
- **Graph** centers the view on a selected node. Filter by node type or
  collapsible category and adjust the hop count from its default of four up
  to ten. Selecting a node or edge opens a right-hand panel. Edge details include
  direction, source, confidence, and both connected nodes.
- **Search Memory** supports semantic and hybrid retrieval with project, as-of
  date, and document type filters. Results show excerpts, sources, validity
  dates, and record links. Open **Advanced options** for search mode and
  embedding diagnostics.
- **Record details** show citations, validity dates, validation and confidence
  history, and linked architecture entities. **Embedding diagnostics** shows
  provider, model, version, dimensions, and compatibility with the active
  search profile. Open **Similar records** on an eligible record or graph node
  to load semantic matches on demand.
- **Help** is at the bottom of the sidebar. It explains the main views,
  guidance publishing, and the graph metamodel, including the supported node
  types and forward and inverse relationships.

For UI development, run `npm ci` and `npm run dev` in `review-ui/` while MemoryGraphMCP is running. Vite proxies the review API to `http://127.0.0.1:3100` by default. Set `REVIEW_API_URL` if the API uses a different address.

**Ask the Graph** accepts a plain-language question and an optional as-of date. It answers project and repository counts from the corresponding graph node types. For questions about engineering decisions, it synthesizes a direct answer from matching decisions and notes, groups corroborating citations per claim, and can explain a decision using its stored rationale. Citations open the underlying detail pages. It shows unresolved ADR conflicts and gaps such as missing effective dates or dated validation evidence. Code and test links come from the current graph and carry a note about their historical coverage. The view uses stored evidence and does not require a generative model or a new provider.

### Browser sign-in and local Keycloak

MemoryGraphMCP supports OpenID Connect Authorization Code Flow with S256 PKCE. The review UI uses an HTTP-only session cookie. MCP clients continue using API-audience bearer access tokens. The application verifies the token issuer, audience, signature, and expiration. Readers browse and search, writers can make review changes, and admins inherit writer access. Role assignment is managed at the identity provider.

For local testing, copy `.env.example` to `.env`, set `ARANGO_ROOT_PASSWORD`, and set three distinct passwords before starting Keycloak for the first time:

- `MGMCP_LOCAL_READER_PASSWORD` for `mgmcp-reader`
- `MGMCP_LOCAL_WRITER_PASSWORD` for `mgmcp-writer`
- `MGMCP_LOCAL_ADMIN_PASSWORD` for `mgmcp-admin`

Start the local profile:

```sh
docker compose -f docker-compose.yml -f docker-compose.local-auth.yml \
  --profile local-auth up -d --build
```

Open `http://127.0.0.1:3200` and select **Sign in**. Keycloak listens on `127.0.0.1:8180` by default. Its local realm is imported on first startup and persisted in the Keycloak volume. The local realm uses a public PKCE client and the distinct `memorygraphmcp-api` access-token audience. Use the same Compose files on subsequent restarts to retain the local authentication settings.

For persistent browser sessions, set `MGMCP_OIDC_BROWSER_SESSION_DB=/var/lib/memorygraphmcp/sessions/browser.sqlite` and supply a stable Fernet key as `MGMCP_OIDC_BROWSER_SESSION_KEY`. The Compose session volume preserves encrypted sessions across API container restarts. Keep the key in private deployment configuration and reuse it on restart. Rotating the key invalidates existing stored sessions. API replicas on one host can share the same writable session directory on a
local filesystem that supports SQLite and advisory file locks. Use the same
database filename, encryption key, issuer, client ID, and UI origin on each
replica. Route the login start and callback to the same replica because
pending login flows are held in memory.


The `mgmcp-admin` account has the application admin role. Keycloak's administration console signs in to the separate `master` realm. Set `MGMCP_LOCAL_KEYCLOAK_ADMIN_USERNAME` and `MGMCP_LOCAL_KEYCLOAK_ADMIN_PASSWORD` before first startup to bootstrap a temporary Keycloak administrator. For an existing local database, use the same Compose configuration and stop Keycloak before recovery:

```sh
docker compose --profile local-auth stop keycloak
docker compose --profile local-auth run --rm --no-deps \
  --entrypoint /opt/keycloak/bin/kc.sh keycloak bootstrap-admin user \
  --username mgmcp-keycloak-admin --password:env KC_BOOTSTRAP_ADMIN_PASSWORD \
  --no-prompt --db=dev-file
docker compose --profile local-auth up -d --no-deps keycloak
```

Use the temporary account at `http://127.0.0.1:8180/admin/`. Keycloak marks bootstrap users as temporary. Once a permanent administrator is available, remove the bootstrap account.

For a shared deployment, run the base Compose file with authentication enabled and configure these provider settings:

| Setting | Purpose |
| --- | --- |
| `MGMCP_OIDC_ISSUER` | Exact OIDC issuer |
| `MGMCP_OIDC_JWKS_URI` | Provider signing keys URL |
| `MGMCP_OIDC_AUDIENCE` | Audience of the JWT access token for this API |
| `MGMCP_OIDC_BROWSER_ORIGIN` | Public HTTPS origin of the review UI |
| `MGMCP_OIDC_BROWSER_CLIENT_ID` | OIDC browser client |
| `MGMCP_OIDC_BROWSER_CLIENT_SECRET` | Secret for a confidential client, if applicable |
| `MGMCP_OIDC_BROWSER_SESSION_DB` | Optional path to a private SQLite session file on a persistent volume |
| `MGMCP_OIDC_BROWSER_SESSION_KEY` | Stable Fernet encryption key for the browser session file |
| `MGMCP_OIDC_BROWSER_TOKEN_AUTH` | `client_secret_basic` or `client_secret_post` |
| `MGMCP_OIDC_BROWSER_SCOPES` | Additional access-token scopes, when required |
| `MGMCP_OIDC_BROWSER_AUDIENCE` | Optional audience parameter for providers that require one |
| `MGMCP_OIDC_ROLE_CLAIM` | Top-level access-token claim containing application role names, default `roles` |

Register `<UI origin>/api/auth/callback` and `<UI origin>/` as the exact login and logout redirect URIs. The provider must issue RS256-signed JWTs. Keycloak's realm roles are also supported. If the provider advertises an end-session endpoint, sign-out ends both the local session and the provider session. Without persistent session storage, run one API worker for browser sign-in. Sessions expire according to the configured idle and absolute limits and the provider token lifetime.

### Direct API access with a key

An optional deployment-managed key authenticates direct MCP and review API requests alongside
Keycloak. Generate an independent random key and its SHA-256 digest from a private terminal.

```sh
python3 -c 'import hashlib, secrets; key = "mgmcp_" + secrets.token_urlsafe(32); print(key); print("MGMCP_API_KEY_SHA256=" + hashlib.sha256(key.encode()).hexdigest())'
```

Store the key in the client's secret store and set `MGMCP_API_KEY_SHA256` in the API deployment
environment. Set `MGMCP_API_KEY_ROLE=writer` to allow operations available to a Keycloak
writer. The default role is `reader`. When project authorization is enabled, set
`MGMCP_API_KEY_PROJECTS` to a JSON array of project keys. For example, to grant write
access to Sextant, use its project key from its Project Overview URL.

```dotenv
MGMCP_API_KEY_SHA256=<generated digest>
MGMCP_API_KEY_ROLE=writer
MGMCP_API_KEY_PROJECTS=["<sextant-project-key>"]
```

With project authorization disabled, the key has corpus-wide access at its configured role.

Rebuild and recreate only the API container with the Compose files and project name used to
start the stack. For the standard local Keycloak profile, run this from the updated deployment
checkout with its existing `.env`.

```sh
docker compose -f docker-compose.yml -f docker-compose.local-auth.yml \
  --profile local-auth up -d --build --no-deps memorygraphmcp
```

Send the original key as `Authorization: Bearer <key>`. For Codex, supply the key as
`MGMCP_ACCESS_TOKEN` in the environment of the Codex process and start a fresh session.

```toml
[mcp_servers.memorygraphmcp]
url = "http://127.0.0.1:3100/mcp"
bearer_token_env_var = "MGMCP_ACCESS_TOKEN"
```

The key remains valid until you replace or clear its digest and recreate the API container.
Use HTTPS for non-loopback connections. Keycloak continues to handle browser sessions and
OIDC bearer tokens.

### CI test runs

The project **Testing** tab opens the latest imported GitHub Actions attempt by default. Use **Run history** to open an earlier attempt and see its commit, completion time, totals, and failures. **Load older runs** pages through imported history. **Last passing run** shows when the most recent successful attempt finished and links to that attempt, including when the latest run failed. **Recurring failures** groups by test name and source file across the most recent 20 imported attempts. Open a group to inspect the attempts that reported it. Failed tests use their repository-relative JUnit file path to find the indexed test suite and its current ADR and constraint validation links. CI publishes test names, paths, and exception types when available. Open the linked GitHub Actions attempt for full logs.

The workflow runs pytest on pushes and pull requests. Default-branch pushes upload a bounded JSON summary as a GitHub Actions artifact, including when pytest fails. To enable local import, set `MGMCP_CI_GITHUB_REPOSITORY` to `owner/repo` and set `MGMCP_CI_PROJECT_KEY` and `MGMCP_CI_REPOSITORY_KEY` to the existing project and linked source repository. The API polls GitHub from inside the local deployment. Set `MGMCP_CI_GITHUB_BRANCH` if the default branch is different from `main`. For private repositories, set `MGMCP_CI_GITHUB_READ_TOKEN` locally to a credential with Actions read access. GitHub needs no inbound access to the API. The importer retries missing artifacts within its ten-run window and skips attempts already stored.

In the Testing tab, authenticated users can choose **Suggest fix** on an imported GitHub failure when local inference is configured. Set `MGMCP_TEST_FIX_OLLAMA_URL` to the Ollama URL reachable by the API container and install `qwen3-coder:30b` on that Ollama instance. Override the model with `MGMCP_TEST_FIX_OLLAMA_MODEL` if needed. The application supplies the failure summary, source from the tested commit, and linked ADR or constraint evidence. Each suggestion includes a likely cause, proposed edit, and verification step. The feature leaves the source tree and CI untouched.

Testing also shows the recorded build outcome and warning count for each attempt. Expand a warning to see its diagnostic and request a fix suggestion. The CI workflow builds and installs the Python package, and builds the frontend when the checked-out commit includes its package lockfile. Older artifacts can have unrecorded build and warning fields.

Project **CI health** uses the latest imported attempt. A build or test failure is red, a completed passing build and test run with warnings is yellow, and a completed passing run with zero warnings is green. Missing or incomplete evidence is unknown. Home and the project page show whether the latest imported result tested the configured GitHub branch head. A different commit is stale and turns a non-failing health result yellow; an existing failure remains red.


After **Suggest fix** returns, signed-in users can choose **Draft this fix** when the local worker is configured. Applying a verified patch requires writer or admin access. The reviewed suggestion is passed to the local model as evidence. It drafts a bounded edit to a Python test or `pyproject.toml` in a detached worktree at the CI commit. It runs a focused pytest check or the Python package build before and after the edit in a network-disabled Docker container. Draft results include the diff and both check outputs. Testing saves the issue, suggestion, draft, and verification results. After pre-verification, **Apply to fix branch** requires explicit writer or admin approval. The local worker applies the reviewed diff to the configured remote target branch in isolation, runs the check, and saves the passing commit on a local branch such as `fix/test-verify-hs256-token-a1b2c3d4e5f6`. The active checkout stays untouched. A second approval sends the exact verified commit to GitHub and opens a pull request. **Merge pull request** requires a third approval and submits the exact PR head SHA to GitHub. GitHub closes the pull request when the merge succeeds. **Verify merged fix** checks for an imported passing run on the exact merge commit and advances when it arrives. **Delete branch** asks for approval to delete the remote fix branch with a lease on the approved SHA. Warning fixes require complete warning evidence and absence of the original warning. Frontend checks require a separate verification environment.

To enable drafting on a local checkout, build the check image with `docker build -f Dockerfile.draft-check -t memorygraphmcp-draft-check:local .`. In the ignored `.env`, set `MGMCP_DRAFT_REMOTE` to the trusted Git repository URL, `MGMCP_DRAFT_WORKER_TOKEN` to a generated secret, and `MGMCP_DRAFT_WORKER_URL` to the worker's address as seen by the API container (for Docker Desktop on macOS, `http://host.docker.internal:3211`). Run `sh scripts/start_draft_worker.sh` from a local terminal and recreate the API container. The worker listens on host loopback.


To enable **Publish pull request**, set `MGMCP_CI_GITHUB_PUBLISH_TOKEN` in the
ignored local `.env` and restart both the API container and the local worker.
Use a repository-scoped GitHub credential with Contents and Pull requests
write permissions. Set `MGMCP_DRAFT_REMOTE` to the HTTPS GitHub URL for
`MGMCP_CI_GITHUB_REPOSITORY`. The CI importer and PR status reader continue to
use `MGMCP_CI_GITHUB_READ_TOKEN`. For private repositories, give that token
Actions, Contents, and Pull requests read access. Use a protected target branch with required
pull requests, approvals and CI status checks. Allow squash merges, and keep the publishing credential subject to the target branch rules. Each saved CI patch gets its own fix branch. A single patch can address related symptoms that share a root cause.

### Project Source Control

The Source Control tab follows the project selected in the header and shows recent GitHub pull requests and default-branch commits for
the project's linked source repositories. CI links use the exact commit from
locally imported runs. Branch cleanup uses the saved Testing record. The existing
CI repository is available automatically. To enable more repositories, set
`MGMCP_GITHUB_CHANGE_REPOSITORIES` to comma-separated
`graph-repository-key=owner/name` pairs in the local environment. The existing
GitHub read credential needs Pull requests and Contents read access for any
private repositories included in the view.


### Connect a project to agent tools

Enrollment, GitHub source access, task writes, and change review are separate.

- **Project enrollment.** An application administrator creates a Project and a source
  Repository with `put_architecture_entity`, then connects them with
  `link_architecture_entities` using `has_project_member` from the Project to the
  Repository. In a project-scoped deployment, readers and writers discover only their
  granted projects through `search_architecture_entities` with `entity_type: Project`.
  Administrators can discover and provision projects across the deployment. Grant
  users access only to the projects they need.
- **Pinned GitHub source.** Ask the deployment administrator to add
  `graph-repository-key=owner/repo` to `MGMCP_GITHUB_CHANGE_REPOSITORIES` in the
  local Compose environment and redeploy the API. For a private repository, the
  credential configured in `MGMCP_CI_GITHUB_READ_TOKEN` needs access to that
  specific repository with Contents read permission. A successful repository metadata
  lookup alone does not establish Contents access. Use `search_commit_source` with
  the Project key, linked Repository key, full published commit SHA and path.
  The errors `github_source_unbound`, `github_source_inaccessible` and
  `github_revision_unknown` identify different setup or revision problems.
- **Native tasks through MCP.** Use `list_project_tasks` with the project key and
  optional state and owner filters. Supply the returned `next_after` as `after`
  to continue. Use `get_project_task` for a task's current version, criteria,
  goal, dependency links and completion evidence. Use `create_project_task`
  with a project-local idempotency key. Retry with the original arguments
  to obtain the same task. Use `update_project_task` with the version from
  the last read and just the fields to change. Owner and priority are
  tracker-owned. Use `complete_project_task` to capture the outcome and checks.
- **Codex tool discovery.** After an MCP server upgrade, open a fresh Codex
  session if an existing session still offers only the previous tool list.
  A fresh connection should discover `list_project_tasks`,
  `get_project_task`, `create_project_task`, `update_project_task`, and
  `complete_project_task`. Compare against authenticated `tools/list` on the
  configured endpoint if discovery is still incomplete. Seeing a write tool
  in the catalog does not grant a write role or access to the selected project.
- **Workspace tasks.** The signed-in workspace and MCP use the same tasks.
  Project writers can edit open and in-progress tasks without an active
  execution. Use the native update tool to start, return to open, cancel, or
  reopen a cancelled task. Completed tasks are read-only. Tracker event
  ingestion has a separate producer identity.
- **Project membership.** Use `trace_architecture` with the Project key, depth 1,
  and `entity_types: ["Observation"]` or `["Task"]` to find records directly
  linked to that project even when their titles omit its name. Trace returns up
  to 100 paths and has no continuation cursor. For a full task list with states,
  use `GET /api/review/projects/{project_key}/workspace`. An empty trace for a
  visible project means no paths matched the filters. Missing access returns a denial.
- **Change review.** `review_change` stores a finding and requires project write
  access. Pass the Project key and any linked Goal keys alongside the diff.
  With no applicable constraints, the finding reports that none were identified.
  A successful observation write establishes only that the caller could write that
  observation.


### Project tracker events

To enable tracker event ingestion, set `MGMCP_GRAPH_EVENT_PRODUCER_SUBJECT` to the
verified token subject of the tracker writer and `MGMCP_GRAPH_EVENT_PROJECT_KEY`
to the key of its existing Project. Both settings require authentication.
The configured producer can submit `task.upserted` and `task.completed` using
`ingest_graph_event` and retrieve receipts with `get_graph_event`.

Each event includes `project_key`, `task_key`, `event_id`, and a timezone-aware
`occurred_at`. An upsert includes `name` and may include `description`,
`status`, `owner`, and `priority`. Send owner and priority as tracker display
labels. Omit either field to preserve its current value or send `null` to clear it.
Project Overview displays both fields as read-only tracker data.
New tasks, their ownership links, and receipts are written together.
Existing tasks must link directly and exclusively to that project through a
`defines`, `related_to`, or `references` edge. Replaying the same payload returns
its original receipt. Reusing its ID with a different payload is rejected.
Events at or before the last applied time are recorded without changing the task.

Configure GitHub Issues with a project-keyed `MGMCP_GITHUB_ISSUE_TRACKERS` JSON object.
For example, `{"project-key":{"repository":"owner/repo","task_map":{"123":"existing-task-key"}}}`
tracks issue 123 in that repository for the specified project task. Each tracker supports private
`read_token` and `write_token` settings. Without a read token, a project tracker polls
a public repository anonymously. Set the write token
only for projects where users should be able to create issues from task rows.

The existing `MGMCP_GITHUB_ISSUE_TRACKER_REPOSITORY`, `MGMCP_GITHUB_ISSUE_TASK_MAP`, and
`MGMCP_GITHUB_ISSUE_TRACKER_WRITE_TOKEN` settings continue to apply to the legacy tracker project.
The legacy tracker continues to use `MGMCP_CI_GITHUB_READ_TOKEN` for reads. Use at most one
configuration for a project. Persisted issue links are scoped by project and repository
and are picked up by the corresponding worker after restart.

The poller copies assignees and a single `priority:` label such as `priority:P1` to explicit task links.
Multiple priority labels are flagged and leave priority alone. Removing the assignees or priority label
clears the corresponding task field. Polling runs every five minutes by default
(`MGMCP_GITHUB_ISSUE_TRACKER_INTERVAL`). Project Overview reports each project's tracker status and
lets project writers link existing issues or create issues when that tracker has a write token.

Project Overview shows tracker configuration status and the last ten receipts
in processing order. It links to tasks still associated with the project and
labels stale events. Readers can inspect activity through the Review UI.


### Global and Project Guidance

`AGENTS.md` is the entry point for coding agents. It directs them to call
`get_project_guidance(project_key)` before starting architecture work or
recorded follow-ups. Find the project key using `search_architecture_entities`.

| Editor | Scope | Who can draft | Who can publish |
| --- | --- | --- | --- |
| Sidebar **Global Guidance** | All projects in this deployment | Admin | Admin |
| **Projects → Guidance** | Selected project | Writer or admin | Admin |

Save a draft, then choose **Approve and publish** and confirm the saved revision.
Each publication records the author, approving admin, timestamps, and version.
The editors show the current publication and earlier versions.

The read-only MCP tool returns the two published scopes separately.
`global_guidance` contains deployment-wide instructions and `published_guidance`
contains project instructions. Each field is null until its first publication.
Drafts stay in the editors. Current accepted ADRs and active constraints,
including validating test keys, are returned alongside both guidance fields.

### Codex development handoff

1. Open the task in **Projects → Overview → Tasks** and bring its link and
   acceptance criteria into an interactive Codex session in the source
   repository. Follow `AGENTS.md` and call `get_project_guidance` for the task’s
   project. Open the cited ADRs, constraints, or tests that apply.
2. Implement on a focused branch. Run the relevant checks and use Codex to
   review the exact diff or commit. Get explicit approval before publishing.
3. Return to the same task. Choose **Completed** in the **State** dropdown and record the reviewed commit,
   checks and results, unresolved findings, and any follow-up. Link relevant
   ADRs or evidence through the graph. Set the task to **Completed** when the
   result is verified. For unfinished work, keep the task open and record
   the blocker or follow-up in a linked observation.

For example, a completed outcome could read “Reviewed commit `abc1234`.
The changed-app pytest suite passed 24 tests. Diff review found no blockers.
Publishing is pending approval.” The project Help topic **Develop with Codex**
describes the same handoff. The task panel shows past agent executions in the read-only **History** panel.

### Approved knowledge snapshots

For snapshots that reference each other's ADRs, restore them in one transaction:

```sh
python -m scripts.knowledge_snapshot import-batch --project PROJECT \
  --snapshot /path/to/repo-a COMMIT_A REPOSITORY_A \
  --snapshot /path/to/repo-b COMMIT_B REPOSITORY_B
```

Use `check-batch` for a read-only preview. Set up the project and linked repository records
before restore. Shared ownership links require their destination project records to exist.
The restore validates every Git snapshot before writing, installs all ADRs before resolving
cross-repository coexistence, and rolls back if any snapshot cannot be verified.

From the repository root, use `python -m scripts.knowledge_snapshot` with
`--project PROJECT_KEY --repository SOURCE_REPOSITORY_KEY`. This maintenance
command uses the configured ArangoDB credentials. Set the linked Repository
node's `metadata.git_checkout` to the absolute path of its trusted local Git
checkout. The command accepts that repository and its linked worktrees. For
`check` and `import`, the snapshot's source commit must be an ancestor of, or
equal to, the commit containing the snapshot. Review the snapshot before
committing it.

- `export` writes JSON to stdout for review and placement at
  `knowledge/approved.json`. It includes accepted ADRs owned by the selected
  repository, their
  documented coexistence resolutions, and current published project guidance.
  Export requires a stored review deadline for every included ADR. Backfill
  missing deadlines before exporting. Coexistence keeps its audit history when
  an ADR's scope changes. Only a resolution with the same pair, scope, and
  overlap suppresses a current conflict. Legacy resolutions match the pair,
  system, environment, and overlap recorded at the time.
  The snapshot identifies the owning project, linked source repository, and
  Git commit selected at export. Repository-owned ADRs carry ownership data
  used to restore their defining links and direct project links and detect
  ownership drift. A direct project link alone leaves an ADR in project
  guidance without assigning it to a repository snapshot.
- `check` reads that path from a local commit selected by `--ref` (default
  `HEAD`). It exits with status 1 on drift and reports records present only in
  Git, records present only in the database, differing records with both
  values, and occupied keys that would prevent a safe import.
- `import` reads the same committed snapshot. If the only differences are
  new records from Git, it validates coexistence resolutions against the ADR
  pair and checks newly imported ADRs for unresolved conflicts. It verifies the resulting
  snapshot before committing the database transaction, and journals the
  imported record keys and both Git revisions. Re-importing matching content
  succeeds without writes. For other differences, it exits with status 1 and
  leaves the database intact for review. An unresolved conflict also aborts
  the import and reports both decisions and their available evidence.

Snapshots cover current approved project knowledge. The database retains
guidance drafts, earlier publications, global guidance, supersession links,
and search embeddings.

### Graph inventory and delivery evidence

The graph distinguishes source repositories, persistence adapters, application
services, runtime components, test suites, CI runs, and verified deployments.
The graph initially hides modules, classes, and functions. The node type
filters can reveal them while inspecting code-level dependencies.

New CI and deployment evidence appears as project-scoped graph nodes. Their
revision identifies both the repository and the exact commit. A deployment
links to passing CI only when the recorded evidence identifies the same commit.

After reindexing a checkout, a local operator can refresh runtime components,
database collections, governance records, and historical delivery evidence
using the deployed application's database settings:

```sh
curl -fsS http://127.0.0.1:3100/openapi.json -o /tmp/mgmcp-openapi.json
python -m scripts.refresh_memorygraph_inventory --project PROJECT \
  --repository SOURCE_REPOSITORY --openapi /tmp/mgmcp-openapi.json
```

Use the OpenAPI document from the deployment being inventoried. The refresh
adds repeatable graph projections from recorded evidence. Routes excluded from
OpenAPI are covered only when the source index can identify them.

### Project audit export

Authenticated administrators can download one project's audit events from
`GET /api/review/projects/{project}/audit-export?start=2026-01-01&end=2026-02-01`.
Dates are UTC, the end is exclusive, and a request may span at most 31 days and
10,000 events. Use shorter, adjacent windows if the export exceeds the limit.
The ZIP contains a manifest with the schema version, coverage, count and SHA-256
checksum, plus the ordered `events.jsonl` file. Tracker and CI events use their
recorded time; guidance uses its publication time.

The export covers tracker task events, completed GitHub issue links, CI outcomes,
project guidance publications, retention hold changes and deletion receipts,
plus imported Keycloak project-group grants and revocations. Issue links include
the task key, repository, issue number, and actor. Hold changes include the
target key and whether the hold was set or released. It
excludes local workspace-only task changes, other identity-provider activity,
unattributed events, raw payloads and guidance text. The endpoint
persists an audit receipt for each generated bundle or rejected export window
that exceeded the record limit. Subsequent exports can include those receipts.
The receipt describes bundle generation rather than client download completion.
The endpoint does not retain the ZIP on the server.

#### Import Keycloak project-access audit events

Enable **Save admin events** in the Keycloak realm. Event representations are
unnecessary. Use a dedicated confidential client with service accounts enabled
and the realm-management `view-events` role scoped to that client. On Keycloak
26.8.2 and later, assign the built-in `kc-admin-api` scope as a default client
scope so the token is issued for the Admin API. The importer reads the Admin
Events feed. It does not change users, group memberships, project authorization,
or retention.

Bind immutable Keycloak group IDs to the project and permission that the realm
actually emits in its configured project-grants claim. Use a separate binding
for each managed group and preserve that meaning over the lifetime of the group.
This covers direct group membership additions and removals. It does not infer
grant changes from token contents, user attribute updates, role or group edits,
or membership in unconfigured groups. A membership removal does not rule out
access through another grant.

Save the source configuration outside the repository:

```json
{
  "base_url": "https://keycloak.example",
  "realm": "example",
  "realm_id": "example-realm-id",
  "groups": [
    {"group_id": "433c5222-199d-4876-a340-a308663e86e2", "project_key": "your-project-key", "permission": "read"}
  ]
}
```

Set `MGMCP_KEYCLOAK_AUDIT_CLIENT_ID` and `MGMCP_KEYCLOAK_AUDIT_CLIENT_SECRET`
in the operator process. Run from an environment configured with the target
MemoryGraphMCP database settings:

```sh
python -m scripts.import_keycloak_audit --source /secure/keycloak-audit-source.json \
  --start 2026-01-01T00:00:00Z --end 2026-01-01T01:00:00Z
```

Use settled UTC windows of at most 24 hours. The start is inclusive and the end
is exclusive. A window taking more than 1,000 events is rejected without
importing a partial batch. Split that window and retry. The import is
operator-run and safe to replay, including overlapping windows. Excluded rows
are counted without retaining their payloads. Project exports use Keycloak's
event time and include opaque actor and target IDs for the attributed project.

Administrators can preview the approved **180-day observation** and **90-day
retrieval receipt** windows in Projects → Insights → Retention Preview, or via
`GET /api/review/projects/{project}/retention-report`. Explicit holds, links to
other records, unknown dates, and records owned elsewhere stay out of the
would-expire list. The API and UI are report-only.

The maintenance CLI is disabled by default and is separate from the running
API. In an authorized maintenance environment, set
`MGMCP_RETENTION_OPERATION_MODE=maintenance` and provide explicit ArangoDB
connection settings. Run these operator commands:

- Apply a batch with `python -m scripts.project_retention --project PROJECT apply
  --batch-id UUID --actor OPERATOR --journal /private/path/retention.sqlite`.
- Set or release a hold with `python -m scripts.project_retention --project
  PROJECT hold --batch-id UUID --actor OPERATOR --kind observation --key RECORD
  --state set --journal /private/path/retention.sqlite`. Use `retrieval_usage`
  for receipts and `release` to release a hold.

Use one private, host-local journal on persistent storage outside ArangoDB for
all operators of a database. Use a new UUID for each operation and the same UUID
and parameters when retrying. The CLI records the exact proposed operation in
the external journal before changing ArangoDB. It marks the external entry
committed after ArangoDB commits. A deletion batch removes at most 100 records
and commits one project audit event with its deletions. All hold changes must go
through the CLI to be captured. Direct database edits are outside this process.

If the CLI stops in flight, retry the same operation against the original
database with its original parameters. An unresolved entry blocks recovery so
an ambiguous deletion is never replayed automatically. Retain the journal with
the backup chain and verify that the stored copy includes every completed
operation. Transfer to an external backup destination is managed separately.

Restore the database backup in isolation. Run `python -m
scripts.project_retention --project PROJECT recover --journal
/private/path/retention.sqlite` in maintenance mode against that restored
database. The CLI replays hold changes and deletion receipts in recorded order
and can be run more than once. If a restored target changed or gained
protection, replay stops for review. If records were modified between the
backup and a hold change, reconcile that record before retrying recovery.
Verify recovered holds, deletion receipts, and preview counts before serving
traffic. The `export` and `replay` commands remain available for individual
legacy deletion receipts.

### Retrieval capacity and vector consistency

Run `python -m scripts.retrieval_capacity integrity` with the target database
connection settings in the environment. The read-only check reports missing,
mismatched, or unexpected vector copies and exits nonzero if it finds any.
Normal document writes and default re-embedding write the document and vector
copy in one transaction. The re-embedding flags still support explicitly
updating only one collection for maintenance.

For repeatable measurements, start a disposable ArangoDB instance on a loopback
port. Supply its password in `MGMCP_CAPACITY_ARANGO_PASSWORD`, then run:

```sh
python -m scripts.retrieval_capacity benchmark --host http://127.0.0.1:18529 \
  --sizes 100 1000 5000 --workers 4 --samples 20
```

The harness creates and removes its own database, checks that Semantic and Hybrid
return the expected result, and reports p50 and p95 database retrieval times.
Use `--compare-index` with a disposable server started with
`--experimental-vector-index true` to compare exact and approximate top-10
results. The index comparison is unfiltered. These synthetic measurements
exclude browser, authentication, and embedding generation time. Measure the
authenticated API under the target workload before using these results for
shared-host sizing.

On the shared Apple Silicon Mac, the regular stack uses the preloaded
`nomic-embed-text` model in a dedicated native Ollama process so inference runs
on Metal. The `com.memorygraphmcp.embedding-ollama` LaunchAgent serves
`127.0.0.1:11437` and uses a private model directory under MemoryGraphMCP's
Application Support directory. When replacing the service, verify its model
digest matches the previous deployment and `ollama ps` reports GPU inference.
Keep the configured model name, dimension, and version when moving the same
weights between runtimes.

From clean `main`, switch to the preloaded host service with
`python scripts/local_deploy.py deploy --preloaded-embedding-url http://host.docker.internal:11437`.
The deployer preserves that setting for future deployments, disables automatic
model pulls, and rolls back if the requested endpoint fails readiness. The
preloaded Compose service at `http://mgmcp-ollama-embed:11434` remains available
for rollback.

### Automated knowledge capture

The capture worker creates project-linked observations from commits, pull
requests, ADRs, CI attempts, task updates, architecture indexes, constraints,
and existing conversation summaries. **Projects → Review → Suggested
relationships** shows tentative links with confidence and evidence. Capture
links each observation to the project and directly matched entities.
Suggestions do not create confirmed architecture edges.

Set `MGMCP_CAPTURE_PROJECT_KEY` and `MGMCP_CAPTURE_REPOSITORY_KEY` for an
existing project and its linked source repository. For Compose, set
`MGMCP_CAPTURE_HOST_SPOOL` to an absolute local directory and add
`-f docker-compose.capture.yml` alongside your existing Compose files. From
each participating Git checkout, install the post-commit hook once:

```sh
python /path/to/MemoryGraphMCP/scripts/install_capture_hook.py /path/to/capture-spool
```

The hook queues the commit SHA, changed files, and a bounded diff. It does
not need GitHub or MCP credentials. The worker retries unprocessed files
and removes an envelope after capture. Keep the spool private because
unprocessed envelopes contain source diffs. Pass `--index-branch main` when
installing the hook in an authoritative checkout if local commits on that
branch should also refresh the complete Python architecture index. Use
one capture worker and one authoritative checkout per indexed repository.

Set `MGMCP_CAPTURE_GITHUB_REPOSITORY=owner/repo` to also capture recent
GitHub commits and pull requests. Private repositories use the existing
read-only GitHub credential. GitHub polling uses a bounded recent history
and follows the configured CI branch for commits. To refresh the full Python
index at that branch's GitHub head, set `MGMCP_CAPTURE_INDEX_GITHUB=true`.
Choose one authoritative index source per repository. Python indexing can
capture literal `ConstraintInput` declarations with a key, name, rule, scope,
and authority as proposed evidence. Active architectural constraints are
managed through the constraint tool. CI and tracker events
come from the graph journal. ADRs, constraints, indexes, standalone tasks,
and existing conversation summaries are observed as project-scoped snapshots.

Writers can call `review_change` with the project key, diff, optional test
results, optional rationale, and linked entities. The tool records what changed, any supplied
rationale, and related ADRs, goals, and constraints. It uses stored evidence
and static heuristics, so missing rationale stays unknown.

#### Start capture for another project without backfill

Add an entry to the deployment variable `MGMCP_FORWARD_CAPTURE_TARGETS` as a JSON
array. Supply the linked `project_key` and `repository_key`, the
`github_repository` in owner/name form, the `branch` (default `main`), a UTC
`start_at` timestamp, and the branch's `baseline_commit` SHA at that time.
Optionally supply a repository-scoped `github_read_token` through private deployment
configuration. The first poll uses the baseline SHA as a cursor. GitHub capture and Python
indexing begin when the branch advances. Set `index_github` to false to disable
indexing. Project activity starts at the cutoff and tracks changes to graph
snapshots after the first poll. Earlier journal events remain available in the
journal and appear as excluded in Capture status.

When API replicas share ArangoDB, each capture stream has one active owner at
a time. The owner renews its claim while working. If the process stops, another
replica can claim the stream after the 60-second lease expires and resume from
the saved checkpoint or remaining spool entries. Work written before a crash
may be replayed using the same graph record keys. An expired owner cannot
advance the checkpoint.

#### Automatic enrollment from Codex desktop

Use the API's private capture spool and a one-time user-level Codex hook. Install
`scripts/codex_capture.py` and `scripts/capture_commit.py` together on the desktop
host, alongside `app/domain/capture_paths.py`. Set both `SessionStart` and `Stop` command hooks to run the first script with
the host-side spool's `codex` subdirectory as its argument. The API processes this
subdirectory when `MGMCP_CAPTURE_SPOOL` is configured. Keep the directory writable
only by the trusted local account. Queue access can enroll projects and capture
source diffs.

The first session establishes a starting commit and queues enrollment. The hook
uses the normalized origin to recognize clones and uses the Git common directory
for repositories without an origin. Repositories whose shared Git directory is
in temporary storage are skipped, even if they have a remote. A temporary linked
worktree of a persistent repository still uses the existing project identity.
The worker also rejects queued envelopes with a temporary or missing Git directory.
It installs
a post-commit hook where one is absent and checks for additional commits at later
Codex lifecycle events. Existing projects can be bound by adding a
`bindings.json` file to the `codex` directory. Key it by the SHA-256 of the normalized
repository identity and set each entry's `project` and `repository` to the existing
graph keys. The repository must be linked as a source repository.

Codex receives the project key on session start, plus an instruction to read
guidance and record task progress and evidence. Automatically created projects
get starter guidance once. Existing bindings retain their current guidance.
On the local desktop, pass `--credential-helper /path/to/helper` to the startup
hook to check guidance access against the local API.

Set `MGMCP_API_KEY_ALLOW_AUTOMATIC_PROJECTS=true` on a deployment with project
authorization and a writer API key to grant that key access to projects created
by automatic enrollment. This is an opt-in for trusted local queue owners.
Existing bound projects still need their explicit grants.

### Task completion evidence

Use the MCP tool `complete_project_task` or the project workspace task-update API
to record an outcome with optional `commits` and `checks`. Each implementation
commit specifies its linked source `repository_key`, full `sha`, optional `branch`,
and reported delivery status. A merged or deployed status requires an evidence
URL. Each check records the command and result, with optional tested commit,
details, and a CI or other evidence URL. Local checks are reported by the caller.
If MemoryGraphMCP has already imported a CI run for the exact project,
repository, and implementation SHA, its recorded result and run ID are attached
separately at completion.

Open a completed task to inspect its outcome, commit capture links, reported
checks, and exact-commit imported CI. The view flags missing evidence and shows
any reason provided in `evidence_gap`. Codex's default completion workflow
uses `complete_project_task` and supplies the commits and checks it can verify.

Evidence is saved with the task and its outcome. The outcome links to the
captured commit by repository and SHA, including when the capture worker
processes the commit after the task is closed. Existing task updates can still
supply an outcome alone.

### Graph context packages and token usage

For assisted answers, call `prepare_context_excerpts` with the project-scoped context
query and give the model the returned text and excerpt IDs. Ask it to select
supporting IDs. Before displaying the answer, call `finalize_context_excerpts`
with the same query, the selected IDs, and the returned `context_id`. The server reconstructs the quotes from
the scoped package, attaches their canonical citations, and checks each claim.
Present only `findings` as verified. Show `flagged_claims` and
`unknown_excerpt_ids` as evidence gaps. Check whether the selected excerpts
answer the question. The citation check verifies provenance and exact wording.

Prepared context is kept in API process memory for up to three minutes and
bound to the same caller, project grants, and query. If it expires or the
process restarts, prepare the excerpts again. Callers that omit `context_id`
continue to rebuild the dated package before checking.

Clients that submit their own claims can call `finalize_context_answer`.
It resolves unambiguous bare keys and flags missing, unknown, and unsupported
citations. Repository paths require their own evidence check.

For strict citation diagnostics, callers can use `validate_context_citations` with the
same query and proposed **verbatim** claim sentences. Send citation identifiers
as `records:<key>` or `entities:<key>` from the returned context. The tool rebuilds
the dated, scoped package and distinguishes unknown citation IDs from text that
the cited excerpts do not contain. Review paraphrases separately.

Call `build_context_package` with a question and optionally a project, entity,
ADR, goal, or service key. An ADR anchor can use its graph key or stored record
key. The tool uses graph anchors and direct relationships to collect compact
decisions, active constraints, services, tests, and citations. Use `as_of` to
filter decisions by date and `max_context_tokens` to limit the estimated size.
Graph links describe the currently indexed architecture. Pass
`include_full_adrs: true` to request full ADR text when it fits the same budget.
Send the context fields to your LLM and retain the `usage` receipt separately.
Ask the Graph uses the graph evidence first and falls back to lexical evidence
when it finds no applicable linked decisions.

**Token usage** in the sidebar shows recent retrievals, daily history, and
session, project, and lifetime summaries. An MCP retrieval returns its receipt
in result metadata or, for context packages, in the structured result.
Review API searches and graph requests expose estimates and a request ID in
`X-MemoryGraph-*` headers. Use `get_retrieval_usage` for an individual receipt
and `get_token_usage` for rollups. For bearer clients without a server session,
send a consistent `X-MemoryGraph-Session` value to group requests.

The estimator is model-independent. The counterfactual uses full text for the
same retrieved documents or candidate ADRs where available, with the same
question and reported response tokens. A missing baseline produces no savings
estimate. Use `report_retrieval_outcome` to add completion, follow-up retries,
and optional provider-counted response tokens to your request. The dashboard
compares average reported retries for graph and document retrieval when both
groups have outcomes. It does not infer success or claim a causal reduction.
The journal stores metrics, not query text, retrieved text, or model output.

### Engineering effectiveness

For a controlled quality comparison, report two reviewer-scored
`memory_evaluation` outcomes with `report_development_outcome` (or the
Effectiveness outcome API). Use a unique change ID for each arm and the same
pair ID, model, setup label, pinned base SHA, applicable decision, and expected
citation SHA. Use fresh sessions and the same task and checks. The only
planned difference should be access to MemoryGraphMCP. Cite the reviewed answer
or patch in the outcome evidence. Record the decision and revision actually
found, whether the task passed its acceptance checks, and the number of
corrective rounds after the first attempt. Use null for an absent decision or
revision, and omit corrections when their count is unknown.

The Effectiveness page compares matched pairs and reports corrections only
where both trials completed and both counts are known. It shows retrieval token
estimates separately. Evaluation runs do not count as shipped changes or
production task outcomes. See [the paired pilot](docs/pilot/README.md).


Open **Effectiveness** in the sidebar. Compare projects, linked source
repositories, or inclusive UTC date ranges side by side. Inventory and health
are current snapshots. Regenerating a historical activity report uses today's
inventory and links, with the selected dates applied to activity. The dashboard
shows score denominators, evidence counts, and calculation methods.

Writers can call `report_development_outcome` (or POST to
`/api/review/effectiveness/outcomes`) with a project and source repository,
stable change ID, author category (`agent` or `human`), time, and citation.
Replaying the same report returns its receipt. Outcome reports can include a
task finish and start time, first-pass result, retry count, violations of linked
constraints, and separate rework, review, or onboarding estimates. Each effort
estimate requires hours, confidence from 0 to 1, and evidence. Keep categories
non-overlapping. Actor category is reported explicitly. GitHub account names
are insufficient evidence for attribution. If an agent report uses the exact
commit SHA, missing check outcomes can use imported CI attempts for that commit.

Analytics read the existing tracker, observation, and retrieval journals when
those features have produced data. Project-wide retrieval events without a
repository key contribute only to project totals. No token or effort estimate
is extrapolated across missing samples. For model cost avoidance, enter a USD
price per million input tokens. The result estimates input cost at that price,
and negative net savings indicate extra tokens or cost.

The **Token usage** and **Effectiveness** tabs in Projects stay scoped to the
open project. The sidebar dashboards support wider views and comparisons
across projects. Charts summarize daily token activity, weekly delivery,
graph health, and comparisons. Expand the detailed measurements to inspect
the underlying numbers and methodology. Insights are calculated directly
from those numbers and describe missing evidence and negative savings.

### Help center

Open **Help** at the bottom of the sidebar to search or browse task guides.
Each guide has its own URL and links to related topics. Use the circled
question mark beside a screen or project tab heading for a short explanation,
then choose **More** to open the matching guide. The graph metamodel guide
shows the node and relationship types supported by the running API.

### Current Engineering state

Open a project’s **Engineering** tab to see each source repository’s default-branch
revision and exact-commit CI result. Deployment environments show their target
revision, the last verified revision for each component, and a link to the receipt.
Details such as Change Review, test history, and runtime impact open from that page.

Set `MGMCP_ENGINEERING_ENVIRONMENTS` to a JSON object keyed by project to declare
the expected environments, source repositories, and components. Environment names
must match the names in deployment receipts. The target is the linked repository’s
default branch. A recorded environment without a declaration continues to appear with
no target configured. For the regular local install, deploy with
`--engineering-environments deploy/local-engineering-environments.json` to configure
the MemoryGraphMCP and Sextant environments. Later deploys preserve that configuration.

### Deployment receipts

From Projects → Engineering, open the deployment evidence link. It shows the latest verified receipt for each
component and environment, with exact-commit CI evidence. Record separate environments
when multiple stacks run concurrently. A receipt records what passed verification at the
capture time.

Build immutable application images with the full Git commit in the
`org.opencontainers.image.revision` label. Run them without mounting over the application
working directory. Once the stack is healthy, collect the receipt on the Docker host:

```sh
python scripts/collect_deployment_receipt.py \
  --project PROJECT_KEY --repository SOURCE_REPOSITORY_KEY \
  --revision FULL_COMMIT_SHA --environment "Regular local stack" \
  --component "API runtime node name" api-container http://127.0.0.1:3100/readyz \
  --component "Web runtime node name" ui-container http://127.0.0.1:3200/
```

Use the component’s existing graph name or key. The collector checks the image and
container revision labels, image and container identities, and each loopback health URL.
It writes to the local `memorygraphmcp` container by default. The graph links passing CI
for the same project, repository, and exact commit whether the run or receipt arrives first.
For the MemoryGraphMCP local deploy command, add `--receipt-scope PROJECT_KEY SOURCE_REPOSITORY_KEY`
to collect the API and Review UI receipt after verification. A failed receipt leaves
the verified rollout running and can be retried with the collector.

### Security evidence

Change Review reads [the security policy](.github/security-evidence.json) from the
reviewed commit and matches its path patterns to changed files, including original
paths for renames. Agents can query the same policy before editing with the
`get_change_security_guidance` MCP tool. Name the project, repository, full commit,
and planned paths. Use a trusted base revision when deciding how to review changes
to the policy itself. Named test results come from imported CI for the exact commit.

Add a security decision to the policy in a reviewed PR. Record the matching paths,
rationale, owner, effective date, an approval link, and the package URL when relevant.
Set an exclusive expiration date for exceptions. Change Review shows the decision
status as of the selected date. A path match identifies related decisions for review.

Delivery Evidence can look up Package URLs in imported SBOMs. Use a Package URL such
as `pkg:pypi/fastapi` for any recorded version or append `@VERSION` for a specific
version. The `find_deployed_package` MCP tool queries multiple authorized projects in
one call. Both paths use the latest recorded receipt for each component and environment.
A deploy without an inventory appears as unknown even if a previous deployment had one.

To import an inventory, have a trusted operator scan the running container's image ID
with [Syft](https://github.com/anchore/syft) and retain the original Syft JSON artifact.
Pass `--sbom CONTAINER SYFT_JSON` and optionally `--sbom-url CONTAINER ARTIFACT_URL`
to the deployment receipt collector. The collector checks the SBOM's image ID against
the running container and records the artifact's SHA-256 and package identifiers.
You can replay a receipt to add its first inventory. The result records package
presence in the catalog. Use a security advisory to determine affected versions.

### Runtime impact

The Runtime Impact links in Projects → Engineering trace recorded runtime dependencies in both
directions within the project. A direct dependent uses the selected component. A
downstream dependent reaches it through one or more intermediate components. Dependency
paths describe potential impact. Runtime health and incident evidence come from
separate checks and records.

To record a confirmed outage or controlled drill, use the MCP `add_observation` tool.
Supply the project in `runtime_outage.project_key`, the environment, and classification
`incident` or `drill`. Set `subject_entity_keys` to the affected runtime component keys,
and include at least one source citation in `evidence`. Include the start and recovery
timestamps when verified. Runtime Impact shows those records alongside the topology.
