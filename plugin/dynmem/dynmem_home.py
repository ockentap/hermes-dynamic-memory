# dynmem_home.py — one home resolver for every dynmem module
#
# Copyright 2026 ockentap
# SPDX-License-Identifier: Apache-2.0
# Part of hermes-dynamic-memory — https://github.com/ockentap/hermes-dynamic-memory
"""Resolve the active profile's home, the Iskra way.

The runtime module is ``iskra_constants`` and the root is ``ISKRA_HOME``; the
native default is ``~/.iskra``. There is no second module and no second
environment variable to fall back to.

Order:
1. ``iskra_constants`` — profile-aware, reads ``ISKRA_HOME`` (the accessor keeps
   its historical name inside the runtime)
2. ``$ISKRA_HOME``
3. ``~/.iskra``
"""

from __future__ import annotations

import importlib
import os
from pathlib import Path


def resolve_home() -> Path:
    try:
        module = importlib.import_module("iskra_constants")
        getter = getattr(module, "get_hermes_home", None)
        if callable(getter):
            return Path(str(getter()))
    except Exception:
        pass
    value = os.environ.get("ISKRA_HOME")
    if value:
        return Path(value)
    return Path.home() / ".iskra"
