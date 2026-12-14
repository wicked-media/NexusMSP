"""Contract records and contract activity must respect the tenant boundary."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.models import ContractCreate
from app.routers import contracts as contracts_router
from app.services.activity_scope import recent_scoped_activity

TENANT_TECH = {
    "id": "tech-tenant-a",
    "name": "Tenant A technician",
    "role": "technician",
    "tenant_id": "tenant-a",
    "client_scope_mode": "restricted",
    "client_scope_ids": ["client-a"],
}
LOCAL_TECH = {
    "id": "tech-local",
    "name": "Legacy technician",
    "role": "technician",
    "client_scope_mode": "restricted",
    "client_scope_ids": ["client-a"],
}
ALLOWED_OPERATORS = {"$in", "$exists", "$nin", "$gte", "$lte"}


def _value(row: dict, path: str):
    current = row
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _matches(row: dict, query: dict | None) -> bool:
    for key, expected in (query or {}).items():
        if key == "$and":
            if not all(_matches(row, clause) for clause in expected):
                return False
            continue
        if key == "$or":
            if not any(_matches(row, clause) for clause in expected):
                return False
            continue
        if key.startswith("$"):
            return False
        actual = _value(row, key)
        if isinstance(expected, dict):
            operators = {operator for operator in expected if operator.startswith("$")}
            if operators - ALLOWED_OPERATORS:
                return False
            if "$in" in expected and actual not in expected["$in"]:
                return False
            if "$nin" in expected and actual in expected["$nin"]:
                return False
            if "$exists" in expected and (_value(row, key) is not None) != bool(expected["$exists"]):
                return False
            # Dates are stored as ISO strings, so a text compare orders them.
            if "$gte" in expected and (actual is None or str(actual) < str(expected["$gte"])):
                return False
            if "$lte" in expected and (actual is None or str(actual) > str(expected["$lte"])):
                return False
            continue
        if actual != expected:
            return False
    return True


class _Cursor:
    def __init__(self, rows):
        self.rows = list(rows)

    def sort(self, field, direction=1):
        self.rows.sort(key=lambda row: str(_value(row, field) or ""), reverse=direction < 0)
        return self

    async def to_list(self, limit):
        return [dict(row) for row in self.rows[:limit]]


class _Collection:
    def __init__(self, rows=None):
        self.rows = list(rows or [])

    def find(self, query=None, projection=None):
        return _Cursor([row for row in self.rows if _matches(row, query)])

    async def find_one(self, query, projection=None):
        for row in self.rows:
            if _matches(row, query):
                return dict(row)
        return None

    async def insert_one(self, doc):
        self.rows.append(dict(doc))

    async def update_one(self, query, update):
        for row in self.rows:
            if _matches(row, query):
                row.update(update.get("$set", {}))
                return SimpleNamespace(matched_count=1)
        return SimpleNamespace(matched_count=0)


def _db(contracts, clients=None, activity=None):
    return SimpleNamespace(
        contracts=_Collection(contracts),
        clients=_Collection(clients or []),
        tickets=_Collection([]),
        devices=_Collection([]),
        activity_logs=_Collection(activity or []),
    )


def test_tenant_bound_technician_sees_only_their_tenants_contract_work():
    """A tenant-bound feed shows its own contract work, and nothing else."""
    database = _db(
        contracts=[
            {"id": "contract-own", "client_id": "client-a", "tenant_id": "tenant-a"},
            {"id": "contract-legacy", "client_id": "client-a"},
            {"id": "contract-foreign", "client_id": "client-a", "tenant_id": "tenant-b"},
        ],
        activity=[
            {
                "id": "log-own",
                "tenant_id": "tenant-a",
                "entity_type": "contract",
                "entity_id": "contract-own",
                "action": "recurring_invoice_synced",
                "created_at": "2026-12-12T10:00:00+00:00",
            },
            {
                "id": "log-own-line-item",
                "tenant_id": "tenant-a",
                "entity_type": "contract_line_item",
                "entity_id": "line-own",
                "action": "created",
                "metadata": {"contract_id": "contract-own"},
                "created_at": "2026-12-12T09:50:00+00:00",
            },
            {
                "id": "log-foreign-contract",
                "tenant_id": "tenant-a",
                "entity_type": "contract",
                "entity_id": "contract-foreign",
                "action": "recurring_invoice_synced",
                "created_at": "2026-12-12T09:40:00+00:00",
            },
            {
                "id": "log-legacy-contract",
                "tenant_id": "tenant-a",
                "entity_type": "contract",
                "entity_id": "contract-legacy",
                "action": "recurring_invoice_created",
                "created_at": "2026-12-12T09:30:00+00:00",
            },
            {
                "id": "log-foreign-tenant-row",
                "tenant_id": "tenant-b",
                "entity_type": "contract",
                "entity_id": "contract-own",
                "action": "recurring_invoice_synced",
                "created_at": "2026-12-12T09:20:00+00:00",
            },
            {
                "id": "log-unmarked-row",
                "entity_type": "contract",
                "entity_id": "contract-own",
                "action": "recurring_invoice_synced",
                "created_at": "2026-12-12T09:10:00+00:00",
            },
        ],
    )

    rows = asyncio.run(recent_scoped_activity(database, TENANT_TECH, limit=8))

    assert [row["id"] for row in rows] == ["log-own", "log-own-line-item"]


def test_contract_lists_stay_in_the_tenant(monkeypatch):
    """The list, summary and renewal reads hide another tenant's contract rows."""
    soon = (datetime.now(timezone.utc) + timedelta(days=10)).strftime("%Y-%m-%d")
    database = _db(
        contracts=[
            {"id": "contract-own", "client_id": "client-a", "tenant_id": "tenant-a", "name": "Own", "status": "active", "value": 1000, "end_date": soon},
            {"id": "contract-foreign", "client_id": "client-a", "tenant_id": "tenant-b", "name": "Foreign", "status": "active", "value": 9999, "end_date": soon},
            {"id": "contract-legacy", "client_id": "client-a", "name": "Legacy", "status": "active", "value": 5000, "end_date": soon},
        ]
    )
    monkeypatch.setattr(contracts_router, "db", database)

    listed = asyncio.run(contracts_router.get_contracts(None, None, TENANT_TECH))
    assert [row["id"] for row in listed] == ["contract-own"]

    summary = asyncio.run(contracts_router.get_contracts_summary(TENANT_TECH))
    assert summary["total_active"] == 1
    assert summary["total_value"] == 1000

    alerts = asyncio.run(contracts_router.get_renewal_alerts(TENANT_TECH))
    assert {alert["contract_id"] for alert in alerts} == {"contract-own"}


def test_new_contract_records_the_clients_tenant(monkeypatch):
    database = _db(
        contracts=[],
        clients=[{"id": "client-a", "name": "Client A", "tenant_id": "tenant-a"}],
    )
    monkeypatch.setattr(contracts_router, "db", database)

    created = asyncio.run(
        contracts_router.create_contract(
            ContractCreate(client_id="client-a", name="Managed services", start_date="2026-01-01"),
            TENANT_TECH,
        )
    )

    assert created.tenant_id == "tenant-a"
    assert database.contracts.rows[0]["tenant_id"] == "tenant-a"


def test_new_contract_for_a_legacy_client_stays_in_the_local_partition(monkeypatch):
    """A client with no tenant marker must not produce a contract in another tenant."""
    database = _db(contracts=[], clients=[{"id": "client-a", "name": "Client A"}])
    monkeypatch.setattr(contracts_router, "db", database)

    asyncio.run(
        contracts_router.create_contract(
            ContractCreate(client_id="client-a", name="Managed services", start_date="2026-01-01"),
            LOCAL_TECH,
        )
    )

    assert database.contracts.rows[0]["tenant_id"] == "nexus-local"


def test_cross_tenant_contract_create_is_denied(monkeypatch):
    database = _db(
        contracts=[],
        clients=[{"id": "client-b", "name": "Client B", "tenant_id": "tenant-b"}],
    )
    monkeypatch.setattr(contracts_router, "db", database)
    caller = {**TENANT_TECH, "client_scope_ids": ["client-a", "client-b"]}

    with pytest.raises(HTTPException) as denied:
        asyncio.run(
            contracts_router.create_contract(
                ContractCreate(client_id="client-b", name="Other tenant", start_date="2026-01-01"),
                caller,
            )
        )

    assert denied.value.status_code == 404
    assert database.contracts.rows == []


def test_cross_tenant_reassignment_is_denied(monkeypatch):
    database = _db(
        contracts=[{"id": "contract-own", "client_id": "client-a", "tenant_id": "tenant-a"}],
        clients=[{"id": "client-b", "name": "Client B", "tenant_id": "tenant-b"}],
    )
    monkeypatch.setattr(contracts_router, "db", database)
    caller = {**TENANT_TECH, "client_scope_ids": ["client-a", "client-b"]}

    with pytest.raises(HTTPException) as denied:
        asyncio.run(contracts_router.update_contract("contract-own", {"client_id": "client-b"}, caller))

    assert denied.value.status_code == 404
    assert database.contracts.rows[0]["client_id"] == "client-a"


def test_line_item_read_follows_its_contract_tenant(monkeypatch):
    database = _db(
        contracts=[
            {"id": "contract-own", "client_id": "client-a", "tenant_id": "tenant-a"},
            {"id": "contract-foreign", "client_id": "client-a", "tenant_id": "tenant-b"},
        ]
    )
    database.line_items = _Collection([
        {"id": "line-own", "client_id": "client-a", "contract_id": "contract-own"},
        {"id": "line-foreign", "client_id": "client-a", "contract_id": "contract-foreign"},
    ])
    monkeypatch.setattr(contracts_router, "db", database)

    own = asyncio.run(contracts_router._line_item_or_404("line-own", TENANT_TECH))
    assert own["id"] == "line-own"

    with pytest.raises(HTTPException) as denied:
        asyncio.run(contracts_router._line_item_or_404("line-foreign", TENANT_TECH))
    assert denied.value.status_code == 404


def test_contract_read_keeps_the_tenant_boundary(monkeypatch):
    database = _db(
        contracts=[
            {"id": "contract-own", "client_id": "client-a", "tenant_id": "tenant-a"},
            # Same client, another tenant: client scope alone must not open it.
            {"id": "contract-foreign", "client_id": "client-a", "tenant_id": "tenant-b"},
            # A legacy contract with no marker belongs to the local partition.
            {"id": "contract-legacy", "client_id": "client-a"},
        ]
    )
    monkeypatch.setattr(contracts_router, "db", database)

    own = asyncio.run(contracts_router._contract_or_404("contract-own", TENANT_TECH))
    assert own["id"] == "contract-own"

    for hidden in ("contract-foreign", "contract-legacy"):
        with pytest.raises(HTTPException) as denied:
            asyncio.run(contracts_router._contract_or_404(hidden, TENANT_TECH))
        assert denied.value.status_code == 404

    legacy = asyncio.run(contracts_router._contract_or_404("contract-legacy", LOCAL_TECH))
    assert legacy["id"] == "contract-legacy"


def test_contract_update_cannot_rewrite_the_tenant(monkeypatch):
    database = _db(contracts=[{"id": "contract-own", "client_id": "client-a", "tenant_id": "tenant-a"}])
    monkeypatch.setattr(contracts_router, "db", database)

    asyncio.run(
        contracts_router.update_contract(
            "contract-own",
            {"tenant_id": "tenant-b", "name": "Renamed agreement"},
            TENANT_TECH,
        )
    )

    stored = database.contracts.rows[0]
    assert stored["tenant_id"] == "tenant-a"
    assert stored["name"] == "Renamed agreement"
