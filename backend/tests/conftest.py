"""Pytest bootstrap for backend tests.

Anonymous demo mode is OFF by default in the product (and force-disabled whenever COOKIE_SECURE=true).
Legacy tests that exercise the anonymous local-development flow opt in here explicitly, BEFORE
`backend.app.config.settings` is imported. Strict-authentication tests monkeypatch it back to False.
"""

import os

os.environ.setdefault("ALLOW_ANONYMOUS_DEMO", "true")
