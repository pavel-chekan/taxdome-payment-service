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
		'' \
		'Overrides:' \
		'  DOCKER_COMPOSE  Docker Compose command (default: docker compose)' \
		'  POSTGRES_USER   Database user for the seed target (default: postgres container value)' \
		'  POSTGRES_DB     Database name for the seed target only (default: postgres container value' \
		'                  or firm_payments); migrate always uses the api container DATABASE_URL'

migrate:
	$(MIGRATE)

seed:
	@set -e; \
	api_env=$$($(DOCKER_COMPOSE) exec -T api printenv APP_ENV 2>/dev/null || true); \
	for candidate_env in "$${APP_ENV:-}" "$$api_env"; do \
		normalized_env=$$(printf '%s' "$$candidate_env" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]'); \
		case "$$normalized_env" in \
			production|prod) \
				printf '%s\n' 'Refusing to seed: APP_ENV indicates production.' >&2; \
				exit 1;; \
		esac; \
	done; \
	container_db=$$($(DOCKER_COMPOSE) exec -T postgres printenv POSTGRES_DB 2>/dev/null || true); \
	override_db="$(POSTGRES_DB)"; \
	seed_db="$${override_db:-$$container_db}"; \
	if [ -z "$$seed_db" ]; then seed_db=firm_payments; fi; \
	for candidate_db in "$$override_db" "$$container_db" "$$seed_db"; do \
		normalized_db=$$(printf '%s' "$$candidate_db" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]'); \
		case "$$normalized_db" in \
			*_test|test_*|test) \
				printf '%s\n' "Refusing to seed test database: $$candidate_db" >&2; \
				exit 1;; \
		esac; \
	done; \
	$(MAKE) migrate; \
	printf '%s\n' \
		"INSERT INTO firms (name, balance_cents, uuid) VALUES" \
		"  ('Pinecrest CPA Group', 5000000, '3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41')," \
		"  ('Lopez Bookkeeping', 50000, '8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10')," \
		"  ('Nair Tax Services', 200000, 'e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25')" \
		"ON CONFLICT (uuid) DO NOTHING;" \
		"SELECT uuid, name, balance_cents FROM firms WHERE uuid IN (" \
		"  '3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41'," \
		"  '8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10'," \
		"  'e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25'" \
		") ORDER BY id;" \
	| $(DOCKER_COMPOSE) exec -T \
		-e SEED_USER="$(POSTGRES_USER)" \
		-e SEED_DB="$$seed_db" \
		-e SEED_APP_ENV="$$api_env" \
		postgres sh -eu -c ' \
		user="$${SEED_USER:-$${POSTGRES_USER:-postgres}}"; \
		db="$${SEED_DB:-$${POSTGRES_DB:-firm_payments}}"; \
		app_env="$${SEED_APP_ENV:-development}"; \
		norm_env=$$(printf "%s" "$$app_env" | tr "[:upper:]" "[:lower:]" | tr -d "[:space:]"); \
		case "$$norm_env" in \
			production|prod) \
				printf "%s\n" "Refusing to seed: APP_ENV indicates production." >&2; \
				exit 1;; \
		esac; \
		norm_db=$$(printf "%s" "$$db" | tr "[:upper:]" "[:lower:]" | tr -d "[:space:]"); \
		case "$$norm_db" in \
			*_test|test_*|test) \
				printf "%s\n" "Refusing to seed test database: $$db" >&2; \
				exit 1;; \
		esac; \
		PGPASSWORD="$${PGPASSWORD:-}" exec psql -X -1 -v ON_ERROR_STOP=1 -U "$$user" -d "$$db"'
