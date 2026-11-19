"""Project gate: `can_view` and `build_document_filter` must agree, and the gate only ever narrows access."""

import itertools

import mongomock
import pytest

from services.access.policy import UserContext, build_document_filter, can_view


def ctx(role="DEVELOPER", projects=()):
    return UserContext("u1", "n", "e@x", "IT", role, role, "internal", frozenset(), frozenset(projects))


GATES = {
    "no_field": {},
    "not_gated": {"project_gated": False, "project_ids": [], "project_exempt_roles": []},
    "atlas": {"project_gated": True, "project_ids": ["ATLAS"], "project_exempt_roles": ["CEO"]},
    "beacon": {"project_gated": True, "project_ids": ["BEACON"], "project_exempt_roles": ["CEO"]},
    "atlas_or_beacon": {"project_gated": True, "project_ids": ["ATLAS", "BEACON"], "project_exempt_roles": []},
}
USERS = {
    "dev_atlas": ctx(projects=["ATLAS"]),
    "dev_none": ctx(),
    "dev_beacon_cobalt": ctx(projects=["BEACON", "COBALT"]),
    "ceo_none": ctx(role="CEO"),
}
ROLE_GRANT = {"classification": "confidential", "department_code": "SALES", "access": {"roles": ["DEVELOPER", "CEO"]}}


def expected(gate, user):
    doc = GATES[gate]
    if not doc.get("project_gated"):
        return True
    if user.role_code in doc["project_exempt_roles"]:
        return True
    return bool(set(doc["project_ids"]) & set(user.project_ids))


@pytest.mark.parametrize("gate,user_key", list(itertools.product(GATES, USERS)))
def test_project_gate_matrix(gate, user_key):
    user = USERS[user_key]
    doc = {"document_uuid": "d", **ROLE_GRANT, **GATES[gate]}
    collection = mongomock.MongoClient().db.docs
    collection.insert_one(dict(doc))

    in_python = can_view(user, doc)
    in_mongo = collection.count_documents(build_document_filter(user)) == 1

    assert in_python == in_mongo, "can_view and build_document_filter disagree"
    assert in_python == expected(gate, user)


def test_gate_never_widens_access():
    """A project member without a role grant still cannot read a restricted project document."""
    doc = {"classification": "restricted", "department_code": "FIN", "access": {"roles": ["CEO"]},
           **GATES["atlas"]}
    assert can_view(ctx(projects=["ATLAS"]), doc) is False
