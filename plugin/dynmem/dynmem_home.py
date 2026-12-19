# dynmem_home.py — one home resolver for every dynmem module
#
# Copyright 2026 ockentap
# SPDX-License-Identifier: Apache-2.0
# Part of hermes-dynamic-memory — https://github.com/ockentap/hermes-dynamic-memory
"""Resolve the active profile's home on Iskra and on the upstream Hermes runtime.

The fork renamed the runtime module (``hermes_constants`` → ``iskra_constants``)
and the root variable (``HERMES_HOME`` → ``ISKRA_HOME``). The plugin ships to
both, so both names must resolve; neither is an error. Iskra's getter is
``get_iskra_home`` — it has no ``get_hermes_home`` (only the legacy shim module
does).

Order:
1. ``iskra_constants.get_iskra_home()`` — Iskra, profile-aware, reads ``ISKRA_HOME``
2. ``hermes_constants.get_hermes_home()`` — upstream Hermes / pre-rename runtime
3. ``$ISKRA_HOME``, then ``$HERMES_HOME``
4. ``~/.iskra`` when that directory exists, else ``~/.hermes``
"""

from __future__ import annotations

import importlib
import os
from pathlib import Path

RUNTIME_GETTERS = (
    ("iskra_constants", ("get_iskra_home", "get_hermes_home")),
    ("hermes_constants", ("get_hermes_home",)),
)
HOME_VARIABLES = ("ISKRA_HOME", "HERMES_HOME")


def resolve_home() -> Path:
    for module_name, getter_names in RUNTIME_GETTERS:
        try:
            module = importlib.import_module(module_name)
        except Exception:
            continue
        for getter_name in getter_names:
            getter = getattr(module, getter_name, None)
            if callable(getter):
                try:
                    return Path(str(getter()))
                except Exception:
                    continue
    for variable in HOME_VARIABLES:
        value = os.environ.get(variable)
        if value:
            return Path(value)
    iskra_default = Path.home() / ".iskra"
    return iskra_default if iskra_default.is_dir() else Path.home() / ".hermes"
