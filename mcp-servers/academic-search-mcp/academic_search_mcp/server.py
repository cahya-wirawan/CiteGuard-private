"""The academic-search-mcp server: external scholarly metadata (TDD §4.3). Its
tools (lookup_paper_by_identifier, search_candidate_citations) arrive in W1-13;
until then it serves the template only, with an empty tool list."""

from citeguard_mcp import create_server, load_token, serve
from fastmcp import FastMCP

from academic_search_mcp import __version__

NAME = "academic-search-mcp"
PORT = 8003


def build_server(token: str) -> FastMCP:
    return create_server(NAME, __version__, token)


def main() -> None:
    serve(build_server(load_token()), PORT)
