"""Unified diffs that replace a range of lines (TDD §4.1, `generate_latex_diff`),
and the lines themselves (`read_latex_lines`).

The diff is built by hand rather than with difflib, because difflib writes no
`\\ No newline at end of file` marker and `git apply` rejects such a patch. The
change is one contiguous range, so the diff is one hunk with three lines of
context. Line endings (LF or CRLF) and a missing final newline are preserved.
Nothing is written to disk.
"""

from latex_mcp.paths import ToolInputError

CONTEXT = 3
MAX_REPLACEMENT_CHARS = 20_000
MAX_READ_LINES = 40


def _check_range(lines: list[str], display_path: str, line_start: int, line_end: int) -> None:
    if not 1 <= line_start <= line_end <= len(lines):
        raise ToolInputError(
            f"lines {line_start} to {line_end} are outside {display_path}, "
            f"which has {len(lines)} lines"
        )


def read_lines(original: str, display_path: str, line_start: int, line_end: int) -> str:
    """Lines line_start to line_end verbatim, joined with LF, without the final
    line break: the text a replacement for `replace_lines` starts from."""
    lines = original.splitlines(keepends=True)
    _check_range(lines, display_path, line_start, line_end)
    if line_end - line_start + 1 > MAX_READ_LINES:
        raise ToolInputError(f"at most {MAX_READ_LINES} lines can be read at once")
    return "\n".join(line.rstrip("\r\n") for line in lines[line_start - 1 : line_end])


def replace_lines(
    original: str, display_path: str, line_start: int, line_end: int, replacement: str
) -> str:
    lines = original.splitlines(keepends=True)
    _check_range(lines, display_path, line_start, line_end)
    if len(replacement) > MAX_REPLACEMENT_CHARS:
        raise ToolInputError(f"the replacement is longer than {MAX_REPLACEMENT_CHARS} characters")

    ending = "\r\n" if lines[line_start - 1].endswith("\r\n") else "\n"
    body = replacement.replace("\r\n", "\n")
    if body.endswith("\n"):
        body = body[:-1]
    new = [line + ending for line in body.split("\n")] if replacement else []
    replaces_last_line = line_end == len(lines)
    if replaces_last_line and new and not lines[-1].endswith("\n"):
        new[-1] = new[-1].removesuffix(ending)

    old = lines[line_start - 1 : line_end]
    if old == new:
        raise ToolInputError("the replacement leaves the lines unchanged")

    before = lines[max(0, line_start - 1 - CONTEXT) : line_start - 1]
    after = lines[line_end : line_end + CONTEXT]
    old_hunk, new_hunk = before + old + after, before + new + after
    first = line_start - len(before)

    def span(start: int, count: int) -> str:
        return f"{start if count else start - 1},{count}"

    out = [
        f"--- a/{display_path}\n",
        f"+++ b/{display_path}\n",
        f"@@ -{span(first, len(old_hunk))} +{span(first, len(new_hunk))} @@\n",
    ]

    def write(prefix: str, line: str) -> None:
        out.append(prefix + line)
        if not line.endswith("\n"):
            out.append("\n\\ No newline at end of file\n")

    for line in before:
        write(" ", line)
    for line in old:
        write("-", line)
    for line in new:
        write("+", line)
    for line in after:
        write(" ", line)
    return "".join(out)
