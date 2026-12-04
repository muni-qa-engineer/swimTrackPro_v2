"""Lightweight thread-safe in-memory TTL cache for settings, pricing, trainers, and promotions."""

import threading
import time

_lock = threading.Lock()
_store = {}


def get_cached(key, ttl_seconds, loader):
    now = time.monotonic()
    with _lock:
        entry = _store.get(key)
        if entry is not None:
            expires_at, value = entry
            if now < expires_at:
                return value

    value = loader()
    with _lock:
        _store[key] = (time.monotonic() + ttl_seconds, value)
    return value


def invalidate_cache(prefix=None):
    with _lock:
        if prefix is None:
            _store.clear()
            return
        keys_to_del = [k for k in _store if k == prefix or k.startswith(prefix)]
        for k in keys_to_del:
            del _store[k]
