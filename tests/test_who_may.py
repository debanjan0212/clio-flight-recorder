"""Who may write, who may read, and whose runs they see."""

import pytest


def test_only_the_agent_service_writes(clio, keycloak, agents):
    step = {"run_id": "r-1", "tenant": "acme", "actor": "u-1", "kind": "asked", "text": "hello"}
    assert clio.post("/v1/events", json=step).status_code == 401
    for group in ("admin", "read"):
        person = keycloak.bearer(groups=[group], tenant="acme")
        assert clio.post("/v1/events", json=step, headers=person).json()["error"]["code"] == "services_only"
    assert clio.post("/v1/events", json=step, headers=keycloak.bearer(azp="some-other-service")).status_code == 401
    assert clio.post("/v1/events", json=step, headers=agents).status_code == 201


def test_reading_needs_a_token(clio, whole_run):
    whole_run()
    assert clio.get("/v1/runs").status_code == 401
    assert clio.get("/v1/runs/r-1").status_code == 401
    assert clio.get("/healthz").status_code == 200 and clio.get("/readyz").status_code == 200


def test_a_person_sees_their_own_tenants_runs_and_nobody_elses(clio, keycloak, whole_run):
    whole_run("r-acme", tenant="acme")
    whole_run("r-globex", tenant="globex", question="Is the queue backed up?")
    acme = keycloak.bearer(groups=["read"], tenant="acme")
    assert [run["id"] for run in clio.get("/v1/runs", headers=acme).json()["runs"]] == ["r-acme"]
    assert clio.get("/v1/runs/r-acme", headers=acme).status_code == 200

    theirs = clio.get("/v1/runs/r-globex", headers=acme)
    missing = clio.get("/v1/runs/r-does-not-exist", headers=acme)
    assert theirs.status_code == missing.status_code == 404
    assert theirs.json() == missing.json(), "another tenant's run and a run that does not exist look the same"

    pretending = acme | {"X-Aegis-Tenant": "globex"}
    assert clio.get("/v1/runs/r-globex", headers=pretending).status_code == 404, "a person cannot pick a tenant with a header"


def test_the_agent_service_reads_for_the_tenant_it_names(clio, agents, whole_run):
    whole_run("r-acme", tenant="acme")
    assert clio.get("/v1/runs/r-acme", headers=agents | {"X-Aegis-Tenant": "acme"}).status_code == 200
    assert clio.get("/v1/runs/r-acme", headers=agents | {"X-Aegis-Tenant": "globex"}).status_code == 404
    assert clio.get("/v1/runs", headers=agents | {"X-Aegis-Tenant": "Not A Tenant"}).json()["error"]["code"] == "bad_tenant"


def test_runs_come_newest_first_and_page_backwards(clio, keycloak, whole_run):
    for number in range(5):
        whole_run(f"r-{number}")
    reader = keycloak.bearer(groups=["read"], tenant="acme")
    first = clio.get("/v1/runs?limit=2", headers=reader).json()["runs"]
    assert [run["id"] for run in first] == ["r-4", "r-3"]
    older = clio.get("/v1/runs", params={"limit": 2, "before": first[-1]["started"]}, headers=reader).json()["runs"]
    assert [run["id"] for run in older] == ["r-2", "r-1"]
    assert clio.get("/v1/runs?limit=5000", headers=reader).status_code == 422


BAD_STEPS = {
    "not JSON": b"{not json",
    "a kind nobody defined": b'{"run_id": "r-1", "tenant": "acme", "actor": "ask", "kind": "deleted_everything"}',
    "a tenant with a path in it": b'{"run_id": "r-1", "tenant": "acme/../globex", "actor": "ask", "kind": "asked"}',
    "no run id": b'{"tenant": "acme", "actor": "ask", "kind": "asked"}',
    "a run id with a path in it": b'{"run_id": "../r-1", "tenant": "acme", "actor": "ask", "kind": "asked"}',
    "a run id PostgreSQL cannot store": b'{"run_id": "r\\u00001", "tenant": "acme", "actor": "ask", "kind": "asked"}',
}


@pytest.mark.parametrize("why", BAD_STEPS)
def test_bad_step(why, clio, agents):
    refused = clio.post("/v1/events", content=BAD_STEPS[why], headers=agents)
    assert refused.status_code == 400 and refused.json()["error"]["code"] == "bad_event"


def test_a_step_larger_than_the_limit_is_refused(clio, agents):
    step = {"run_id": "r-1", "tenant": "acme", "actor": "u-1", "kind": "asked", "text": "x" * 300_000}
    assert clio.post("/v1/events", json=step, headers=agents).json()["error"]["code"] == "event_too_large"


def test_a_run_id_that_could_never_exist_is_simply_not_found(clio, keycloak):
    reader = keycloak.bearer(groups=["read"], tenant="acme")
    for strange in ("r%001", "a" * 65, "r-1;DROP TABLE runs"):
        assert clio.get(f"/v1/runs/{strange}", headers=reader).status_code == 404
