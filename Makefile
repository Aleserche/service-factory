.PHONY: check test format lint lock demo publish-pingpong eval record-demo-approval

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

demo:
	uv run python scripts/demo.py

publish-pingpong:
	uv run python scripts/demo.py --publish

eval:
	uv run python scripts/eval.py

record-demo-approval:
	uv run python scripts/demo.py --record-approval
