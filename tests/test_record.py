"""What the record keeps, in what order, and how it shows that someone edited it."""

import json
import threading

import pytest

from clio_recorder.store import Store
from tests.conftest import IN_OUR_SCHEMA


def test_steps_are_numbered_and_timed_by_the_recorder_not_the_sender(clio, agents):
    step = {"run_id": "r-1", "tenant": "acme", "actor": "u-1", "kind": "asked", "text": "Why is checkout slow?"}
    stored = clio.post("/v1/events", json=step | {"seq": 99, "time": "1999-01-01T00:00:00Z"}, headers=agents)
    assert stored.status_code == 201
    assert stored.json()["seq"] == 1 and stored.json()["time"].startswith("20"), "the sender's number and time are ignored"


def test_a_run_goes_from_asked_to_done_and_keeps_the_answer(clio, keycloak, whole_run):
    whole_run()
    reader = keycloak.bearer(groups=["read"], tenant="acme")
    found = clio.get("/v1/runs/r-1", headers=reader).json()
    assert found["intact"] is True
    assert [(e["seq"], e["kind"]) for e in found["events"]] == [(1, "asked"), (2, "tool_call"), (3, "tool_result"), (4, "answer")]
    assert found["events"][1]["data"] == {"tool": "kubernetes.list_pods"}
    run = found["run"]
    assert (run["status"], run["asked_by"], run["question"]) == ("done", "u-1", "Why is checkout slow?")
    assert run["answer"] == "One checkout pod keeps restarting." and run["finished"] >= run["started"]


def test_a_run_waits_for_a_person_and_a_no_go_closes_it(record, store):
    def status():
        return store.run("acme", "r-1")[0].status

    record("r-1", "asked", "Restart checkout", actor="u-1")
    record("r-1", "approval_wanted", "restart deployment checkout in shop", fingerprint="f" * 64)
    assert status() == "waiting_for_a_person"
    record("r-1", "decision", "go", actor="u-2", go=True)
    assert status() == "running"
    record("r-1", "approval_wanted", "restart deployment cart in shop")
    record("r-1", "decision", "not now", actor="u-2", go=False)
    assert status() == "refused"
    assert record("r-1", "say", "one more thing").status_code == 409, "a closed run takes no more steps"


DOES_NOT_FIT = {
    "a step for a run that was never started": [("r-9", "tool_call", "acme")],
    "a second start for the same run": [("r-1", "asked", "acme"), ("r-1", "asked", "acme")],
    "a step from another tenant": [("r-1", "asked", "acme"), ("r-1", "say", "globex")],
    "a step after the answer": [("r-1", "asked", "acme"), ("r-1", "answer", "acme"), ("r-1", "say", "acme")],
    "a step after an error": [("r-1", "asked", "acme"), ("r-1", "error", "acme"), ("r-1", "say", "acme")],
}


@pytest.mark.parametrize("why", DOES_NOT_FIT)
def test_does_not_fit(why, record):
    *before, last = DOES_NOT_FIT[why]
    for run_id, kind, tenant in before:
        assert record(run_id, kind, tenant=tenant).status_code == 201
    run_id, kind, tenant = last
    refused = record(run_id, kind, tenant=tenant)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "does_not_fit"


def test_a_secret_never_reaches_the_database(record, store):
    word = "p" * 24
    record("r-1", "asked", "check the database", actor="u-1")
    record("r-1", "tool_result", f"connect to postgres://app:{word}@db:5432/app failed, token={word}", env={"DB_PASSWORD": word})
    with store.pool.connection() as db:
        rows = db.execute("SELECT text, data FROM events").fetchall()
    assert word not in json.dumps(rows)
    assert "[secret removed]" in rows[1]["text"] and "[secret removed]" in rows[1]["data"]


def test_text_postgresql_cannot_hold_is_cleaned_instead_of_failing(record, store):
    record("r-1", "asked", "what is in this file", actor="u-1")
    assert record("r-1", "tool_result", "binary\x00junk", raw="a\x00b").status_code == 201
    stored = store.run("acme", "r-1")[1][1]
    assert stored.text == "binaryjunk" and stored.data == {"raw": "a\x00b"}


def tamper(store, sql):
    with store.pool.connection() as db:
        db.execute(sql)


EDITS = {
    "a step is reworded": "UPDATE events SET text = 'nothing was restarted' WHERE seq = 2",
    "a step's details are changed": "UPDATE events SET data = '{}' WHERE seq = 2",
    "a step is moved to another time": "UPDATE events SET time = time - interval '1 day' WHERE seq = 3",
    "a step is blamed on someone else": "UPDATE events SET actor = 'somebody-else' WHERE seq = 2",
    "a step is removed from the middle": "DELETE FROM events WHERE seq = 2",
    "the last step is cut off": "DELETE FROM events WHERE seq = 4",
    "two steps swap places": "UPDATE events SET seq = CASE seq WHEN 2 THEN 3 ELSE 2 END WHERE seq IN (2, 3)",
    "every step is removed": "DELETE FROM events",
}


@pytest.mark.parametrize("what", EDITS)
def test_an_edited_record_says_so(what, whole_run, store):
    whole_run()
    assert store.run("acme", "r-1")[2] is True
    tamper(store, "ALTER TABLE events DROP CONSTRAINT IF EXISTS events_pkey")  # so the swap is possible at all
    tamper(store, EDITS[what])
    assert store.run("acme", "r-1")[2] is False


def test_the_record_survives_clio_being_restarted(whole_run):
    whole_run()
    after_restart = Store(IN_OUR_SCHEMA)  # creating the tables again must be harmless
    try:
        run, events, intact = after_restart.run("acme", "r-1")
        assert (run.status, len(events), intact) == ("done", 4, True)
    finally:
        after_restart.close()


def test_steps_arriving_at_the_same_moment_still_get_one_unbroken_order(record, store):
    record("r-1", "asked", "do many things", actor="u-1")
    results = []
    threads = [
        threading.Thread(target=lambda n=n: results.append(record("r-1", "say", f"step {n}").status_code)) for n in range(25)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    run, events, intact = store.run("acme", "r-1")
    assert results == [201] * 25
    assert [event.seq for event in events] == list(range(1, 27)) and intact
