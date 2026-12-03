# Atajos de tests para iteración local y de agentes.
# Coverage y suite completa: CI, o scripts/quality_gate.sh antes del merge.
# No uses la variable PATH: es el path de ejecutables del shell.

.DEFAULT_GOAL := help

PYTEST := $(shell if [ -x backend/.venv/bin/pytest ]; then printf '%s' backend/.venv/bin/pytest; else printf '%s' pytest; fi)

.PHONY: help test-fast test-fast-frontend

help:
	@echo "Iteración (sin coverage, solo el path indicado):"
	@echo "  make test-fast TESTS=backend/tests/<path>"
	@echo "  make test-fast-frontend TESTS=tests/<archivo>.test.ts"
	@echo "  make test-fast-frontend RELATED=1 TESTS=src/<archivo>.ts"
	@echo "Suite completa con coverage: CI o scripts/quality_gate.sh"

test-fast:
	@test -n "$(TESTS)" || { echo "Uso: make test-fast TESTS=backend/tests/<archivo-o-directorio>" >&2; exit 2; }
	$(PYTEST) $(TESTS) -q

test-fast-frontend:
	@test -n "$(TESTS)" || { echo "Uso: make test-fast-frontend TESTS=tests/<archivo>.test.ts" >&2; echo "  o: make test-fast-frontend RELATED=1 TESTS=src/<archivo>.ts" >&2; exit 2; }
	@if [ "$(RELATED)" = "1" ]; then \
	  npm --prefix frontend run test:related -- $(TESTS); \
	else \
	  npm --prefix frontend test -- $(TESTS); \
	fi
