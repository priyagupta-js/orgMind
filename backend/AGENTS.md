# OrgMind — Backend

FastAPI + MongoDB service that owns **authentication, authorisation, the document lifecycle, retrieval, answer generation and auditing**. It is the only component allowed to decide what a user may see.

See the [project AGENTS.md](../AGENTS.md) for the overall architecture and the MUST rules.

---

## 1. Tech stack

| Concern | Choice |
|---|---|
| Framework | FastAPI (ASGI), served by Uvicorn |
| Language | Python 3.11+ |
| Database | MongoDB (PyMongo). Atlas required for `$vectorSearch` |
| Knowledge graph | Neo4j (official `neo4j` driver): documents, chunks, topics, entities and relations, each with a copy of the access fields |
| File storage | Cloudflare R2 private bucket (`boto3`, S3 API) for the original PDFs |
| Validation | Pydantic v2 (`extra="forbid"` on all request models) |
| Auth | JWT (python-jose, HS256) via `Authorization: Bearer <token>` |
| Passwords | bcrypt (`bcrypt` package directly) — max 72 UTF-8 bytes. Note: `UserCreate` in `models/user_model.py` currently accepts 6 (see §9) |
| Config | Environment variables loaded with python-dotenv |
| LLM | NVIDIA hosted model first (`langchain_openai`, OpenAI-compatible API), Groq as fallback (`langchain_groq`) — also when NVIDIA returns an empty answer |
| Embeddings | `sentence-transformers/all-MiniLM-L6-v2` (384-d, CPU) via `langchain_huggingface` |
| Reranker | Local cross-encoder `cross-encoder/ms-marco-MiniLM-L-6-v2`, or NVIDIA hosted reranker |
| Chunking | `langchain_text_splitters` (800 chars, 150 overlap) |

The brief asks for no LangChain in the baseline; the wrappers above are still in use (see §9).

---

## 2. Setup

**Start Neo4j first**, then the backend. The lifespan in `main.py` calls `verify_neo4j_connection()` and re-raises on failure, so the backend crashes if Neo4j is down or `NEO4J_*` is wrong.

```bash
neo4j start                        # or: docker run -d -p 7474:7474 -p 7687:7687 -e NEO4J_AUTH=neo4j/<password> neo4j:5
cd backend
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # fill in real values
uvicorn main:app --reload --port 8000
```

- Swagger UI: http://127.0.0.1:8000/docs
- Health: `GET /` returns a running message

### Environment variables

| Variable | Required | Description |
|---|---|---|
| `MONGODB_URI` | ✅ | MongoDB connection string |
| `DATABASE_NAME` | ✅ | Database name |
| `JWT_SECRET_KEY` | ✅ | ≥ 32 random characters (`python -c "import secrets; print(secrets.token_urlsafe(48))"`) |
| `JWT_ALGORITHM` | | Default `HS256` |
| `CORS_ORIGINS` | | Comma-separated origins; default `http://localhost:3000,http://127.0.0.1:3000` |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | | Default `60` |
| `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET` | ✅ for uploads | Private Cloudflare R2 bucket holding uploaded PDFs. API token: *Object Read & Write*, scoped to this bucket. Keys stay on the backend |
| `MAX_UPLOAD_MB` | | Per-PDF upload limit; default `25` (keep `MAX_UPLOAD_MB` in `frontend/src/services/documentService.js` in step) |
| `PRESIGNED_URL_TTL_SECONDS` | | Lifetime of "view PDF" links; default `300` (R2 max 7 days) |
| `NEO4J_URI` | | Default `bolt://localhost:7687` |
| `NEO4J_USERNAME` | | Default `neo4j` |
| `NEO4J_PASSWORD` | ✅ | The app does not start without Neo4j (startup verifies the connection and creates constraints/indexes) |
| `NEO4J_DATABASE` | | Default `neo4j` |
| `DOCUMENTS_ROOT` | legacy | No longer used by any route (the folder-scan endpoints were removed). Old folder-scan documents are re-read from their `file_path` by `rag_service` |
| `NVIDIA_API_KEY`, `NVIDIA_MODEL`, `NVIDIA_BASE_URL` | ✅ for answers | **Primary** LLM for `/api/rag/ask` (default model `nvidia/nemotron-3.5-super-vl-120b-a12b`, base URL `https://integrate.api.nvidia.com/v1`); the key is also used by `RERANK_PROVIDER=nvidia` |
| `GROQ_API_KEY`, `GROQ_MODEL` | recommended | **Fallback** LLM when NVIDIA fails or returns an empty answer (model defaults to `openai/gpt-oss-120b`); also used for entity extraction at ingestion |
| `RERANK_PROVIDER` | | `local` (default, MiniLM cross-encoder on CPU), `nvidia` (hosted, falls back to local) or `none` |
| `RERANK_CANDIDATES`, `RERANK_TOP_N` | | Chunks scored by the reranker (default `50`) and sent to the LLM (default `10`) |
| `LOCAL_RERANK_MODEL` | | Default `cross-encoder/ms-marco-MiniLM-L-6-v2` |
| `NVIDIA_RERANK_MODEL`, `NVIDIA_RERANK_URL`, `NVIDIA_RERANK_TIMEOUT_SECONDS` | | Hosted reranker settings (default model `nvidia/llama-3.2-nv-rerankqa-1b-v2`, timeout `10` s) |
| `RERANK_MIN_SCORE` | | Abstain when the best rerank score (0–1) is below this; default `0.02`. Tune with `python -m scripts.tune_rerank` |

The app **fails fast** at import time if required values are missing or weak. Never commit `.env`; keep `.env.example` in sync whenever you add a variable.

### First start and migrating an existing database

On startup the app checks Mongo, creates indexes, seeds the departments/roles (insert-only, never overwrites edits), then connects to Neo4j and creates the graph constraints/indexes. **If Neo4j is not reachable, startup fails and the API does not run.**

The first System Administrator is **no longer created from `.env`** (`create_initial_admin()` in `main.py` is disabled). Create users, including the admin, from `scripts/data/users.csv`:

```bash
python -m scripts.seed_users            # dry run
python -m scripts.seed_users --apply    # default password 123456 — change it after first login
```

If you already have data in the legacy `admins` / `employee` collections:

```bash
python -m scripts.migrate_users            # dry run: prints what would happen, writes nothing
python -m scripts.migrate_users --apply
```

Password hashes and UUIDs are preserved, so existing logins keep working. Users whose legacy department does not match their role's department (or in the dropped `Support` department) are **not imported** and are listed in the report — recreate them in the Users page. Migrated documents get `classification=internal`, no owner department and `needs_classification=true`; legacy `allowed_roles` are mapped into `access.roles` where possible and left in place otherwise.

---

## 3. Project structure

```
backend/
├── main.py                  App: routers, CORS, MCP mount, lifespan (Mongo ping + indexes, org seed, Neo4j check + constraints)
├── database/
│   ├── connection.py        Mongo client, collection handles, indexes
│   └── neo4j_connection.py  Lazy Neo4j driver, connectivity check, shutdown
├── models/                  Pydantic request/response models (the API contract)
├── routes/                  HTTP layer: auth, org, users, documents, rag (ask), chat (history), audit, dashboard
├── services/
│   ├── access/policy.py     THE visibility rule: can_view / build_document_filter / UserContext (incl. project gate)
│   ├── org_seed.py          Departments + roles from Documents/orgChart.docx
│   ├── org_service.py, user_service.py, dashboard_service.py
│   ├── document_service.py  List, upload (R2 + register + ingest), access update, delete, view URL
│   ├── storage_service.py   R2: put / get / delete / list objects, presigned view links
│   ├── pdf_service.py       PDF checks and text extraction, SHA-256, upload size limit
│   ├── rag_service.py       Ingestion (chunk → embed → save chunks → Neo4j sync) and sync_all_documents
│   ├── embedding_service.py MiniLM embedding model (loaded on first use)
│   ├── entity_service.py    LLM entity/relation extraction at ingestion
│   ├── graph_service.py     Neo4j schema, document/chunk/entity sync, access update, delete
│   ├── query_router.py      Rule-based plan: vector · vector+entity · vector+entity+facts
│   ├── retrieval_service.py Permission-filtered vector + keyword search (RRF), Neo4j candidates, graph facts
│   ├── rerank_service.py    Cross-encoder rerank, low-confidence abstention, audit summary
│   ├── llm_service.py       Prompt, NVIDIA → Groq fallback, abstention detection
│   ├── intent_service.py    Greetings answered without RAG
│   ├── chat_service.py      Saved conversations (create, append, list, open, delete, recent questions)
│   └── audit_service.py     Append-only change and query log
├── utils/
│   ├── auth.py              Token creation, get_current_user, require_permission(...)
│   └── security.py          Settings, password hashing
├── scripts/                 One-off and admin tools (all dry-run by default where they write):
│   ├── migrate_users.py, seed_users.py             Legacy migration; create users from data/users.csv
│   ├── assign_document_access.py, assign_project_access.py   Access from data/documents_manifest.csv; project gate
│   ├── ensure_vector_index.py, sync_chunk_access.py, resync_graph.py   Atlas index; chunk access backfill; rebuild Neo4j from Mongo
│   ├── eval_accuracy_csv.py, eval_questions.py, smoke_test_chat.py, tune_rerank.py   Evaluation and tuning
│   └── data/                users.csv, documents_manifest.csv, question_answer_for_model.csv
├── eval_results/            Output of the eval scripts (gitignored)
├── r2_smoke_test.py, test_nvidia.py   Manual connectivity checks (not part of pytest)
├── tests/                   pytest (mongomock, no real database needed)
└── requirements.txt / requirements-dev.txt
```

### Layering rules

```
routes  ──▶  services  ──▶  database
   │            │
   └── models ◀─┘        utils (auth/security) used by routes via Depends()
```

- **Routes** contain no business logic and no direct DB queries. Every non-public route declares `get_current_user` or `require_permission("...")`.
- **Services** contain logic and DB access; they raise `HTTPException` with safe, generic messages.
- **Models** define every request and response. Responses use explicit models/projections — never return raw Mongo documents (no `_id`, `password_hash`, `file_path`).
- New subsystems get their own module per layer, e.g. `routes/chat_routes.py`, `services/retrieval/`, `services/ingestion/`, `services/graph/`, `services/audit_service.py`, `mcp/`.

Planned modules as the brief is implemented:

```
services/
├── ingestion/     parse → chunk → embed → extract entities/relations
├── validation/    automated checks, state machine, quarantine
├── access/        single policy engine: build_access_filter(user) → Mongo filter
├── retrieval/     dense, sparse (BM25), hybrid (RRF), rerank, graph traversal, router
├── answering/     prompt building, citation verification, output guard
└── audit_service.py
mcp/               MCP server exposing search/ask through the same access layer
eval/              (repo root) harness + red-team suite
```

---

## 4. API reference (current)

All routes except the two login endpoints and `/` require a Bearer token.

### Auth

| Method | Path | Who | Description |
|---|---|---|---|
| POST | `/auth/login` | public | Any user → `{access_token, token_type, expires_in, user{name, role_name, department_code, permissions[]}}`. Blocked accounts get 403 |
| GET | `/auth/me` | signed in | Current user (name, department, role, clearance, permissions), read fresh from the DB |

Tokens carry the user id only. Role, clearance and permissions are re-read on **every** request, so blocking a user or changing a role/grant applies on the next call.

### Organisation

| Method | Path | Permission | Description |
|---|---|---|---|
| GET | `/departments`, `/roles?department_code=` | signed in | Read the org tree (for dropdowns and names) |
| POST / PUT | `/departments`, `/departments/{code}` | `org.manage` | Create / rename / (de)activate. Cannot deactivate with active users |
| POST / PUT | `/roles`, `/roles/{code}` | `org.manage` | Create / change clearance, permissions, status. Cannot remove the last user-management role |

### Question answering

| Method | Path | Permission | Description |
|---|---|---|---|
| POST | `/api/rag/ask` | signed in | `{question, conversation_id?}` → `{answer, sources[{source, page, document_uuid}], conversation_id, num}`. Retrieval is permission-filtered **inside** the vector and keyword queries; with no permitted evidence the LLM is not called and the answer is "I could not find this information in the accessible documents." Every turn (including greetings and refusals) is saved to the conversation; a `conversation_id` the caller does not own returns 404 before any retrieval |
| POST | `/api/documents/upload` | `documents.manage` | multipart `file` (one PDF ≤ `MAX_UPLOAD_MB`) → stored in R2 as `documents/<uuid>.pdf`, registered (`internal`, `needs_classification`), then chunked + embedded. 413 too large · 415 not a PDF · 422 unreadable/password-protected · 409 same content already uploaded. An ingestion failure is returned in `ingestion` (the file stays stored) |
| GET | `/api/documents/{uuid}/view-url` | signed in | `{url, expires_in}`: presigned R2 link to the original PDF. Uses `can_view` (admins included); **404** when not allowed, identical to "not found" |
| POST | `/api/documents/{uuid}/ingest` | `documents.manage` | (Re)process one registered PDF; uploaded PDFs are re-read from R2 (no re-upload) |
| POST | `/api/documents/sync-index` | `documents.manage` | Re-ingest every document whose status is not `archived`, `quarantined` or `draft` (unchanged files only re-sync Neo4j). Returns `{total_documents, synced, up_to_date, failed, graph_failed, not_registered_in_r2, not_registered_in_r2_uuids[], errors[]}`; R2 files without a Mongo record are reported, not ingested. Audited as `rag.index.sync`. Runs in the request (no job queue). Does **not** create the Atlas index |

**How it fits together.**

*Write path:* `services/rag_service.py` loads the PDF (R2, or `file_path` for old folder-scan rows) → skips unchanged files (same `file_hash`, status `completed`: only re-syncs Neo4j) → splits pages into 800-char chunks → embeds them in one batch → replaces the document's chunks in `documents_chunk` (text, page, `embedding`, `file_hash`, access fields) → `graph_service.sync_document_to_graph` (document, chunks, topics, LLM-extracted entities and relations, each with access fields). A Neo4j failure is stored as `graph_sync_status: failed` without failing ingestion.

*Read path (`/api/rag/ask`):* greeting check (`intent_service`, answered without RAG) → `query_router` (entities named in the question, found via the Neo4j full-text index `entity_key_fulltext`, decide the route: `vector` · `vector+entity` · `vector+entity+facts` for relationship questions) → `retrieval_service` (`$vectorSearch` **and** a `$text` keyword search, both with `build_document_filter(ctx)`, fused with reciprocal rank fusion; plus Neo4j topic/entity candidates loaded from Mongo with the same filter; graph facts kept only if their evidence chunk passes it; at most 5 chunks per document) → **follow-up fallback**: if the result is weak and the question belongs to a conversation, retry once with the last 2 questions of that conversation → `rerank_service` (cross-encoder scores up to 50 permitted chunks, keeps the top 10; abstains below `RERANK_MIN_SCORE`; scores go to the audit log only) → `llm_service` (NVIDIA, then Groq; cites `[Source: file, Page: N]`) → sources are dropped if the model abstained, and narrowed to the documents the answer names → audit `rag.ask` → `chat_service.save_chat_turn`.

Changing a document's access updates its chunks and its Neo4j nodes; deleting a document deletes its R2 file, record, chunks and Neo4j data.

**One-time setup per Atlas cluster.** The vector index must be able to filter on the access fields:

```bash
python -m scripts.ensure_vector_index            # preview
python -m scripts.ensure_vector_index --apply    # create/update `vector_index` (wait for READY)
python -m scripts.sync_chunk_access --apply      # backfill access fields on chunks made before the org model
```

Heavy packages (LangChain, sentence-transformers, torch) are imported only when first used, so the API and the test-suite start without them; `pip install -r requirements.txt` installs them (use the CPU torch wheel: `pip install torch --index-url https://download.pytorch.org/whl/cpu` first).

### Chat history (signed in, own conversations only)

| Method | Path | Description |
|---|---|---|
| GET | `/api/chat/conversations` | The caller's conversations, newest first: `conversation_id`, `title` (first 40 chars of the first question), `num`, `created_at`, `updated_at` |
| GET | `/api/chat/conversations/{conversation_id}` | One conversation with its messages; 404 if it is not the caller's |
| DELETE | `/api/chat/conversations/{conversation_id}` | Delete one of the caller's conversations; 404 otherwise |

Conversations are created by `/api/rag/ask` (no separate create endpoint).

### Admin dashboard (`users.manage`)

| Method | Path | Description |
|---|---|---|
| GET | `/admin/dashboard` | `stats{total_users, users_added_this_month, blocked_users, indexed_documents, documents_classified, daily_rag_queries (rag.ask audit rows since 00:00 UTC), avg_latency_ms: null, security_status: null}` and `activity[]` (latest 5 user/document events) |

### Audit (`audit.read`)

| Method | Path | Description |
|---|---|---|
| GET | `/audit-logs?page&page_size&action&actor` | Admin change history, newest first: time, actor name, action, target (before/after payloads are not exposed). Optional filters: `action` = exact action (e.g. `user.create`); `actor` = part of the actor's name or email, case-insensitive (`system` also matches system actions). `total` counts filtered rows; `actions` lists every recorded action (for the UI dropdown) |

### Users (`users.manage`)

| Method | Path | Description |
|---|---|---|
| POST | `/users` | Create (role must belong to the department; password 12–72 chars) |
| GET | `/users?page&page_size&department_code&role_code&status` | Paginated list (`page_size` ≤ 100) |
| GET / PUT / DELETE | `/users/{user_uuid}` | Read / change name, department, role, status / delete. Blocks self-lockout and removing the last administrator |

### Documents

| Method | Path | Permission | Description |
|---|---|---|---|
| GET | `/api/documents/` | signed in | Documents the caller may see (managers see all metadata, never content) |
| PATCH | `/api/documents/{uuid}/access` | `documents.manage` | Set owner department, classification, explicit grants |
| DELETE | `/api/documents/{uuid}` | `documents.manage` | Delete the stored PDF (R2) first, then the record and its chunks, then its Neo4j data (a graph error is logged, not raised) |

The legacy folder-scan endpoints (`/scan-folder`, `/scan-and-ingest`) and their service functions were removed.

**Convention for new endpoints:** prefix with `/api/v1/`, plural nouns, `kebab-case` paths, `snake_case` JSON. Current routes are unversioned; move them under `/api/v1` in one PR together with the frontend.

### Error format

FastAPI default: `{"detail": "<message>"}`. Rules:

- Login failures always say `Invalid email or password` (no user enumeration).
- Access-denied on content must not confirm the content exists — see §6.
- Never put stack traces, file paths, query text or Mongo errors in responses.

---

## 5. Data model

Implemented collections: `departments`, `roles`, `users`, `documents`, `documents_chunk`, `chat_conversations`, `audit_log` (legacy `admins`, `employee` are read only by the migration script). Entities and relations live in **Neo4j**, not Mongo. Still to build from the target model: `summaries`, `eval_runs`, a full query audit.

| Collection | Fields (implemented) |
|---|---|
| `departments` | `department_uuid`, `code` (unique), `name`, `status` |
| `roles` | `role_uuid`, `code` (unique), `name`, `department_code`, `clearance`, `permissions[]`, `status` |
| `users` | `user_uuid`, `name`, `email` (unique), `password_hash`, `department_code`, `role_code`, `status`, `project_ids[]` (project gate, set by `scripts/assign_project_access.py`), `created_at`, `updated_at` |
| `documents` | `document_uuid`, `document_name`, `object_key` (internal, R2 key `documents/<uuid>.pdf`), `content_hash` (SHA-256, unique when present), `size_bytes`, `page_count`, `pdf_metadata{title, author, created_at}`, `uploaded_by`, `department_code` (owner), `classification`, `access{departments[], roles[], users[]}`, `needs_classification`, `status` (`uploaded` → `processing` → `completed` \| `failed`), `ingestion_error`, `file_hash`, `chunk_count`, `processed_at`, `graph_sync_status` (`indexed` \| `failed`), `graph_sync_error`, `last_update`; project gate: `project_gated`, `project_ids[]`, `project_exempt_roles[]`. Legacy folder-scan rows have `file_path` (internal) instead of `object_key` |
| `documents_chunk` | `chunk_uuid` (unique), `document_uuid`, `text`, `source`, `page`, `file_hash`, `embedding[384]`, `created_at`, plus a copy of the access fields: `classification`, `department_code`, `access{…}`, `allowed_roles`/`allowed_departments`/`allowed_users` (older flat copies), and the project-gate fields when the document has them. Indexes: Atlas `vector_index` (with filter fields), `$text` index `chunk_text_search` |
| `chat_conversations` | `conversation_id` (unique), `user_uuid`, `title`, `num`, `messages[{role, content, sources, created_at}]`, `created_at`, `updated_at` |
| `audit_log` | `ts`, `actor_uuid`, `action`, `target`, `before`, `after`. Actions include admin changes, `document.upload`, `document.view`, `rag.ask` (`after`: question, route, chunk/fact counts, cited document ids, rerank summary, abstention reason, history used) and `rag.index.sync` |

Target model for the remaining collections (change it, but record why):

| Collection | Key fields |
|---|---|
| `users` (later) | `project_ids[]`, `manager_id`, `level` |
| `documents` (later) | `doc_type`, `status`, `trust_tier`, `version`, `supersedes`, `owner_id`, `valid_from`, `valid_to`, `validation{checks[], approved_by, approved_at}`, `content_hash` |
| `chunks` (later) | `doc_version`, `context_prefix`, `position{section}`, `status` |
| `summaries` | `level`, `entity_ids[]`, `text`, `source_doc_ids[]`, `access{…}` |
| `audit_log` (queries) | `ts`, `user_id`, `query`, `method`, `retrieved_chunk_ids[]`, `filtered_out_count`, `guard_flags[]`, `answer_id` |
| `eval_runs` | `config`, `question_id`, `answer`, `scores{}`, `latency_ms`, `cost` |

**Org model.** One user = one department + one job role; a role belongs to exactly one department. Cross-department access comes from document grants, not extra roles. The org tree is seeded from `Documents/orgChart.docx` (6 departments, 19 roles incl. an added IT Manager); each role has a `clearance` (highest classification readable by default) and `permissions[]` (`users.manage`, `org.manage`, `documents.manage`, `documents.approve`, `audit.read`).

**Visibility rule** (`services/access/policy.py`, used by every document query):

| Classification | Visible when |
|---|---|
| `public`, `internal` | any active user |
| `confidential` | explicit grant, **or** same department as the owner and role clearance ≥ confidential |
| `restricted` | explicit grant only (user, role or department in `access`) |

Missing or unknown classification is treated as `restricted`. Admin permissions grant management, not extra reading rights.

Conventions:

- Public identifiers are UUID strings (`*_uuid`); Mongo `_id` never leaves the backend.
- All timestamps are **UTC, timezone-aware**; fields `created_at`, `updated_at`.
- Every query path has an index; unique constraints live in `database/connection.py → create_indexes()`.
- Access fields on `chunks`/`summaries` must be in the vector index's **filter fields** so filtering happens inside `$vectorSearch`.

---

## 6. Security standards

### Access control

- Classification levels: `public`, `internal`, `confidential`, `restricted` (project membership for need-to-know comes later).
- **One function builds the access filter** from the user's *freshly loaded* record. Every retrieval (vector, BM25, graph `$graphLookup`, summaries) and every entry point (REST, chat, MCP) uses it. No other code decides visibility.
- **Pre-filter, never post-filter.** Filtering top-k afterwards both leaks (via counts/latency) and starves recall.
- **Tokens carry identity only**, not permissions. Permissions are re-read from the DB each request so revocation is immediate.
- Derived data (edges, community summaries) gets access rules no broader than its sources; the rule chosen is recorded in the decision log.

### Leak paths every feature must consider

Direct/rephrased questions · aggregates ("how many projects are over budget?") · inference from public + restricted · confirming existence · citations, titles, filenames · shared caches and chat history · graph neighbours/attributes/summaries · error messages · prompt-injection inside documents.

### Prompt injection

A system prompt is not a defence. Document text is **data**: scan at ingestion (validation pipeline), keep it delimited in prompts, and rely on the access filter — the model can only reveal what it was given.

### General

- Validate at the boundary with Pydantic (`extra="forbid"`, length limits, enums for roles/departments/status).
- Passwords: bcrypt, 72-byte cap enforced, never logged or returned.
- Original PDFs live in a **private** R2 bucket (no public r2.dev URL, no custom domain). Only the backend holds the keys; the browser gets 5-minute presigned links, issued after `can_view`. Object keys are built from the UUID, never from the uploaded file name.
- Uploads are validated on the server (size, `%PDF-` header, readable, not password-protected); the frontend check is UX only.
- CORS: explicit origin allow-list from config — no `*` with credentials.
- Rate-limit login and chat endpoints before production.
- The audit log contains user queries; treat it as **confidential** (restricted read access, retention policy).

---

## 7. Coding standards

- **Style:** PEP 8, formatted with `ruff format`, linted with `ruff check`. Type hints on all function signatures.
- **Naming:** `snake_case` functions/variables, `PascalCase` models, `UPPER_SNAKE` constants.
- **Docstrings:** one line saying *why/what*, not restating the code.
- **Config:** read env vars in one place (`utils/security.py` today → a `config.py` settings module); no `os.getenv` scattered through services.
- **Logging:** use `logging`, not `print`. Never log secrets, tokens, passwords or full document text.
- **No dead code:** remove debug scripts and commented-out blocks before merging.
- **Dependencies:** pin versions in `requirements.txt`; add a dependency only when the stdlib or an existing one can't do it.

---

## 8. Testing

```bash
pip install -r requirements-dev.txt
python -m pytest -q          # uses mongomock: no MongoDB needed
```

Current suites in `backend/tests/`:

- `test_policy.py` — access matrix (classification × owner dept × grant type × clearance); `can_view` and `build_document_filter` must agree on every case.
- `test_project_gate.py` — project gate in `can_view` and the Mongo filter.
- `test_api.py` — login, permissions, role/department validation, blocked-user and role-change effect on the next request, last-admin protections, end-to-end document visibility and revocation.
- `test_documents_upload.py` — upload validation (size, type, PDF checks), duplicates, R2 clean-up, view-URL access.
- `test_assign_document_access.py` — the manifest-based access script.
- `test_rag.py` — ingestion and `/api/rag/ask` behaviour, permission checks on document endpoints.
- `test_router.py` — query router rules and retrieval plans.
- `test_rerank.py` — reranking, low-confidence abstention, fallbacks.
- `test_graph.py` — Neo4j sync, access copies, graph facts filtered by permissions.
- `test_review_findings.py` — regression tests for issues found in code review (incl. which routes require which permission).
- `test_migration.py` — dry run writes nothing, mapping, fail-closed rejects, old passwords still work, idempotent.

Not covered yet: `sync_all_documents` / `POST /api/documents/sync-index` and the chat-history routes.

Rules:

- Tests never touch the dev/prod database (`MONGODB_URI=mongomock://…` is set in `conftest.py`).
- Every bug fix adds a regression test; every found leak adds a red-team case.
- Eval runs (correctness, faithfulness, recall@k, latency, cost) will be stored in `eval_runs` with their config so results are reproducible.

---

## 9. Known gaps

| Area | Issue |
|---|---|
| Auth | No login rate-limiting, no token revocation list (blocking a user does take effect immediately), HS256 shared secret |
| Auth | `UserCreate` accepts passwords of 6+ characters; the rule in this file is 12–72 |
| RAG | Hybrid (vector + `$text` keyword, RRF) + graph retrieval with a rule-based router and cross-encoder rerank; no multi-hop/aggregate graph queries or summaries yet; no input (prompt-injection) or output guard; uses LangChain wrappers for the LLMs, embeddings and splitter, which the brief asks to avoid in the baseline (log what they hide before keeping them); `AskQuestionRequest` has no `extra="forbid"` |
| Documents | No versioning, approval workflow or validation pipeline yet (the `archived`/`quarantined`/`draft` states are checked by sync but never set); scanned (image-only) PDFs are stored but not indexed (no OCR); a new upload is ingested as `internal` before an admin classifies it, so every user can retrieve it until then; `delete_document` deletes the record before the chunks, so a failure in between can leave searchable chunks with no record; `document_service.py` still has an unused `timedelta` import and the unused `DOCUMENTS_ROOT` block |
| Ingestion | Upload and `sync-index` run inside the HTTP request (no job queue); sync downloads every PDF from R2 to compare hashes; MongoDB and Neo4j writes are not atomic (a graph failure is recorded, then fixed by re-sync or `scripts/resync_graph.py`) |
| Audit | Admin changes and `rag.ask` are logged; retrieved chunk ids and guard flags are not; the log is an ordinary collection (not tamper-evident, no retention) |
| Org | Roles/departments cannot be deleted (deactivate only); `documents.approve` is stored but not enforced yet |
| API | Routes are not versioned under `/api/v1` yet |
| Ops | Dependencies are unpinned; no CI, no Docker; health check is only `GET /` |
