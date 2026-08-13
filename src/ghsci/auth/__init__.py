"""Multi-user authentication (docs/architecture/21_MULTI_USER.md).

Domain logic only: password hashing, session mechanics, TOTP, rate limits,
cookie naming. Everything here raises the domain errors in
:mod:`ghsci.auth.errors`; the HTTP translation lives in the API layer
(``api/auth_errors.py``) so this package never imports FastAPI.
"""
