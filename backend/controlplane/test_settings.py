"""
Settings for running tests. Each pytest process gets its own isolated in-memory
SQLite database instead of the shared Postgres dev DB — this lets every feature's
test suite run concurrently without fighting over a shared test database.
"""

import os

from .settings import *  # noqa: F401,F403

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

# CI also runs the suite against PostgreSQL (the production database), which catches
# what SQLite lets through: constraint behaviour, ordering, JSON/UUID handling.
if os.environ.get("SITEOPS_TEST_DATABASE") == "postgres":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("POSTGRES_DB", "siteops"),
            "USER": os.environ.get("POSTGRES_USER", "siteops"),
            "PASSWORD": os.environ.get("POSTGRES_PASSWORD", ""),
            "HOST": os.environ.get("POSTGRES_HOST", "localhost"),
            "PORT": os.environ.get("POSTGRES_PORT", "5432"),
        }
    }

CHANNEL_LAYERS = {
    "default": {"BACKEND": "channels.layers.InMemoryChannelLayer"},
}

CELERY_TASK_ALWAYS_EAGER = True

CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# Tests log in (and sign up) far more often than a person would; don't let the throttles
# flake them. accounts/test_signup.py overrides the signup rate to prove it triggers.
REST_FRAMEWORK = {  # noqa: F405
    **REST_FRAMEWORK,  # noqa: F405
    "DEFAULT_THROTTLE_RATES": {"auth": "10000/min", "signup": "10000/min"},
}

# Fixtures built with model_bakery land in one shared workspace unless a test says
# otherwise (controlplane/testing.py); the cross-tenant tests build their own.
BAKER_CUSTOM_CLASS = "controlplane.testing.WorkspaceBaker"
