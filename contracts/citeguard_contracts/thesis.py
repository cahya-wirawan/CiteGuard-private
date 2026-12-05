"""Where uploaded thesis files appear (TDD §4.1, §7.1).

A project's thesis files come from two places: the project directory
`<PROJECTS_ROOT>/<project_id>/` (a checkout mounted read-only), and the files an
author uploaded through the API, stored under `<THESIS_UPLOADS_ROOT>/<project_id>/`.
Uploaded files keep paths that start with `UPLOADS_DIR`, for example
`uploads/20261205-183012/related-work.tex`, and every reader (latex-mcp, the API)
looks such a path up in the uploads root instead of the project directory. A
checkout's own top-level `uploads/` directory is therefore not visible while
uploads are configured.
"""

from typing import Final

UPLOADS_DIR: Final = "uploads"
