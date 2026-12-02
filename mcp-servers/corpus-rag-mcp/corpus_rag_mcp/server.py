"""The corpus-rag-mcp server: read-only paper retrieval (TDD §4.2). Its tools
(search_paper_chunks, query_lightrag_graph, get_page_window,
get_paper_index_status) arrive in W2-04 and W2-05; until then it serves the
template only, with an empty tool list."""

from citeguard_mcp import create_server, load_token, serve
from fastmcp import FastMCP

from corpus_rag_mcp import __version__

NAME = "corpus-rag-mcp"
PORT = 8002


def build_server(token: str) -> FastMCP:
    return create_server(NAME, __version__, token)


def main() -> None:
    serve(build_server(load_token()), PORT)
