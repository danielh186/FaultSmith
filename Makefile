.DEFAULT_GOAL := help
.PHONY: help sync test test-hil test-all test-cov test-matrix lint format docs docs-live doctests linkcheck build publish clean

DOCS_DIR := docs
DOCS_BUILD := docs/_build
SPHINX_STRICT := -W --keep-going
PYTHON_VERSIONS := 3.12 3.13 3.14

help: ## Show available commands
	@grep -E '^[a-zA-Z0-9_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

sync: ## Sync .venv with all dependency groups (dev + docs)
	uv sync --all-groups

test: ## Run unit tests (skips HIL; ARGS=-v lists every test)
	uv run pytest $(ARGS)

test-hil: ## Run hardware-in-the-loop (HIL) tests (auto-skips disconnected devices)
	uv run pytest --run-hil tests/hil $(ARGS) || [ $$? -eq 5 ]

test-all: ## Run both unit and HIL tests
	uv run pytest --run-hil $(ARGS)

test-cov: ## Run unit tests with coverage report
	uv run pytest --cov=faultsmith --cov-report=term-missing $(ARGS)

test-matrix: ## Run pytest across Python versions (3.12, 3.13, 3.14)
	@for py in $(PYTHON_VERSIONS); do \
		echo "=== Testing Python $$py ==="; \
		uv run --isolated --python "$$py" pytest $(ARGS) || exit 1; \
	done

lint: ## Run ruff check, ruff format check, ty, and pydoclint
	uv run ruff check .
	uv run ruff format --check .
	uv run ty check
	uv run pydoclint --config=pyproject.toml src tests

format: ## Format and auto-fix with ruff
	uv run ruff format .
	uv run ruff check --fix .

docs: ## Build Sphinx HTML documentation (warnings treated as errors)
	uv run --group docs sphinx-build --color $(SPHINX_STRICT) -b html -d "$(DOCS_BUILD)/doctrees" "$(DOCS_DIR)" "$(DOCS_BUILD)/html" $(ARGS)

docs-live: ## Serve Sphinx docs with auto-rebuild & live reload on save
	uv run --group docs --with sphinx-autobuild sphinx-autobuild --watch src --ignore "$(DOCS_DIR)/api/*" --ignore "$(DOCS_DIR)/devices/*" --ignore "$(DOCS_DIR)/drivers/*" "$(DOCS_DIR)" "$(DOCS_BUILD)/html" $(ARGS)

doctests: ## Run Sphinx doctests (warnings treated as errors)
	uv run --group docs sphinx-build --color $(SPHINX_STRICT) -b doctest -d "$(DOCS_BUILD)/doctrees" "$(DOCS_DIR)" "$(DOCS_BUILD)/doctest" $(ARGS)

linkcheck: ## Check documentation links
	uv run --group docs sphinx-build --color -b linkcheck -d "$(DOCS_BUILD)/doctrees" "$(DOCS_DIR)" "$(DOCS_BUILD)/linkcheck" $(ARGS)

build: ## Build sdist and wheel into dist/
	uv build $(ARGS)

publish: ## Publish dist/* (defaults to TestPyPI; override with PUBLISH_URL=...)
	uv publish $(if $(PUBLISH_URL),--publish-url $(PUBLISH_URL),--publish-url https://test.pypi.org/legacy/) $(ARGS)

clean: ## Remove build artifacts, dist/, docs/_build/, and *.egg-info
	rm -rf build dist "$(DOCS_BUILD)" docs/api docs/devices docs/drivers src/*.egg-info
