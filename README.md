# OrgMind

A permission-aware question-answering system over a company's internal documents. An employee asks a question about the company; before answering, the system checks the employee's **department** and **role** against each document's classification and access grants, and answers only from documents that employee is allowed to read.


| Part | Stack | Details |
|---|---|---|
| Backend | FastAPI, MongoDB, Neo4j, Cloudflare R2 (PDF storage) | [backend/AGENTS.md](backend/AGENTS.md) |
| Frontend | Next.js 16, React 19, Tailwind CSS v4, `lucide-react` | [frontend/AGENTS.md](frontend/AGENTS.md) |
| Project guide | Architecture, rules, status | [AGENTS.md](AGENTS.md) |

## Screenshots

**Login** — every user signs in with email and password; the JWT carries only the user ID.

![OrgMind login page](docs/screenshots/login.png)

**Admin overview** — total users, indexed documents, daily RAG queries, recent activity, and the *Sync RAG Vector Index* button.

![OrgMind admin overview dashboard](docs/screenshots/admin-overview.png)

**Documents & RAG** — upload PDFs, then set owner department, classification and explicit access per document; filter by title, department, classification and access.

![OrgMind documents and RAG admin page](docs/screenshots/admin-documents.png)

## Quick start

Start the services **in this order**: Neo4j → backend → frontend.

> ⚠️ **Start Neo4j first.** On startup the backend connects to Neo4j and creates the graph constraints. If Neo4j is not running (or `NEO4J_*` in `backend/.env` is wrong), the backend **stops with an error and does not start**.

### 1. Start Neo4j

Use Neo4j Desktop, a local install, or Docker:

```bash
# Option A: Neo4j installed locally
neo4j start                 # check with: neo4j status

# Option B: Docker
docker run -d --name orgmind-neo4j -p 7474:7474 -p 7687:7687 \
  -e NEO4J_AUTH=neo4j/<your-password> neo4j:5
```

Wait until Neo4j is ready (browser at http://localhost:7474), and make sure `NEO4J_URI`, `NEO4J_USERNAME` and `NEO4J_PASSWORD` in `backend/.env` match it.

### 2. Start the backend

```bash
cd backend
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env        # fill in values — see backend/AGENTS.md
uvicorn main:app --reload --port 8000
```

You should see `Neo4j connected and graph constraints initialized.` in the log.

### 3. Start the frontend (new terminal)

```bash
cd frontend
npm ci
npm run dev                 # http://localhost:3000
```

API docs: http://127.0.0.1:8000/docs

**First users.** The admin is no longer created from `.env`. Create users (including the System Administrator) from `backend/scripts/data/users.csv`:

```bash
cd backend
python -m scripts.seed_users           # dry run
python -m scripts.seed_users --apply
```

## Admin portal

| Tab | What it does |
|---|---|
| Users | Create, edit, revoke/restore and delete users. Search by name or email, filter by department. Row actions are icons: edit (pencil), revoke (ban) / restore (rotate), delete (trash) |
| Organisation | Departments and roles, with clearance |
| Documents | Upload PDFs (stored privately in Cloudflare R2), set owner department, classification and explicit access. Explicit access is shown grouped as **Depts / Roles / Users**. Eye icon beside a title opens a **PDF preview** modal (close with X, Escape or the backdrop). Filters: title, owner department, classification, access department. Row actions: edit access (pencil), delete (trash) |
| Audit Logs | Admin change history, newest first. Each action has its own colour tag (create, upload, update, access update, view, delete, question). Filter by action and by actor name/email (server-side, works across pages) |

**Dates and times** use one compact format everywhere: `28 Oct 2026` with `08:08 PM` underneath (viewer's local time).

**PDF preview** asks the backend for a short-lived presigned link (`GET /api/documents/{uuid}/view-url`). The backend checks the caller may read the document and holds the storage credentials; the frontend never reads them.

## Checks

```bash
cd backend && pytest                  # backend tests (no Neo4j or MongoDB needed)
cd frontend && npm run lint && npm run build
```

## Naming note

These keep the old name on purpose, because renaming them would break existing data or integrations:

| Kept as is | Why |
|---|---|
| `DATABASE_NAME=company_brain`, `R2_BUCKET=company-brain-docs` | Renaming points the app at an empty database / missing bucket |
| MCP tool `ask_company_brain`, scope `company_brain.ask` | MCP clients and tokens already use these names |
| `services/company_brain_service.py`, `askCompanyBrain()` and similar code identifiers | Internal names; renaming touches imports and tests for no user-visible gain |
