"""FastMCP server for hybrid search over the ingested papers."""

import os
from importlib.metadata import version

# LightRAG calls `load_dotenv(".env")` when it is imported, which would read the
# working directory's `.env` (the repository root, on the host) and could turn on
# tracing for a server started without the LangFuse keys. The server reads only
# its environment, so python-dotenv is turned off before anything imports LightRAG
# (the same guard as `app.graph` in the backend).
os.environ.setdefault("PYTHON_DOTENV_DISABLED", "1")

__version__ = version("corpus-rag-mcp")
