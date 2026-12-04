"""Persistent database-backed application settings with in-memory TTL caching."""

from repositories.notice_repo import get_app_setting, set_app_setting


def get_setting(setting_key, default_value=""):
    val = get_app_setting(setting_key, default_value)
    return default_value if val is None else val


def set_setting(setting_key, value):
    set_app_setting(setting_key, value)
