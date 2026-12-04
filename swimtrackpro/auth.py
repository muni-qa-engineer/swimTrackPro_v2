"""Reusable access-control decorators delegating to core.auth."""

from core.auth import admin_required, login_required, trainer_required

__all__ = ["login_required", "trainer_required", "admin_required"]
