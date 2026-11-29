# The same commands run on a laptop and in CI.
.PHONY: install lint test db db-stop run image lock check

PORT ?= 8081
IMAGE ?= clio-flight-recorder:local
# A throwaway PostgreSQL for the tests and for trying clio on a laptop. It trusts every local connection: never use it for real data.
TEST_DATABASE ?= postgresql://postgres@127.0.0.1:5432/postgres
export CLIO_TEST_DATABASE ?= $(TEST_DATABASE)

install:  ## everything the checks need, by exact version and checksum, then the Aegis packages by commit
	pip install --require-hashes -r requirements.lock
	pip install --no-deps --no-build-isolation -r requirements-aegis.txt
	pip install --no-deps --no-build-isolation -e .

lint:
	ruff check .
	ruff format --check .

test:  ## needs a PostgreSQL the tests may empty: `make db` starts one
	pytest -q

db:  ## start the throwaway PostgreSQL (needs Docker)
	docker run --detach --rm --name clio-test-db --publish 127.0.0.1:5432:5432 \
		--env POSTGRES_HOST_AUTH_METHOD=trust docker.io/library/postgres:18.7
	@until docker exec clio-test-db pg_isready --quiet; do sleep 1; done; echo "PostgreSQL is ready on 127.0.0.1:5432"

db-stop:
	docker stop clio-test-db

run:  ## start clio on this machine against the throwaway database. No sign-in, so it answers this machine only
	CLIO_DATABASE_URL=$(TEST_DATABASE) CLIO_PORT=$(PORT) python -m clio_recorder

image:  ## build the container image (needs Docker)
	docker build --tag $(IMAGE) .

lock:  ## after changing dependencies in pyproject.toml (needs uv). One file for the checks, one for the image
	uv pip compile pyproject.toml --extra dev --universal --generate-hashes --python-version 3.11 -o requirements.lock
	uv pip compile pyproject.toml --universal --generate-hashes --python-version 3.11 -o requirements-run.lock

check: lint test
