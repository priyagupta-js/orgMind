"""Turn on the project gate: store each user's projects and each project document's projects in MongoDB.

    python -m scripts.assign_project_access                    # dry run: prints the plan, writes nothing
    python -m scripts.assign_project_access --apply            # applies it (users, documents and their chunks)

    # Change one user's projects only (e.g. remove Sneha from COBALT), nothing else is touched:
    python -m scripts.assign_project_access --apply --set-user-projects sneha.patil@nexora-tech.example=ATLAS
    python -m scripts.assign_project_access --apply --set-user-projects someone@nexora-tech.example=      # no projects

Reads the same files as scripts/assign_document_access.py (scripts/data/documents_manifest.csv and users.csv):
- users.csv `project_ids` (ATLAS|COBALT)            -> users.project_ids
- manifest `project_ids`                            -> documents/chunks: project_gated, project_ids
- manifest `project_gate_exempt_roles` (role names) -> documents/chunks: project_exempt_roles (role codes)

services/access/policy.py then hides a gated document from anyone who is not in one of its projects
and not in an exempt role. Documents without project_ids get project_gated=False (no change for them).
Role/department/clearance grants are not touched. Safe to re-run.

Before the first --apply, add the new filter fields to the Atlas vector index:
    python -m scripts.ensure_vector_index --apply      (wait until the index is READY)
"""

import argparse
import sys
from pathlib import Path

from database.connection import client, documents_chunk_collection, documents_collection, users_collection
from scripts.assign_document_access import (
    DEFAULT_MANIFEST, DEFAULT_USERS, Resolver, _match_documents, _read_csv, _split,
)

#-------------------------------------------------------------------------------------

def _projects(value) -> list:
    return sorted({p.upper() for p in _split(value)})


def _row_value(row: dict, name: str):
    """Column value with a case-insensitive header match (users.csv has `User_id`)."""
    for key, value in row.items():
        if (key or "").strip().lower() == name:
            return value
    return None


def _user_plan(users_sheet: list, only: dict | None) -> tuple:
    """Return (changes, missing): changes = [(email, old, new)]."""

    wanted = only if only is not None else {
        (_row_value(r, "email") or "").strip().lower(): _projects(_row_value(r, "project_ids"))
        for r in users_sheet if _row_value(r, "email")
    }

    changes, missing = [], []
    for email, projects in wanted.items():
        # `email` is projected too: a user without project_ids would otherwise come back as {} (falsy).
        user = users_collection.find_one({"email": email}, {"_id": 0, "email": 1, "project_ids": 1})
        if not user:
            missing.append(email)
            continue
        old = sorted(user.get("project_ids") or [])
        if old != projects or "project_ids" not in user:
            changes.append((email, old, projects))
    return changes, missing


def _document_plan(manifest: list, resolver: Resolver) -> tuple:
    """Return (changes, warnings): changes = [(document, fields)]."""

    pairs, _, _ = _match_documents(manifest)
    changes, warnings = [], []

    for row, document in pairs:
        projects = _projects(row.get("project_ids"))
        exempt = []
        for name in _split(row.get("project_gate_exempt_roles")):
            try:
                exempt.append(resolver.role(name))
            except ValueError as err:
                # Fail closed: the gate still applies, just without this exemption.
                warnings.append(f"{document['document_name']}: exempt role skipped ({err})")

        fields = {
            "project_gated": bool(projects),
            "project_ids": projects,
            "project_exempt_roles": sorted(set(exempt)) if projects else [],
        }
        current = documents_collection.find_one(
            {"document_uuid": document["document_uuid"]},
            {"_id": 0, "project_gated": 1, "project_ids": 1, "project_exempt_roles": 1},
        ) or {}
        stale_chunks = documents_chunk_collection.count_documents({
            "document_uuid": document["document_uuid"],
            "$or": [{k: {"$ne": v}} for k, v in fields.items()],
        })
        if any(current.get(k) != v for k, v in fields.items()) or stale_chunks:
            changes.append((document, fields))
    return changes, warnings


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="Write the changes (default: dry run).")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--users", type=Path, default=DEFAULT_USERS)
    parser.add_argument("--set-user-projects", action="append", metavar="EMAIL=P1,P2",
                        help="Only set these users' projects (repeatable); documents are not touched.")
    args = parser.parse_args()

    client.admin.command("ping")

    only = None
    if args.set_user_projects:
        only = {}
        for item in args.set_user_projects:
            if "=" not in item:
                sys.exit(f"--set-user-projects must be EMAIL=P1,P2 (got {item!r})")
            email, projects = item.split("=", 1)
            only[email.strip().lower()] = _projects(projects.replace(",", "|"))

    for path in (args.users,) if only is not None else (args.manifest, args.users):
        if not path.exists():
            sys.exit(f"CSV not found: {path}")

    users_sheet = _read_csv(args.users) if only is None else []
    user_changes, missing_users = _user_plan(users_sheet, only)

    doc_changes, warnings = [], []
    if only is None:
        resolver = Resolver(users_sheet)
        if not resolver.roles:
            sys.exit("The `roles` collection is empty. Start the backend once (it seeds the org) and re-run.")
        doc_changes, warnings = _document_plan(_read_csv(args.manifest), resolver)

    print(f"Mode: {'APPLY' if args.apply else 'DRY RUN'}")
    print(f"Users to update: {len(user_changes)} | users not found: {len(missing_users)} | "
          f"documents to update: {len(doc_changes)}\n")

    for email, old, new in user_changes:
        print(f"  user {email}: {old or '-'} -> {new or '-'}")
    for email in missing_users:
        print(f"  ? user {email}: not in `users` (skipped)")
    for document, fields in doc_changes:
        gate = (f"gated to {fields['project_ids']}, exempt {fields['project_exempt_roles'] or '-'}"
                if fields["project_gated"] else "not gated")
        print(f"  doc  {document['document_name']}: {gate}")
    for line in warnings:
        print(f"  * {line}")

    if not args.apply:
        print("\nNothing written. Re-run with --apply.")
        return

    for email, _, new in user_changes:
        users_collection.update_one({"email": email}, {"$set": {"project_ids": new}})
    for document, fields in doc_changes:
        documents_collection.update_one({"document_uuid": document["document_uuid"]}, {"$set": fields})
        documents_chunk_collection.update_many({"document_uuid": document["document_uuid"]}, {"$set": fields})

    print(f"\nDone. Updated {len(user_changes)} user(s) and {len(doc_changes)} document(s) with their chunks. "
          "Takes effect on the next request (no restart or re-login needed).")


if __name__ == "__main__":
    main()
