# Contributing

1. Branch from `main`: `feature/<what>` or `fix/<what>`. `main` only changes through a pull request.
2. `make install`, `make db`, make your change, `make check`.
3. A change to what is stored or hashed needs a test that reads the raw rows, and a note on what happens to runs
   already recorded: their hashes must still check out.
4. The `ci` and `security` checks must be green.

No secrets in the repository, in tests either. The test database trusts local connections and has no password to leak.
