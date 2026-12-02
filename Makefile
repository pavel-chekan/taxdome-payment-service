SHELL = /bin/sh

DOCKER_COMPOSE ?= docker compose

MIGRATE = $(DOCKER_COMPOSE) exec -T api alembic upgrade head

.PHONY: help migrate seed

help:
	@printf '%s\n' \
		'Targets:' \
		'  help     Show this help' \
		'  migrate  Apply Alembic migrations in the api container' \
		'  seed     Apply migrations, then insert canonical firms for manual testing' \
		''

migrate:
	$(MIGRATE)

seed: migrate
	@printf '%s\n' \
		"INSERT INTO firms (name, balance_cents, uuid) VALUES" \
		"  ('Pinecrest CPA Group', 5000000, '3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41')," \
		"  ('Lopez Bookkeeping', 50000, '8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10')," \
		"  ('Nair Tax Services', 200000, 'e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25')" \
		"ON CONFLICT (uuid) DO NOTHING;" \
	| $(DOCKER_COMPOSE) exec -T postgres sh -c 'psql -X -v ON_ERROR_STOP=1 -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'
