"""The latex-mcp server: thesis sources and diffs (TDD §4.1). Its tools
(parse_latex_section, resolve_bibtex_key, generate_latex_diff) arrive in W1-12;
until then it serves the template only, with an empty tool list."""

from citeguard_mcp import create_server, load_token, serve
from fastmcp import FastMCP

from latex_mcp import __version__

NAME = "latex-mcp"
PORT = 8001


def build_server(token: str) -> FastMCP:
    return create_server(NAME, __version__, token)


def main() -> None:
    serve(build_server(load_token()), PORT)
