from __future__ import annotations

from collections import defaultdict

KNOWN = {"stale_vector_memory", "vector_store_down", "llm_error_429", "llm_error_500", "llm_timeout", "llm_tool_loop", "llm_slow"}

_faults: dict[str, dict[str, int]] = defaultdict(dict)


def set_fault(namespace: str, fault: str, count: int = 1_000_000) -> None:
    if fault not in KNOWN:
        raise ValueError(f"unknown fault {fault}; known: {sorted(KNOWN)}")
    _faults[namespace][fault] = count


def clear(namespace: str) -> None:
    _faults.pop(namespace, None)


def active(namespace: str, fault: str) -> bool:
    return _faults.get(namespace, {}).get(fault, 0) > 0


def consume(namespace: str, fault: str) -> bool:
    left = _faults.get(namespace, {}).get(fault, 0)
    if left <= 0:
        return False
    _faults[namespace][fault] = left - 1
    return True


def snapshot(namespace: str) -> dict[str, int]:
    return dict(_faults.get(namespace, {}))
