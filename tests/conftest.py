"""The tests run against a real PostgreSQL, inside a schema of their own that they empty before every test."""

import os

import psycopg
import pytest
from aegis_contracts.identity import Door
from aegis_contracts.testing import AUDIENCE, Provider
from fastapi.testclient import TestClient

from clio_recorder.app import create_app
from clio_recorder.store import Store

DATABASE = os.environ.get("CLIO_TEST_DATABASE", "postgresql://postgres@127.0.0.1:5432/postgres")
# Everything the tests create goes into this schema, so emptying it can never touch anything else in the database.
IN_OUR_SCHEMA = DATABASE + ("&" if "?" in DATABASE else "?") + "options=-csearch_path%3Dclio_test"


@pytest.fixture(scope="session")
def store():
    with psycopg.connect(DATABASE, autocommit=True) as db:
        db.execute("DROP SCHEMA IF EXISTS clio_test CASCADE")
        db.execute("CREATE SCHEMA clio_test")
    store = Store(IN_OUR_SCHEMA)
    yield store
    store.close()


@pytest.fixture(autouse=True)
def empty(store):
    with store.pool.connection() as db:
        db.execute("TRUNCATE events, runs")


@pytest.fixture(scope="session")
def keycloak():
    provider = Provider()
    yield provider
    provider.stop()


@pytest.fixture
def clio(store, keycloak):
    """clio with sign-in on, called from another machine, the way it runs on a cluster."""
    with TestClient(create_app(store, Door(keycloak.issuer, AUDIENCE)), client=("10.0.0.7", 40000)) as client:
        yield client


@pytest.fixture
def agents(keycloak):
    """The header the agent service sends."""
    return keycloak.bearer(azp="aegis-agents")


@pytest.fixture
def record(clio, agents):
    """Add one step the way the agent service does. Returns the response."""

    def add(run_id, kind, text="", tenant="acme", actor="ask", **data):
        step = {"run_id": run_id, "tenant": tenant, "actor": actor, "kind": kind, "text": text, "data": data}
        return clio.post("/v1/events", json=step, headers=agents)

    return add


@pytest.fixture
def whole_run(record):
    """A finished run: asked, one tool used, answered."""

    def run(run_id="r-1", tenant="acme", question="Why is checkout slow?"):
        record(run_id, "asked", question, tenant=tenant, actor="u-1")
        record(run_id, "tool_call", "list pods in shop", tenant=tenant, tool="kubernetes.list_pods")
        record(run_id, "tool_result", "3 pods, one restarting", tenant=tenant)
        record(run_id, "answer", "One checkout pod keeps restarting.", tenant=tenant)

    return run
