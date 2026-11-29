# Security

The record is what you will look at when something went wrong. It has to be complete, private to its tenant, free of
secrets, and honest about whether it was changed.

## What it defends, and how it is tested

| Threat | The rule | Tested with |
|---|---|---|
| Someone edits the record afterwards | Each step is hashed with the one before it, and the run remembers its last hash. A read checks every link | eight edits made straight in the database: reword, change details, change time, change who, remove, cut off the end, swap, remove all |
| A secret ends up in the record | Text and data pass through aegis-guard's secret removal before they are stored | a password in an address, a token in text, a secret under a secret-like name, then the raw rows are read |
| One tenant reads another's runs | Every read is filtered by the caller's tenant, taken from their token | a reader asking for another tenant's run, with and without a forged tenant header |
| Finding out which run ids exist | Another tenant's run and a missing run give the same answer | the two responses compared |
| A person or another service writing fake steps | Only client ids listed in `AEGIS_SERVICES` may write | no token, a reader, an admin, an unlisted service |
| A sender backdating or reordering steps | The recorder sets the number and the time. The sender's are ignored | a step claiming number 99 from 1999 |
| Steps added to a closed run, or to another tenant's run | Refused with 409 | five ways a step does not fit |
| Two steps racing for the same place | The run's row is locked while a step is added | 25 steps sent at the same moment |
| SQL injection | Every value is a query parameter. No SQL is built from input | all tests run through the same parameterised statements |
| An oversized or malformed step | 256,000 bytes at most, and it must match the shared shape | an oversized step, four malformed ones |

## What it does not cover

- **Someone with write access to the whole database.** They can rewrite steps and hashes together. Give write access to clio's
  database user only, and see "Not here yet" in the README.
- **Secrets that look like ordinary words.** Removal is pattern matching.
- **Reading the database directly.** Tenant filtering is in clio. Anyone who can query PostgreSQL sees every tenant.
- **Encryption between clio and PostgreSQL.** Set `PGSSLMODE=verify-full` when the database is on another network.

## Dependencies

`fastapi`, `uvicorn`, `psycopg` with its pool, `pydantic`, `PyJWT` with `cryptography`, and aegis-contracts and aegis-guard
at pinned commits. Versions and checksums are in `requirements.lock`. The weekly security run audits them.

## Reporting a problem

Open a private report under the repository's **Security** tab, "Report a vulnerability". Do not open a public issue.
