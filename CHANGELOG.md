# Changelog

## 0.1.0

- `POST /v1/events`, `GET /v1/runs`, `GET /v1/runs/{id}` on PostgreSQL.
- A hash chain per run, checked on every read and reported as `intact`.
- Secrets removed before anything is stored. Reads limited to the caller's tenant. Writes limited to the agent service.
