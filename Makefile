SHELL = /bin/sh

DOCKER_COMPOSE ?= docker compose

PINECREST_UUID = 3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41
LOPEZ_UUID = 8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10
NAIR_UUID = e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25
SEED_UUIDS = '$(PINECREST_UUID)', '$(LOPEZ_UUID)', '$(NAIR_UUID)'

.PHONY: help migrate seed clear

help:
	@printf '%s\n' \
		'Targets:' \
		'  help     Show this help' \
		'  migrate  Apply Alembic migrations in the api container' \
		'  seed     Insert canonical firms for manual testing (run migrate first)' \
		'  clear    Delete canonical firms and their payment rows' \
		''

migrate:
	$(DOCKER_COMPOSE) exec -T api alembic upgrade head

seed:
	@printf '%s\n' \
		"INSERT INTO firms (name, balance_cents, uuid) VALUES" \
		"  ('Pinecrest CPA Group', 5000000, '$(PINECREST_UUID)')," \
		"  ('Lopez Bookkeeping', 50000, '$(LOPEZ_UUID)')," \
		"  ('Nair Tax Services', 200000, '$(NAIR_UUID)')" \
		"ON CONFLICT (uuid) DO NOTHING;" \
	| $(DOCKER_COMPOSE) exec -T postgres sh -c 'psql -X -v ON_ERROR_STOP=1 -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'

clear:
	@printf '%s\n' \
		"DELETE FROM payments" \
		"WHERE payer_firm_id IN (SELECT id FROM firms WHERE uuid IN ($(SEED_UUIDS)))" \
		"   OR payee_firm_id IN (SELECT id FROM firms WHERE uuid IN ($(SEED_UUIDS)));" \
		"DELETE FROM firms WHERE uuid IN ($(SEED_UUIDS));" \
	| $(DOCKER_COMPOSE) exec -T postgres sh -c 'psql -X -v ON_ERROR_STOP=1 -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'
