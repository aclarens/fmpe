.PHONY: infra-up demo infra-down test logs

infra-up:
	docker compose up -d --build --wait

demo:
	docker compose exec -T planner-service python -m scripts.demo

infra-down:
	docker compose down -v --remove-orphans

test:
	@if [ -x .venv/bin/pytest ]; then .venv/bin/pytest -v; else pytest -v; fi

logs:
	docker compose logs -f planner-service orbit-execution-service
