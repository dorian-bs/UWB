from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# The notebook source package lives next to the notebooks, not in the host package.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "notebooks"))
os.environ.setdefault("MPLBACKEND", "Agg")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("UWB_SOURCE", "demo")
    module = importlib.import_module("uwb_lab.app")
    monkeypatch.setattr(module, "runtime", module.Runtime(data_dir=tmp_path))
    with TestClient(module.app) as connection:
        yield connection
