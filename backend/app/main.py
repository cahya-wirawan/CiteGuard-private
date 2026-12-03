"""The FastAPI application: `uvicorn app.main:app`.

Importing this module loads the settings. An invalid or unsafe configuration
(for example AUTH_MODE=dev with ENVIRONMENT=production) stops the process
with exit status 1 and a message naming the problem, before any request is
served, and so do LangFuse keys that LangFuse refuses.
"""

from app.factory import create_app, load_settings
from app.tracing import instrument_api, require_tracing

settings = load_settings()
# With LangFuse keys set, LangFuse must accept them, and the start of every audit
# is traced (TDD §10.2); without keys nothing is traced.
tracing = require_tracing()
app = create_app(settings, tracing)
if tracing is not None:
    instrument_api(app)
