.DEFAULT_GOAL := help
.PHONY: help up down clean logs company invoice demo test e2e smoke lint

help: ## Show the commands
	@grep -E '^[a-z0-9]+:.*##' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "make %-8s %s\n", $$1, $$2}'

.env:
	cp .env.example .env

up: .env ## Start everything
	docker compose build api
	docker compose up --detach --wait db
	docker compose run --rm admin alembic upgrade head
	docker compose up --detach --wait api internal worker

down: ## Stop everything and keep the data
	docker compose --profile tools down

clean: ## Stop everything and delete the data
	docker compose --profile tools down --volumes

logs: ## Follow the logs
	docker compose logs --follow

company: ## Create a client: make company NAME=Acme WEBHOOK_URL=https://...
	@docker compose run --rm admin python -m app.admin create-company \
		--name "$(NAME)" --webhook-url "$(WEBHOOK_URL)"

invoice: ## Simulate the invoicing process on every waiting expense
	@docker compose run --rm invoicing

demo: up ## Show the whole flow, with a client that goes down (about 1 minute)
	docker compose up --detach --wait receiver
	@docker compose run --rm demo

test: .env ## Run all the tests against a real PostgreSQL
	docker compose up --detach --wait db
	uv run pytest

e2e: .env ## Test everything from zero while we break it (about 80 seconds)
	uv run python e2e/run.py

smoke: ## Check that the running services answer
	curl --fail --silent --show-error --retry 5 --retry-all-errors --retry-delay 1 http://$$(docker compose port api 8000)/health && echo " api"
	curl --fail --silent --show-error --retry 5 --retry-all-errors --retry-delay 1 http://$$(docker compose port internal 8000)/health && echo " internal"
	docker compose ps --status running --services | grep -qx worker && echo "running worker"

lint: ## Check style
	uv run ruff check .
	uv run ruff format --check .
