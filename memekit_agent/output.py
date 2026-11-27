

from __future__ import annotations

import json
import sys
from typing import Any

from .device import AgentError

def emit(payload: dict[str, Any], code: int = 0) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return code

def ok(data: dict[str, Any] | None = None, warnings: list[str] | None = None) -> int:
    return emit({"ok": True, "code": "OK", "data": data or {}, "warnings": warnings or []})

def fail(err: AgentError) -> int:
    return emit({"ok": False, **err.to_dict()}, 1)

def progress(stage: str, message: str, **extra: Any) -> None:
    print(json.dumps({"type": "progress", "stage": stage, "message": message, **extra},
                     ensure_ascii=False), file=sys.stderr, flush=True)
