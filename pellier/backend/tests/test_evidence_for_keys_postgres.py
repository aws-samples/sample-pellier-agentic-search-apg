"""The batched evidence statement against the real schema.

Two keys with different row counts must not multiply each other's counts, and each key's record
must equal what a read of that key alone returns. Needs PostgreSQL: it runs with the other
``*_postgres`` modules, on the ``fresh_db`` cluster.
"""
from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Any, Dict

import psycopg
import pytest
from psycopg.rows import dict_row

from services import governed_execution as ge
from services.database import DatabaseService
from tests.fresh_cluster import Cluster, fresh_db  # noqa: F401  (fixture import)

CUSTOMER = "CUST-BATCHED"
APPLIED = {"status": "success", "credit_id": 1}
REPLAY = {"status": "success", "idempotent_replay": True}
REFUSED = {"status": "error", "message": "refused"}


class _ServiceDb:
    """``DatabaseService.fetch_all``, the code the queue route and Execute run, on one connection.

    Counts statements by connection checkout: the service opens one per ``fetch_all``.
    """

    def __init__(self, conn: psycopg.AsyncConnection) -> None:
        self.conn = conn
        self.statements = 0

    @asynccontextmanager
    async def get_connection(self):
        self.statements += 1
        yield self.conn

    fetch_all = DatabaseService.fetch_all


def _credit(conn: psycopg.Connection, label: str, cents: int) -> str:
    """One approved credit, written the way the schema's guard allows: under its review's key.

    The review covers a received return, as ``store_credits_require_approval`` requires.
    Returns the write key.
    """
    product = conn.execute(
        'SELECT "productId" FROM pellier.product_catalog ORDER BY "productId" LIMIT 1'
    ).fetchone()["productId"]
    order = conn.execute(
        "INSERT INTO pellier.orders (customer_id, product_id, amount_paid_cents, ship_to, "
        "return_status) VALUES (%s, %s, %s, 'Batched Street', 'received') RETURNING id",
        (CUSTOMER, product, cents)).fetchone()["id"]
    action_hash = label.encode().hex().ljust(64, "0")[:64]
    approval = conn.execute(
        "INSERT INTO pellier.approvals (customer_id, tool, args, status, action_hash, order_ids, "
        "requester_kind, decided_by, decided_at) VALUES (%s, 'give_store_credit', "
        "jsonb_build_object('customer_id', %s::text, 'amount_cents', %s::int, 'reason', %s::text), "
        "'approved', %s, ARRAY[%s]::bigint[], 'operator', 'batched', now()) RETURNING id",
        (CUSTOMER, CUSTOMER, cents, label, action_hash, order)).fetchone()["id"]
    key = f"operator-review:{approval}:{action_hash[:32]}"
    conn.execute("INSERT INTO pellier.store_credits (approval_id, customer_id, amount_cents, "
                 "reason, issued_by, idempotency_key) VALUES (%s, %s, %s, %s, 'nadia', %s)",
                 (approval, CUSTOMER, cents, label, key))
    return key


def _audit(conn: psycopg.Connection, key: str, caller: str, result: Dict[str, Any]) -> None:
    conn.execute("INSERT INTO pellier.tool_audit (session_id, tool, caller, args, result, "
                 "latency_ms) VALUES ('batched', 'give_store_credit', %s, %s::jsonb, %s::jsonb, 5)",
                 (caller, json.dumps({"idempotency_key": key}), json.dumps(result)))


@pytest.mark.asyncio
async def test_batched_counts_do_not_multiply_and_match_the_per_key_read(
        fresh_db: Cluster) -> None:  # noqa: F811
    with psycopg.connect(host=str(fresh_db.socket), port=5432, user="postgres",
                         dbname="postgres", row_factory=dict_row, autocommit=True) as conn:
        conn.execute("INSERT INTO pellier.customers (id, name, cognito_username) "
                     "VALUES (%s, 'Batched', 'batched')", (CUSTOMER,))
        three_key = _credit(conn, "three audits", 10000)
        _audit(conn, three_key, "gateway", REFUSED)
        _audit(conn, three_key, "nadia", APPLIED)
        _audit(conn, three_key, "gateway", REPLAY)
        one_key = _credit(conn, "one audit", 2500)
        _audit(conn, one_key, "gateway", APPLIED)
        _audit(conn, "k-refused-only", "gateway", REFUSED)

    keys = [three_key, one_key, "k-refused-only", "k-nothing"]
    async with await psycopg.AsyncConnection.connect(
            host=str(fresh_db.socket), port=5432, user="postgres", dbname="postgres",
            row_factory=dict_row, autocommit=True) as aconn:
        db = _ServiceDb(aconn)
        batch = await ge.evidence_for_keys(db, keys)
        assert db.statements == 1
        for key in keys:
            assert batch[key] == await ge.evidence_for_key(_ServiceDb(aconn), key)

    three, one = batch[three_key], batch[one_key]
    assert (three["creditRows"], three["auditRows"], three["appliedAuditRows"]) == (1, 3, 1)
    assert (three["amountCents"], three["auditCaller"]) == (10000, "nadia")
    assert three["lastResult"] == REPLAY
    assert three["auditIds"] == sorted(three["auditIds"]) and len(set(three["auditIds"])) == 3
    assert three["appliedAuditIds"] == [three["auditIds"][1]]
    assert all(record["readable"] for record in batch.values())
    assert (one["creditRows"], one["auditRows"], one["appliedAuditRows"]) == (1, 1, 1)
    assert one["amountCents"] == 2500
    refused = batch["k-refused-only"]
    assert (refused["creditRows"], refused["auditRows"], refused["appliedAuditRows"]) == (0, 1, 0)
    assert refused["auditCaller"] == "gateway" and refused["lastResult"] == REFUSED
    nothing = batch["k-nothing"]
    assert nothing["readable"] is True and nothing["creditRows"] == nothing["auditRows"] == 0
