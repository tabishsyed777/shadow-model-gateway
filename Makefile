PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
export PYTHONPATH := $(CURDIR)

.PHONY: help test replay serve report purge clean

help:
	@echo "make test    run the test suite"
	@echo "make replay  replay 540 labelled synthetic requests and export a report"
	@echo "make serve   run the gateway + dashboard on 127.0.0.1:8080"
	@echo "make report  RUN=replay-540-7-2026-12-01 make report"

test:
	$(PYTHON) -m pytest

replay:
	$(PYTHON) -m shadowgw.cli replay --count 540 --seed 7

serve:
	$(PYTHON) -m shadowgw.cli serve

report:
	$(PYTHON) -m shadowgw.cli report --run-id $(RUN) --format md

purge:
	$(PYTHON) -m shadowgw.cli purge

clean:
	rm -rf artifacts/* data/*.db data/*.db-wal data/*.db-shm .pytest_cache
