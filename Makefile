.PHONY: check test format lint lock

check:
	uv run ruff format --check .
	uv run ruff check .
	uv run ty check packages
	uv run lint-imports
	uv run pytest -q

test:
	uv run pytest -q

format:
	uv run ruff format .

lint:
	uv run ruff check .

lock:
	uv lock
