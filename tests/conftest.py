"""Expose the integration package to tests without importing Home Assistant."""

from __future__ import annotations

import sys
import types
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "custom_components" / "dji_power_ble"

if "dji_power_ble" not in sys.modules:
    module = types.ModuleType("dji_power_ble")
    module.__path__ = [str(PACKAGE)]  # type: ignore[attr-defined]
    sys.modules["dji_power_ble"] = module
