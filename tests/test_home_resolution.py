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


class _Runtime:
    def __init__(self, value):
        self._value = value

    def get_hermes_home(self):
        return self._value


def _only(monkeypatch, available: dict):
    """Make import_module resolve only the named runtimes."""

    def _import(name):
        if name in available:
            return _Runtime(available[name])
        raise ImportError(name)

    monkeypatch.setattr(home.importlib, "import_module", _import)


def test_iskra_runtime_wins(monkeypatch):
    _only(monkeypatch, {"iskra_constants": "/srv/iskra", "hermes_constants": "/srv/hermes"})
    assert home.resolve_home() == Path("/srv/iskra")


def test_iskra_getter_is_get_iskra_home(monkeypatch):
    """Iskra's module exposes get_iskra_home, not get_hermes_home."""
    class _IskraRuntime:
        def get_iskra_home(self):
            return "/srv/iskra"

    monkeypatch.setattr(home.importlib, "import_module",
                        lambda name: _IskraRuntime() if name == "iskra_constants" else (_ for _ in ()).throw(ImportError(name)))
    assert home.resolve_home() == Path("/srv/iskra")


def test_hermes_runtime_still_resolves(monkeypatch):
    """Upstream installs have no iskra_constants; they must keep working."""
    _only(monkeypatch, {"hermes_constants": "/srv/hermes"})
    assert home.resolve_home() == Path("/srv/hermes")


def test_iskra_home_env_beats_hermes_home(monkeypatch):
    _only(monkeypatch, {})
    monkeypatch.setenv("ISKRA_HOME", "/srv/iskra")
    monkeypatch.setenv("HERMES_HOME", "/srv/hermes")
    assert home.resolve_home() == Path("/srv/iskra")


def test_hermes_home_env_is_honoured(monkeypatch):
    _only(monkeypatch, {})
    monkeypatch.delenv("ISKRA_HOME", raising=False)
    monkeypatch.setenv("HERMES_HOME", "/srv/hermes")
    assert home.resolve_home() == Path("/srv/hermes")


def test_default_prefers_existing_dot_iskra(monkeypatch, tmp_path):
    _only(monkeypatch, {})
    monkeypatch.delenv("ISKRA_HOME", raising=False)
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.setattr(home.Path, "home", lambda: tmp_path)
    (tmp_path / ".iskra").mkdir()
    assert home.resolve_home() == tmp_path / ".iskra"


def test_default_falls_back_to_dot_hermes(monkeypatch, tmp_path):
    _only(monkeypatch, {})
    monkeypatch.delenv("ISKRA_HOME", raising=False)
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.setattr(home.Path, "home", lambda: tmp_path)
    assert home.resolve_home() == tmp_path / ".hermes"
