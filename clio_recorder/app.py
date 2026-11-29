"""The recorder's API. Only the agent service may write. People read their own tenant's runs.

POST /v1/events        add one step to a run                (a listed service)
GET  /v1/runs          a tenant's runs, newest first        (admin or read, own tenant)
GET  /v1/runs/{id}     one run, every step, and "intact"    (admin or read, own tenant)
"""

from __future__ import annotations

import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime

from aegis_contracts import Caller, Event
from aegis_contracts.identity import Door, NotAllowed
from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from .store import Conflict, Store

log = logging.getLogger("clio")
MAX_EVENT_BYTES = 256_000
RUN_ID = r"^[A-Za-z0-9_-]{1,64}$"


class Refused(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        self.status, self.code, self.message = status, code, message


def create_app(store: Store | None = None, door: Door | None = None) -> FastAPI:
    door = door or Door.from_environment()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.store = store or Store(os.environ.get("CLIO_DATABASE_URL", ""))
        yield
        if store is None:
            app.state.store.close()

    app = FastAPI(title="clio-flight-recorder", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(Refused)
    async def refused(_: Request, why: Refused) -> JSONResponse:
        return JSONResponse({"error": {"code": why.code, "message": why.message}}, status_code=why.status)

    def caller_of(request: Request) -> Caller:
        try:
            return door.caller(request.headers.get("authorization"), request.client.host if request.client else None)
        except NotAllowed as why:
            log.warning("refused a caller: %s", why)
            raise Refused(401, "not_signed_in", "a valid sign-in token is required") from why

    def tenant_of(request: Request, caller: Caller) -> str:
        try:
            return door.tenant(caller, request.headers.get("x-aegis-tenant"))
        except NotAllowed as why:
            raise Refused(400, "bad_tenant", str(why)) from why

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz(request: Request) -> dict:
        request.app.state.store.ready()  # raises, and so answers 500, when the database cannot be reached
        return {"status": "ready"}

    @app.post("/v1/events", status_code=201)
    async def add(request: Request, caller: Caller = Depends(caller_of)) -> dict:  # noqa: B008 - FastAPI's way
        if caller.role != "service":
            raise Refused(403, "services_only", "only the agent service writes to the record")
        raw = b""
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > MAX_EVENT_BYTES:
                raise Refused(413, "event_too_large", f"one step may be at most {MAX_EVENT_BYTES} bytes")
        try:
            event = Event.model_validate_json(raw)
        except ValidationError as why:
            raise Refused(
                400, "bad_event", f"not a valid step: {why.error_count()} problem(s), first: {why.errors()[0]['msg']}"
            ) from why
        if not re.match(RUN_ID, event.run_id):
            raise Refused(400, "bad_event", "a run id is 1 to 64 letters, digits, '-' or '_'")
        try:
            stored = request.app.state.store.append(event)
        except Conflict as why:
            raise Refused(409, "does_not_fit", str(why)) from why
        return stored.model_dump(mode="json")

    @app.get("/v1/runs")
    def runs(
        request: Request,
        caller: Caller = Depends(caller_of),  # noqa: B008
        limit: int = Query(default=50, ge=1, le=200),
        before: datetime | None = None,
    ) -> dict:
        found = request.app.state.store.runs(tenant_of(request, caller), limit, before)
        return {"runs": [run.model_dump(mode="json") for run in found]}

    @app.get("/v1/runs/{run_id}")
    def run(request: Request, run_id: str, caller: Caller = Depends(caller_of)) -> dict:  # noqa: B008
        tenant = tenant_of(request, caller)
        found = request.app.state.store.run(tenant, run_id) if re.match(RUN_ID, run_id) else None
        if found is None:
            # The same answer whether the run does not exist or belongs to another tenant.
            raise Refused(404, "no_such_run", "no such run")
        one, events, intact = found
        return {
            "run": one.model_dump(mode="json"),
            "events": [event.model_dump(mode="json") for event in events],
            "intact": intact,
        }

    return app
