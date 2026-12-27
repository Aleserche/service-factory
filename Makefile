.PHONY: check test docker-test format lint lock demo publish publish-pingpong scan-published eval record-demo-approval bench-gates ratchet eval-ratchet

check:
	uv run ruff format --check .
	uv run ruff check .
	uv run ty check packages
	uv run lint-imports
	uv run python scripts/check_ratchet.py
	uv run pytest -q -m "not docker"

test:
	uv run pytest -q

docker-test:
	uv run pytest -q -m docker

format:
	uv run ruff format .

lint:
	uv run ruff check .

lock:
	uv lock

demo:
	uv run python scripts/demo.py

publish:
	uv run python scripts/publish_runs.py

publish-pingpong:
	uv run python scripts/demo.py --publish

scan-published:
	uv run python scripts/scan_published.py docs/runs

eval:
	uv run python scripts/eval.py

record-demo-approval:
	uv run python scripts/demo.py --record-approval

bench-gates:
	uv run python scripts/bench_gates.py

ratchet:
	uv run python scripts/check_ratchet.py --run-regressions

eval-ratchet:
	uv run python scripts/eval_ratchet.py
