SHELL := /bin/sh
PYTHON ?= python3.14
VENV ?= .venv
VENV_PYTHON := $(abspath $(VENV))/bin/python
PORTABLE_TESTS := python/tests/test_core.py python/tests/test_normalization.py \
	python/tests/test_public_composition.py python/tests/test_public_projection.py \
	python/tests/test_review_policy.py python/tests/test_snapshot_packet.py python/tests/test_terminal_output.py

.PHONY: setup deps build test test-portable test-platform test-apfs lint format ci docs-check workflow-security-test workflow-ci-test

setup:
	$(PYTHON) -m venv "$(VENV)"
	$(MAKE) deps

deps:
	"$(VENV_PYTHON)" -m pip install -e './python[test,dev]'

build:
	"$(VENV_PYTHON)" -m build python

test:
	@set -eu; \
	scratch=$$(mktemp -d "$$HOME/yt.XXXXXX"); \
	trap 'rm -rf -- "$$scratch"' EXIT; \
	"$(VENV_PYTHON)" -c 'from pathlib import Path; import sys; from yeokcham.object_files import check_runtime; check_runtime(Path(sys.argv[1]))' "$$scratch"; \
	PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$(CURDIR)/python/src" HYPOTHESIS_STORAGE_DIRECTORY="$$scratch/hypothesis" \
	  "$(VENV_PYTHON)" -m pytest -p no:cacheprovider --basetemp="$$scratch/t" python/tests test/test_benchmark_fixture.py

test-portable:
	"$(VENV_PYTHON)" -m pytest $(PORTABLE_TESTS) test/test_benchmark_fixture.py

test-platform:
	"$(VENV_PYTHON)" -m pytest python/tests/test_native_rename.py python/tests/test_platform_signing.py

test-apfs:
	sh test/test_apfs.sh "$(VENV_PYTHON)"

lint:
	"$(VENV_PYTHON)" -m ruff check python
	"$(VENV_PYTHON)" -m ruff format --check python
	"$(VENV_PYTHON)" -m mypy --config-file python/pyproject.toml python/src

format:
	"$(VENV_PYTHON)" -m ruff format python

docs-check:
	$(PYTHON) tools/check_doc_links.py

workflow-security-test:
	sh test/test_workflow_security.sh

workflow-ci-test:
	sh test/test_workflow_ci.sh

ci: lint test docs-check workflow-security-test workflow-ci-test build
