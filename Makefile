.PHONY: install test lint web doctor
install:
	python -m pip install -e '.[dev]' -c requirements.lock
test:
	python -m pytest
lint:
	python -m ruff check .
	python -m ruff format --check .
	python -m mypy
web:
	python -m index_search.cli web --open
doctor:
	python -m index_search.cli doctor
