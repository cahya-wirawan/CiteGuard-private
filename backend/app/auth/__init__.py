"""Authentication (TDD §8): one strategy per AUTH_MODE, the same cookie session for both.

- `strategies.py`: the strategy interface, and which one AUTH_MODE selects.
- `dev.py` / `google.py`: the two strategies and their routes.
- `routes.py`: the routes both modes share (config, refresh, logout, me).
- `sessions.py`: issuing, rotating and revoking the cookie session.
- `tokens.py` / `passwords.py`: JWT access tokens and Argon2id hashes.
"""
