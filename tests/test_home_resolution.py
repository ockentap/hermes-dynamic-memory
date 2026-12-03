# Tests for plugin/dynmem/dynmem_home.py — one home resolver for every module.
#
# Copyright 2026 ockentap
# SPDX-License-Identifier: Apache-2.0
# Part of hermes-dynamic-memory.

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1] / "plugin" / "dynmem"


def _load():
    spec = importlib.util.spec_from_file_location("dynmem_home", PLUGIN_DIR / "dynmem_home.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules["dynmem_home"] = module
    spec.loader.exec_module(module)
    return module


home = _load()


def _no_runtime(monkeypatch):
    """Pretend the runtime module is missing, so the env fallback is exercised."""

    def _raise(name):
        raise ImportError(name)

    monkeypatch.setattr(home.importlib, "import_module", _raise)


def test_iskra_home_env_is_used(monkeypatch):
    _no_runtime(monkeypatch)
    monkeypatch.setenv("ISKRA_HOME", "/srv/iskra")
    assert home.resolve_home() == Path("/srv/iskra")


def test_default_is_dot_iskra(monkeypatch):
    _no_runtime(monkeypatch)
    monkeypatch.delenv("ISKRA_HOME", raising=False)
    assert home.resolve_home() == Path.home() / ".iskra"


def test_runtime_accessor_wins(monkeypatch):
    """iskra_constants.get_hermes_home() is the profile-aware path."""

    class _Runtime:
        @staticmethod
        def get_hermes_home():
            return "/srv/profile-main"

    monkeypatch.setattr(home.importlib, "import_module", lambda name: _Runtime)
    assert home.resolve_home() == Path("/srv/profile-main")
