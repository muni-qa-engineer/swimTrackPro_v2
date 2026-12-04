"""Password hashing, phone cleaning, and lightweight rate-limiting helpers."""

import threading
import time
from collections import defaultdict, deque
from flask import request
from werkzeug.security import check_password_hash, generate_password_hash

_rate_lock = threading.Lock()
_rate_buckets = defaultdict(deque)


def clean_phone(raw_phone):
    digits = "".join(ch for ch in str(raw_phone or "") if ch.isdigit())
    return digits[-10:] if len(digits) >= 10 else digits


def hash_password(raw_password):
    return generate_password_hash(str(raw_password or ""))


def verify_password(stored_password, candidate_password):
    """Verify hashed password (or transparently accept legacy plaintext before upgrade)."""
    if not stored_password or not candidate_password:
        return False, False
    if str(stored_password).startswith(("pbkdf2:", "scrypt:")):
        return check_password_hash(stored_password, candidate_password), False
    is_match = str(stored_password) == str(candidate_password)
    return is_match, is_match  # second flag signals legacy plaintext needs hashing


def check_rate_limit(bucket_name, key, max_requests=10, window_seconds=60):
    """Return (allowed: bool, retry_after_seconds: int)."""
    now = time.monotonic()
    full_key = f"{bucket_name}:{key or request.remote_addr or 'unknown'}"
    with _rate_lock:
        q = _rate_buckets[full_key]
        while q and (now - q[0]) > window_seconds:
            q.popleft()
        if len(q) >= max_requests:
            retry_after = max(1, int(window_seconds - (now - q[0])))
            return False, retry_after
        q.append(now)
    return True, 0


def reset_rate_limits():
    with _rate_lock:
        _rate_buckets.clear()
