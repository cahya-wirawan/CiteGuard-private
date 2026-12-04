"""The knowledge graph: LightRAG and the typed Neo4j graph (TDD §5).

LightRAG calls `load_dotenv(".env")` when it is imported, which would read the
`.env` of whatever directory the process runs in (the repository root, on the
host) and quietly add its variables, the LangFuse keys among them, to a process
started without them. Nothing in CiteGuard reads a `.env` file, so this package,
which every LightRAG import goes through, turns python-dotenv off first. The
images leave `.env` out, so this changes only processes run on the host.
"""

import os

os.environ.setdefault("PYTHON_DOTENV_DISABLED", "1")
