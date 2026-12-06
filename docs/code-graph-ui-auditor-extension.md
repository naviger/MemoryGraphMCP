# MemoryGraphMCP Extension: Code Knowledge Graph + UI Architecture Auditor

This design extends the existing MemoryGraphMCP server and preserves the existing memory tools as the authoritative source for architecture, ADRs, design language, and domain concepts.

## 1. Updated MCP architecture

The server remains a single MCP endpoint and adds graph-oriented and UI-audit tools behind the same service and repository boundaries:

- Existing authority layer (memory-first):
  - `search_adrs`
  - `search_architecture`
  - `search_design_language`
  - `search_domain_concepts`
- New augmentation layer:
  - code graph retrieval tools
  - UI architecture audit tools

### What remains in memory vs moves to code graph

Keep in memory (authoritative):
- ADR rationale, decisions, tradeoffs
- architecture standards and constraints
- design language rules and token guidance
- domain semantics and ubiquitous language

Move to code graph (operational):
- file/module/class/function/component topology
- imports, calls, composition, extension, dependency paths
- test-to-component links
- concrete API contract entities
- implementation pattern reuse and duplication signals

Link instead of duplicate:
- graph entities include `memory_links` pointing to relevant memory documents
- UI and code tools return memory context plus graph results

## 2. ArangoDB schema changes

### Vertex collections

- `repositories`
- `files`
- `modules`
- `classes`
- `functions`
- `components`
- `routes`
- `tests`
- `api_contracts`
- `coding_patterns`

### Edge collections

- `IMPORTS`
- `CALLS`
- `USES`
- `IMPLEMENTS`
- `TESTS`
- `COMPOSES`
- `EXTENDS`
- `DEPENDS_ON`
- `REFERENCES`

Optional helper edge:
- `CONTAINS` for repository/file/module hierarchy (pipeline helper)

### Shared document conventions

Recommended fields for all code graph vertices:
- `name`
- `path`
- `summary`
- `repository`
- `tags` (optional)
- `memory_links` (list of memory document ids)
- `embedding` (vector derived from summary/contract text)

## 3. MCP tool extensions

All tools are implemented in the existing server and registered in the existing tool registry.

### Code graph tools

1. `find_related_code`
- schema:
```json
{
  "type": "object",
  "properties": {
    "query": { "type": "string" },
    "limit": { "type": "integer", "minimum": 1, "maximum": 100, "default": 10 }
  },
  "required": ["query"]
}
```
- query strategy: lexical scan over code graph summaries and names across code vertex collections.
- output: memory context bundle + ranked code entities.

2. `find_dependency_chain`
- schema:
```json
{
  "type": "object",
  "properties": {
    "source": { "type": "string" },
    "target": { "type": ["string", "null"] },
    "depth": { "type": "integer", "minimum": 1, "maximum": 8, "default": 4 },
    "limit": { "type": "integer", "minimum": 1, "maximum": 100, "default": 10 }
  },
  "required": ["source"]
}
```
- query strategy: traversal over `DEPENDS_ON`, `IMPORTS`, `CALLS`, `USES`, `COMPOSES`, `EXTENDS`.
- output: ordered path vertices + relation edges with depth metadata.

3. `find_callers`
- schema: `symbol`, `depth`, `limit`.
- query strategy: inbound traversal over `CALLS`.
- output: caller->callee relations.

4. `find_references`
- schema: `symbol`, `limit`.
- query strategy: inbound traversal over `REFERENCES`.
- output: referencing entities and reference metadata.

5. `find_tests_for_component`
- schema: `component_name`, `limit`.
- query strategy: inbound `TESTS` edges from `tests` to `components`.
- output: related test entities and edge metadata.

6. `find_similar_implementation`
- schema: `capability`, `limit`.
- query strategy: summary/tag similarity over `functions`, `components`, `coding_patterns`.
- output: ranked implementations + memory context.

7. `get_api_contract`
- schema: `route`, optional `method`.
- query strategy: direct lookup in `api_contracts`.
- output: request/response schema payloads + links to implementation entities.

8. `find_component_hierarchy`
- schema: `component_name`, `depth`, `limit`.
- query strategy: outbound `COMPOSES` traversal.
- output: composition chains.

9. `find_component_dependencies`
- schema: `component_name`, `depth`, `limit`.
- query strategy: outbound traversal over `COMPOSES`, `USES`, `DEPENDS_ON`, `IMPORTS`.
- output: dependency relations with depth.

### UI architecture tools

1. `find_similar_component`
- schema: `component_name`, optional `requirements`, `limit`.
- query strategy: component summary/name/tag match plus memory context.
- output: candidates + memory bundle.

2. `find_reusable_components`
- schema: `requirements`, `limit`.
- query strategy: capability-to-component matching, score-based ranking.
- output: reusable candidates with fit score.

3. `validate_design_system`
- schema: `target`.
- query strategy: graph checks (duplicates, reuse opportunities) + design memory checks.
- output: compliance boolean, issues, suggested fixes, checked rules.

4. `find_component_patterns`
- schema: `component_name`, `limit`.
- query strategy: outbound `IMPLEMENTS` from components to `coding_patterns`.
- output: pattern entities.

5. `find_design_token_usage`
- schema: `token_name`, `limit`.
- query strategy: scan `USES` edges with token metadata.
- output: source->target usages.

6. `recommend_component_composition`
- schema: `requirements`, `limit`.
- query strategy: reusable-component scoring and composition recommendations.
- output: ranked composition recommendations with rule evaluation.

7. `detect_duplicate_components`
- schema: optional `scope_path`, `limit`.
- query strategy: summary-token overlap/Jaccard over component summaries.
- output: duplicate candidate pairs and overlap score.

### Composite skill tool

- `ui_architecture_auditor`
- behavior:
  - enforces retrieval sequence
  - returns memory context, reusable components, duplicate candidates, and composition advice

## 4. UI Architecture Auditor design

Rules enforced:
- detect reusable components first
- detect duplicated layouts and interactions
- enforce design-language constraints from memory
- enforce ADR and architecture constraints from memory
- require composition/extension if fit score >= 0.70

Policy:
- do not generate new component code until memory + component retrieval checks complete
- treat source-code retrieval as the final retrieval stage

## 5. AI development workflow

Mandatory pre-generation sequence:
1. `search_architecture`
2. `search_design_language`
3. `search_adrs`
4. `find_similar_component`
5. `find_reusable_components`
6. `validate_design_system`

Decision gate:
- if any existing component fit estimate > 0.70, prefer extend/compose
- creation of net-new component requires explicit justification

## 6. Retrieval priority

The implemented retrieval intent is:
1. ADR memory
2. architecture memory
3. design language memory
4. code graph summaries
5. component graph
6. API contracts
7. similar implementations
8. raw source code

## 7. Code indexing pipeline

Implemented module:
- `app/services/code_indexer.py`

Pipeline stages:
1. parse source files (`.py`, `.ts`, `.tsx`, `.js`, `.jsx`)
2. extract entities (files/modules/classes/functions/components)
3. generate graph edges (`IMPORTS`, structural `CONTAINS`)
4. write concise summaries per entity
5. build embedding payloads from summaries and contracts only

Embedding policy:
- do not embed entire source files
- embed only summary text, component descriptions, and contract descriptions

## 8. Example FastAPI/MCP implementation

Implemented integration points:
- service orchestration in `app/services/search_service.py`
- repository graph queries in `app/repositories/arango_repository.py`
- MCP tool registration in `app/mcp/tools/search.py`
- domain models in `app/domain/models.py`

## 9. Incremental migration plan

Phase 1: Schema provisioning
- create vertex/edge collections
- keep existing memory collections untouched

Phase 2: Index bootstrap
- run indexing pipeline to populate `repositories/files/modules/components/functions/...`
- link entities to memory docs via `memory_links`

Phase 3: Tool activation
- expose new tools (already wired)
- validate no regressions in existing search tools

Phase 4: Workflow enforcement
- update prompting/generation playbooks to require memory-first then graph
- instrument acceptance checks for >70% reuse rule

Phase 5: Optimization
- tune retrieval scoring
- add telemetry for token and compliance metrics

## 10. Success criteria and measurement

Track these metrics before/after rollout:
- token reduction:
  - average prompt tokens per generated component
  - percent reduction after memory-first + graph summaries
- retrieval precision:
  - top-k relevance for component/API/tool retrieval
- duplicate component reduction:
  - count of duplicate candidate pairs over time
- design-system compliance:
  - violations per generated PR
- architecture compliance:
  - ADR/architecture rule violations per generated PR
- component reuse rate:
  - fraction of generated work using extension/composition
- AI generation quality:
  - human review acceptance rate and rework rate
