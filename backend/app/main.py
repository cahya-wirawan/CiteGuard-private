"""The FastAPI application: `uvicorn app.main:app`.

Importing this module loads the settings. An invalid or unsafe configuration
(for example AUTH_MODE=dev with ENVIRONMENT=production) stops the process
with exit status 1 and a message naming the problem, before any request is
served.
"""

from app.factory import create_app, load_settings

app = create_app(load_settings())
