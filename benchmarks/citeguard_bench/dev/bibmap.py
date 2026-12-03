"""Finding the arXiv preprint of each cited BibTeX entry.

Published papers usually cite the venue version, so the `.bib` rarely carries an
arXiv ID. Each entry the chapter cites is looked up on the arXiv API: by the ID in
the entry when there is one, otherwise by its title. A preprint whose title equals
the entry's (after normalisation) is `matched`, its licence is read from arXiv's
OAI-PMH record, and it is added to papers.csv with an empty sha256. Everything
else is only listed in bib_map.csv for a person to decide: `similar` (a close
title, or an ID whose title differs), `not-found` (journal-only papers, which
CiteGuard should then report as missing from the corpus), `licence-unknown` and
`in-benchmark` (EVALUATION.md: no paper is in both sets).

arXiv asks automated clients for no more than one request every three seconds.
"""

import csv
import difflib
import re
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree

import httpx
from latex_mcp.bibtex import RawEntry
from latex_mcp.bibtex import arxiv_id as bib_arxiv_id
from pydantic import ValidationError

from citeguard_bench.dataset import PAPER_COLUMNS, PAPERS
from citeguard_bench.dev.chapter import bib_title, read_references
from citeguard_bench.dev.records import BIB_MAP, DevPaperRecord
from citeguard_bench.fetch import DELAY, arxiv_client

API = "https://export.arxiv.org/api/query"
OAI = "https://oaipmh.arxiv.org/oai"
ATOM = {"atom": "http://www.w3.org/2005/Atom"}
SIMILAR = 0.85
# A refusal for load is retried this often, first after BACKOFF seconds and then
# twice as long each time; after FAILURES entries in a row fail, the run stops.
RETRIES = 3
BACKOFF = 10.0
MAX_WAIT = 120.0
FAILURES = 3
LICENCES = {
    "creativecommons.org/licenses/by/4.0": "CC-BY-4.0",
    "creativecommons.org/licenses/by-sa/4.0": "CC-BY-SA-4.0",
    "creativecommons.org/licenses/by-nc/4.0": "CC-BY-NC-4.0",
    "creativecommons.org/licenses/by-nc-sa/4.0": "CC-BY-NC-SA-4.0",
    "creativecommons.org/licenses/by-nc-nd/4.0": "CC-BY-NC-ND-4.0",
    "creativecommons.org/publicdomain/zero/1.0": "CC0-1.0",
    "arxiv.org/licenses/nonexclusive-distrib/1.0": "arXiv-nonexclusive-1.0",
}
BIB_MAP_COLUMNS = ["bib_key", "status", "arxiv_id", "licence", "bib_title", "arxiv_title"]

Status = Literal["matched", "similar", "not-found", "licence-unknown", "in-benchmark", "bad-key"]


@dataclass
class Preprint:
    arxiv_id: str  # with its version
    title: str
    year: int


@dataclass
class BibMapRow:
    bib_key: str
    status: Status
    bib_title: str
    preprint: Preprint | None = None
    licence: str | None = None


@dataclass
class BibMapResult:
    rows: list[BibMapRow] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def normalize_title(title: str) -> str:
    text = unicodedata.normalize("NFKD", title.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", text))


def parse_feed(feed: str) -> list[Preprint]:
    preprints = []
    for entry in ElementTree.fromstring(feed).findall("atom:entry", ATOM):
        entry_id = entry.findtext("atom:id", "", ATOM)
        title = " ".join(entry.findtext("atom:title", "", ATOM).split())
        published = entry.findtext("atom:published", "", ATOM)
        if "/abs/" not in entry_id or not title or not published[:4].isdigit():
            continue
        identifier = entry_id.split("/abs/", 1)[1]
        preprints.append(Preprint(identifier, title, int(published[:4])))
    return preprints


def parse_licence(record: str) -> str | None:
    for element in ElementTree.fromstring(record).iter():
        if element.tag.rsplit("}", 1)[-1] == "license" and element.text:
            url = re.sub(r"^https?://(www\.)?", "", element.text.strip()).rstrip("/")
            return LICENCES.get(url)
    return None


class _Arxiv:
    def __init__(self, client: httpx.Client, sleep: Callable[[float], None]) -> None:
        self.client, self.sleep, self.first = client, sleep, True

    def get(self, url: str, params: dict[str, str]) -> str:
        """One request, three seconds after the previous one; a refusal for load
        (429, 503) is retried after its Retry-After, or after a growing pause."""
        wait = DELAY
        for attempt in range(RETRIES + 1):
            if not self.first or attempt:
                self.sleep(wait)
            self.first = False
            response = self.client.get(url, params=params)
            if response.status_code not in (429, 503) or attempt == RETRIES:
                break
            wait = _retry_after(response) or BACKOFF * 2**attempt
        response.raise_for_status()
        return response.text

    def by_id(self, identifier: str) -> list[Preprint]:
        return parse_feed(self.get(API, {"id_list": identifier, "max_results": "1"}))

    def by_title(self, title: str) -> list[Preprint]:
        words = normalize_title(title)
        found = parse_feed(self.get(API, {"search_query": f'ti:"{words}"', "max_results": "5"}))
        if not found:
            terms = [w for w in words.split() if len(w) > 3][:10]
            if terms:
                query = " AND ".join(f"ti:{w}" for w in terms)
                found = parse_feed(self.get(API, {"search_query": query, "max_results": "5"}))
        return found

    def licence(self, arxiv_id: str) -> str | None:
        identifier = re.sub(r"v\d+$", "", arxiv_id)
        params = {
            "verb": "GetRecord",
            "identifier": f"oai:arXiv.org:{identifier}",
            "metadataPrefix": "arXiv",
        }
        return parse_licence(self.get(OAI, params))


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after", "")
    return min(float(value), MAX_WAIT) if value.isdigit() else None


def _best(title: str, preprints: list[Preprint]) -> tuple[Preprint | None, float]:
    wanted = normalize_title(title)
    scored = [
        (difflib.SequenceMatcher(None, wanted, normalize_title(p.title)).ratio(), p)
        for p in preprints
    ]
    if not scored:
        return None, 0.0
    ratio, preprint = max(scored, key=lambda item: item[0])
    return preprint, ratio


def look_up(arxiv: _Arxiv, key: str, entry: RawEntry, benchmark: set[str]) -> BibMapRow:
    title = bib_title(entry)
    given = bib_arxiv_id(entry)
    preprint, ratio = _best(title, arxiv.by_id(given) if given else arxiv.by_title(title))
    if preprint is None or ratio < SIMILAR:
        return BibMapRow(key, "not-found", title)
    if ratio < 1.0:
        return BibMapRow(key, "similar", title, preprint)
    if re.sub(r"v\d+$", "", preprint.arxiv_id) in benchmark:
        return BibMapRow(key, "in-benchmark", title, preprint)
    licence = arxiv.licence(preprint.arxiv_id)
    if licence is None:
        return BibMapRow(key, "licence-unknown", title, preprint)
    return BibMapRow(key, "matched", title, preprint, licence)


def map_bib(
    directory: Path,
    benchmark_dir: Path,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> BibMapResult:
    entries = read_references(directory)
    benchmark = _arxiv_ids(benchmark_dir / PAPERS)
    manual = _manual_rows(directory / BIB_MAP)
    result = BibMapResult()
    own_client = client is None
    arxiv = _Arxiv(client or arxiv_client(), sleep)
    failures = 0
    try:
        for index, (key, entry) in enumerate(entries.items()):
            if key in manual:
                continue
            if failures == FAILURES:
                result.errors.append(
                    f"stopped after {FAILURES} failed lookups in a row; "
                    f"{len(entries) - index} entries were not looked up, "
                    "try again later"
                )
                break
            try:
                result.rows.append(look_up(arxiv, key, entry, benchmark))
                failures = 0
            except (httpx.HTTPError, ElementTree.ParseError) as error:
                failures += 1
                result.errors.append(f"{key}: arXiv lookup failed ({_reason(error)})")
    finally:
        if own_client:
            arxiv.client.close()
    result.added = _add_papers(directory / PAPERS, result.rows)
    _write_bib_map(directory / BIB_MAP, list(entries), result.rows, manual)
    return result


def _reason(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        return f"{error.response.status_code} from {error.request.url.host}"
    return str(error) or type(error).__name__


def _arxiv_ids(path: Path) -> set[str]:
    if not path.exists():
        return set()
    with path.open(newline="", encoding="utf-8") as handle:
        return {re.sub(r"v\d+$", "", row["arxiv_id"]) for row in csv.DictReader(handle)}


def _manual_rows(path: Path) -> dict[str, dict[str, str]]:
    """Rows a person set to `manual` (a preprint found under another title); they
    are kept as they are and not looked up again."""
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as handle:
        return {r["bib_key"]: r for r in csv.DictReader(handle) if r["status"] == "manual"}


def _write_bib_map(
    path: Path, keys: list[str], rows: list[BibMapRow], manual: dict[str, dict[str, str]]
) -> None:
    looked_up = {row.bib_key: _bib_map_line(row) for row in rows}
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=BIB_MAP_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for key in keys:
            if (line := manual.get(key) or looked_up.get(key)) is not None:
                writer.writerow(line)


def _bib_map_line(row: BibMapRow) -> dict[str, str]:
    return {
        "bib_key": row.bib_key,
        "status": row.status,
        "arxiv_id": row.preprint.arxiv_id if row.preprint else "",
        "licence": row.licence or "",
        "bib_title": row.bib_title,
        "arxiv_title": row.preprint.title if row.preprint else "",
    }


def _add_papers(path: Path, rows: list[BibMapRow]) -> list[str]:
    """Appends matched preprints to papers.csv; existing rows are never changed."""
    existing: list[dict[str, str]] = []
    if path.exists():
        with path.open(newline="", encoding="utf-8") as handle:
            existing = list(csv.DictReader(handle))
    keys = {r["cite_key"] for r in existing}
    ids = {re.sub(r"v\d+$", "", r["arxiv_id"]) for r in existing}
    added = []
    for row in rows:
        if row.status != "matched" or row.preprint is None or row.bib_key in keys:
            continue
        if re.sub(r"v\d+$", "", row.preprint.arxiv_id) in ids:
            continue
        values = {
            "cite_key": row.bib_key,
            "arxiv_id": row.preprint.arxiv_id,
            "title": row.preprint.title,
            "year": str(row.preprint.year),
            "licence": row.licence or "",
            "sha256": "",
        }
        try:
            DevPaperRecord.model_validate({**values, "sha256": None})
        except ValidationError:
            row.status = "bad-key"
            continue
        existing.append(values)
        added.append(row.bib_key)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=PAPER_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(existing)
    return added
