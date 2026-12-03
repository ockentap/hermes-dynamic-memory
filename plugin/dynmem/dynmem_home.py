# dynmem_home.py — one home resolver for every dynmem module
#
# Copyright 2026 ockentap
# SPDX-License-Identifier: Apache-2.0
# Part of hermes-dynamic-memory — https://github.com/ockentap/hermes-dynamic-memory
"""Resolve the active profile's home, whatever this runtime calls itself.

The fork renamed ``hermes_constants`` to ``iskra_constants`` and kept
``HERMES_HOME`` as a legacy env alias for ``ISKRA_HOME``. Plugins that only
looked for ``hermes_constants`` silently fell through to ``~/.hermes`` inside
the container image (no such module there), so every dynmem path — the index,
the guards, memcheck state, the upgrade state — pointed at the wrong directory.
Resolution order:

1. ``iskra_constants.get_hermes_home()`` — profile-aware, reads ``ISKRA_HOME``
2. ``hermes_constants.get_hermes_home()`` — pre-rename runtime / native shim
3. ``$ISKRA_HOME``, then ``$HERMES_HOME``
4. ``~/.hermes`` as the last resort
"""

from __future__ import annotations

import importlib
import os
from pathlib import Path


def resolve_home() -> Path:
    for module_name in ("iskra_constants", "hermes_constants"):
        try:
            module = importlib.import_module(module_name)
            getter = getattr(module, "get_hermes_home", None)
            if callable(getter):
                return Path(str(getter()))
        except Exception:
            continue
    for variable in ("ISKRA_HOME", "HERMES_HOME"):
        value = os.environ.get(variable)
        if value:
            return Path(value)
    return Path.home() / ".hermes"
