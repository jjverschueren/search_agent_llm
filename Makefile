.PHONY: install test lint demo eval serve
install:
	python -m pip install -e '.[dev]' -c requirements.lock
test:
	python -m pytest
lint:
	python -m ruff check .
	python -m ruff format --check .
	python -m mypy
demo:
	python -m evidence_first.cli demo
eval:
	python -m evidence_first.cli eval
serve:
	python -m uvicorn evidence_first.api:app --host 127.0.0.1 --port 8000 --no-access-log
