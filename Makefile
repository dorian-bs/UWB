PY := .venv/bin/python

.PHONY: help setup check verify lint fmt test notebooks probe-loss demo replay build \
        esp-config esp-build esp-flash \
        stm-flash

help:
	@echo "No hardware needed:"
	@echo "  make verify         Lint and test everything (run this before finishing a change)"
	@echo "  make test           Run host tests"
	@echo "  make lint           Check Python style and common mistakes"
	@echo "  make fmt            Auto-format and auto-fix Python"
	@echo "  make notebooks      Re-run every analysis notebook on the recorded data (outputs saved)"
	@echo "  make demo           Start the dashboard with generated data"
	@echo "  make replay         Start the dashboard replaying the sample session"
	@echo "  make check          Check the local development environment"
	@echo "  make setup          Install development tools and Python dependencies"
	@echo ""
	@echo "Needs toolchains or boards:"
	@echo "  make build          Build both STM32 roles and the ESP32 firmware"
	@echo "  make esp-config     Configure ESP32 Wi-Fi and project settings"
	@echo "  make esp-flash      Flash and monitor the connected ESP32"
	@echo "  make stm-flash      Flash both STM32 boards over USB DFU at once"

setup:
	bash scripts/setup_macos.sh

check:
	bash scripts/check_setup.sh

verify: lint test

NB_SRC := --config host/pyproject.toml notebooks/uwbnoise

lint:
	$(PY) -m ruff check host
	$(PY) -m ruff format --check host
	$(PY) -m ruff check $(NB_SRC)
	$(PY) -m ruff format --check $(NB_SRC)

fmt:
	$(PY) -m ruff format host
	$(PY) -m ruff check --fix host
	$(PY) -m ruff format $(NB_SRC)
	$(PY) -m ruff check --fix $(NB_SRC)

test:
	$(PY) -m pytest host/tests

notebooks:
	$(PY) scripts/run_notebooks.py

probe-loss:
	$(PY) -m uwb_lab.loss_probe

demo:
	bash scripts/run_dashboard.sh --source demo

replay:
	bash scripts/run_dashboard.sh --source replay --replay-file data/fixtures/sample_session.ndjson

build:
	bash scripts/build_firmware.sh

esp-config:
	bash scripts/esp32.sh menuconfig

esp-build:
	bash scripts/esp32.sh build

esp-flash:
	bash scripts/esp32.sh flash monitor

# Board 1 boots as initiator (TX), board 2 as responder (RX); roles swap at runtime.
stm-flash:
	cd epuck-stm32-main && bash scripts/stm32_flash_usb_dfu_both.sh
