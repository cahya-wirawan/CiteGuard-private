"""The development set tooling (benchmarks/dev, P-06): the arXiv source, the
chapter and its bibliography, the seeded copy, the bibliography mapping and the
checks.

Every paper, title and number here is fictional, the e-prints are built in the
test, and arXiv is replaced by an httpx mock transport: nothing is downloaded."""

import csv
import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from citeguard_bench.__main__ import main
from citeguard_bench.dev.bibmap import map_bib, normalize_title, parse_licence
from citeguard_bench.dev.chapter import (
    apply_errors,
    build_chapter,
    one_sentence_per_line,
    seed,
    strip_comments,
    strip_disabled,
)
from citeguard_bench.dev.check import check
from citeguard_bench.dev.records import (
    DevError,
    DevPaperRecord,
    SeededError,
    load_seeded_errors,
    load_source,
)
from citeguard_bench.dev.source import prepare_source, unpack
from pydantic import ValidationError

DEV = Path(__file__).resolve().parents[1] / "dev"
BENCHMARK = Path(__file__).resolve().parents[1] / "data"
ARXIV_ID = "2611.00001v2"

MAIN = r"""\documentclass{article}
\begin{document}
\title{Fictional Paper}
\section{Introduction}
\label{sec:intro}
Tidal gauges drift by 3.1 mm per year~\cite{okafor2021}. % reviewer asked for this
% An old sentence that the authors commented out \cite{ghost2020}.
Earlier surveys covered 12 harbours \cite{lindqvist2019, okafor2021}.
\iffalse
Parked text \cite{ghost2020}.
\ifdefined\foo nested \fi
\fi
\input{sections/related}
\section{Method}
We do things \cite{method2022}.
\bibliography{IEEEabrv,refs}
\end{document}
"""
RELATED = r"""\section{Related Work}
\subsection{Gauges}
The tidal model of \citet{brandt2020} reaches 0.82 correlation, 50\% better.
\begin{comment}
Hidden \cite{ghost2020}.
\end{comment}
"""
REFS = r"""@article{okafor2021,
  title = {Drift in {T}idal Gauges},
  author = {Okafor, Ada},
  year = {2021},
  journal = {Journal of Fictional Oceans}
}
@inproceedings{lindqvist2019,
  title = {A Survey of Harbours},
  author = {Lindqvist, Bo},
  year = {2019},
  eprint = {1905.00002},
  archivePrefix = {arXiv}
}
@article{method2022, title = {Methods}, year = {2022}}
@article{unused2018, title = {Never Cited}, year = {2018}}
"""


def tar_gz(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


EPRINT = tar_gz({"main.tex": MAIN, "sections/related.tex": RELATED, "refs.bib": REFS})


def source_toml(sha256: str = "", sections: str = '["Introduction", "Related Work"]') -> str:
    return (
        f'arxiv_id = "{ARXIV_ID}"\nlicence = "CC-BY-4.0"\nsha256 = "{sha256}"\n'
        f'main = "main.tex"\nsections = {sections}\nbib = []\n'
    )


@pytest.fixture
def dev(tmp_path: Path) -> Path:
    """An empty development set with the fictional source chosen."""
    target = tmp_path / "dev"
    target.mkdir()
    (target / "source.toml").write_text(source_toml())
    (target / "papers.csv").write_text("cite_key,arxiv_id,title,year,licence,sha256\n")
    (target / "seeded_errors.jsonl").write_text("")
    return target


def serving(content: bytes, status: int = 200) -> tuple[httpx.Client, list[str]]:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(status, content=content)

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def built(dev: Path) -> Path:
    client, _ = serving(EPRINT)
    source = load_source(dev)
    assert source is not None
    root = prepare_source(dev, source, client, record_hash=True)
    source = load_source(dev)
    assert source is not None
    build_chapter(dev, source, root)
    return dev / "build"


# --- the committed files -------------------------------------------------------


def test_the_committed_development_set_passes_its_check() -> None:
    report = check(DEV, BENCHMARK)
    assert report.ok, report.errors


def test_the_committed_source_is_pinned() -> None:
    source = load_source(DEV)
    assert source is not None and source.sha256 is not None


def test_an_empty_arxiv_id_means_no_source_chosen_yet(dev: Path) -> None:
    (dev / "source.toml").write_text('arxiv_id = ""\nlicence = ""\nsha256 = ""\n')
    assert load_source(dev) is None


def test_dev_paper_records_take_the_source_bibtex_keys() -> None:
    row = {"arxiv_id": "2501.00003v1", "title": "T", "year": 2025, "licence": "CC0-1.0"}
    for key in ("masuyama2025retrieval", "LAP24", "hrtf_field"):
        assert DevPaperRecord.model_validate({**row, "cite_key": key}).pdf_name == f"{key}.pdf"
    with pytest.raises(ValidationError):
        DevPaperRecord.model_validate({**row, "cite_key": "../etc/passwd"})


# --- the source ------------------------------------------------------------------


def test_the_first_download_records_the_hash_and_later_runs_reuse_the_copy(dev: Path) -> None:
    source = load_source(dev)
    assert source is not None
    client, seen = serving(EPRINT)
    root = prepare_source(dev, source, client, record_hash=True)
    assert seen == [f"https://arxiv.org/e-print/{ARXIV_ID}"]
    assert (root / "sections" / "related.tex").exists()
    digest = hashlib.sha256(EPRINT).hexdigest()
    pinned = load_source(dev)
    assert pinned is not None and pinned.sha256 == digest

    prepare_source(dev, pinned, client)
    assert len(seen) == 1


def test_without_a_hash_the_source_is_not_downloaded(dev: Path) -> None:
    source = load_source(dev)
    assert source is not None
    client, seen = serving(EPRINT)
    with pytest.raises(DevError, match="--record-hash"):
        prepare_source(dev, source, client)
    assert seen == []


def test_a_changed_source_on_arxiv_is_refused_and_not_kept(dev: Path) -> None:
    (dev / "source.toml").write_text(source_toml("0" * 64))
    source = load_source(dev)
    assert source is not None
    client, _ = serving(EPRINT)
    with pytest.raises(DevError, match="sha256 mismatch"):
        prepare_source(dev, source, client)
    assert not (dev / "build" / f"{ARXIV_ID}.eprint").exists()


def test_a_paper_without_latex_source_is_reported(dev: Path) -> None:
    source = load_source(dev)
    assert source is not None
    client, _ = serving(b"%PDF-1.7 ...")
    with pytest.raises(DevError, match="only a PDF"):
        prepare_source(dev, source, client, record_hash=True)


def test_a_single_gzipped_file_is_saved_as_main_tex(tmp_path: Path) -> None:
    unpack(gzip.compress(MAIN.encode()), tmp_path)
    assert (tmp_path / "main.tex").read_text() == MAIN


def test_a_member_outside_the_directory_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "out"
    target.mkdir()
    with pytest.raises(DevError, match="unsafe member"):
        unpack(tar_gz({"../escape.tex": "x"}), target)
    assert not (tmp_path / "escape.tex").exists()


def test_an_absolute_member_lands_inside_the_directory(tmp_path: Path) -> None:
    unpack(tar_gz({"/etc/escape.tex": "x"}), tmp_path)
    assert (tmp_path / "etc" / "escape.tex").read_text() == "x"


def test_a_link_leaving_the_directory_is_refused(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo("refs.bib")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        archive.addfile(info)
    with pytest.raises(DevError, match="unsafe member"):
        unpack(buffer.getvalue(), tmp_path)


# --- the chapter ---------------------------------------------------------------


def test_comments_are_dropped_but_escaped_percent_signs_kept() -> None:
    text = "a 50\\% gain % note\n% whole line\n\\\\% after a line break\n"
    assert strip_comments(text) == "a 50\\% gain\n\\\\\n"


def test_disabled_blocks_are_dropped_with_nested_conditionals() -> None:
    text = "keep\n\\iffalse\nold \\ifx a b x \\else y \\fi more\n\\fi\nalso keep\n"
    assert strip_disabled(text) == "keep\n\nalso keep\n"
    with pytest.raises(DevError, match="no matching"):
        strip_disabled("\\iffalse never closed")


def test_the_chapter_holds_the_chosen_sections_without_hidden_text(dev: Path) -> None:
    build = built(dev)
    chapter = (build / "chapter_clean.tex").read_text()
    assert "\\section{Introduction}" in chapter
    assert "\\section{Related Work}" in chapter and "\\subsection{Gauges}" in chapter
    assert "\\section{Method}" not in chapter and "method2022" not in chapter
    assert "ghost2020" not in chapter and "reviewer" not in chapter
    assert "50\\% better" in chapter
    assert chapter.startswith("% CiteGuard development set (P-06)")


def test_the_bibliography_holds_the_cited_entries_in_citation_order(dev: Path) -> None:
    build = built(dev)
    references = (build / "references.bib").read_text()
    assert [
        line.split("{")[1].rstrip(",") for line in references.splitlines() if line.startswith("@")
    ] == [
        "okafor2021",
        "lindqvist2019",
    ]
    assert "title = {Drift in {T}idal Gauges}" in references


def test_cited_keys_missing_from_the_bib_are_reported(dev: Path) -> None:
    client, _ = serving(EPRINT)
    source = load_source(dev)
    assert source is not None
    root = prepare_source(dev, source, client, record_hash=True)
    result = build_chapter(dev, source, root)
    assert result.cited_keys == ["okafor2021", "lindqvist2019", "brandt2020"]
    assert result.missing_keys == ["brandt2020"]
    assert result.citations == 4


def test_an_unknown_section_lists_the_headings(dev: Path) -> None:
    (dev / "source.toml").write_text(source_toml(sections='["Background"]'))
    with pytest.raises(DevError, match="Introduction; Related Work; Gauges; Method"):
        built(dev)


def test_running_text_gets_one_sentence_per_line() -> None:
    text = (
        "\\section{Gauges}\n"
        "Gauges drift, e.g. Harbour gauges. Okafor et al. Report it \\cite{okafor2021}. "
        "J. Brandt agrees! \\citet{brandt2020} models tides (see Fig. 2). Done? Yes.\n"
        "A note\\footnote{First. Second.} stays whole. Inline $x. Y$ math too. End.\n"
        "\\begin{equation}\n a. B \\end{equation}\n"
    )
    assert one_sentence_per_line(text).splitlines() == [
        "\\section{Gauges}",
        "Gauges drift, e.g. Harbour gauges.",
        "Okafor et al. Report it \\cite{okafor2021}.",
        "J. Brandt agrees!",
        "\\citet{brandt2020} models tides (see Fig. 2).",
        "Done?",
        "Yes.",
        "A note\\footnote{First. Second.} stays whole.",
        "Inline $x. Y$ math too.",
        "End.",
        "\\begin{equation}",
        " a. B \\end{equation}",
    ]


def committed_source(
    licence: str = "CC-BY-4.0", authors: str = '["Ada Okafor", "Bo Lindqvist"]'
) -> str:
    return source_toml().replace('"CC-BY-4.0"', f'"{licence}"') + (
        f'commit_chapter = true\ntitle = "Fictional Paper"\nauthors = {authors}\n'
    )


def test_a_committed_chapter_goes_to_chapter_with_its_attribution(dev: Path) -> None:
    (dev / "source.toml").write_text(committed_source())
    built(dev)
    chapter = (dev / "chapter" / "chapter_clean.tex").read_text()
    assert '% From "Fictional Paper" by Ada Okafor, Bo Lindqvist,' in chapter
    assert f"https://arxiv.org/abs/{ARXIV_ID}, licensed under CC BY 4.0" in chapter
    assert "% Changes: only the sections above" in chapter
    assert (dev / "chapter" / "references.bib").exists()
    assert not (dev / "build" / "chapter_clean.tex").exists()

    (dev / "seeded_errors.jsonl").write_text(error("S01", "3.1 mm", "1.3 mm").model_dump_json())
    seed(dev, load_seeded_errors(dev))
    assert "1.3 mm" in (dev / "build" / "chapter_seeded.tex").read_text()
    assert check(dev, BENCHMARK).ok


@pytest.mark.parametrize(
    ("toml", "message"),
    [
        (committed_source(licence="arXiv-nonexclusive-1.0"), "does not allow sharing"),
        (committed_source(licence="CC-BY-NC-4.0"), "does not allow sharing"),
        (committed_source(authors="[]"), "needs title and authors"),
    ],
)
def test_only_a_licence_that_allows_it_and_an_attribution_commit_a_chapter(
    dev: Path, toml: str, message: str
) -> None:
    (dev / "source.toml").write_text(toml)
    with pytest.raises(DevError, match=message):
        load_source(dev)


def test_the_check_reports_a_missing_or_stale_committed_chapter(dev: Path) -> None:
    (dev / "source.toml").write_text(committed_source())
    assert any("missing; run `dev chapter`" in e for e in check(dev, BENCHMARK).errors)
    built(dev)
    toml = (dev / "source.toml").read_text().replace('"Fictional Paper"', '"Renamed Paper"')
    (dev / "source.toml").write_text(toml)
    assert any("not built from source.toml" in e for e in check(dev, BENCHMARK).errors)


def test_the_check_refuses_a_committed_chapter_the_source_does_not_allow(dev: Path) -> None:
    (dev / "chapter").mkdir()
    (dev / "chapter" / "chapter_clean.tex").write_text("text\n")
    assert any("does not set commit_chapter" in e for e in check(dev, BENCHMARK).errors)


# --- the seeded copy -----------------------------------------------------------


def error(error_id: str, find: str, replace: str) -> SeededError:
    return SeededError(
        error_id=error_id, failure_mode="numeric_drift", find=find, replace=replace, note="n"
    )


def test_seeded_errors_keep_line_numbers_and_record_where_they_are(dev: Path) -> None:
    build = built(dev)
    (dev / "seeded_errors.jsonl").write_text(
        json.dumps(
            {
                "error_id": "S01",
                "failure_mode": "numeric_drift",
                "find": "3.1 mm",
                "replace": "1.3 mm",
                "note": "okafor2021 reports 3.1 mm per year",
            }
        )
        + "\n"
    )
    placed = seed(dev, load_seeded_errors(dev))
    clean = (build / "chapter_clean.tex").read_text().splitlines()
    seeded = (build / "chapter_seeded.tex").read_text().splitlines()
    assert len(clean) == len(seeded)
    line = placed[0].line
    assert "3.1 mm" in clean[line - 1] and "1.3 mm" in seeded[line - 1]
    assert placed[0].cite_keys == ["okafor2021"]
    recorded = json.loads((build / "seeded.jsonl").read_text())
    assert recorded["line"] == line and recorded["error_id"] == "S01"


@pytest.mark.parametrize(
    ("errors", "message"),
    [
        ([error("S01", "absent", "x")], "does not occur"),
        ([error("S01", "drift", "x")], "occurs 2 times"),
        ([error("S01", "Tidal", "x"), error("S02", "3.1", "1.3")], "one error per line"),
    ],
)
def test_ambiguous_seeded_errors_are_refused(errors: list[SeededError], message: str) -> None:
    chapter = "Tidal gauges drift by 3.1 mm \\cite{a2020}.\nThe tidal model drifts too.\n"
    with pytest.raises(DevError, match=message):
        apply_errors(chapter, errors)


def test_a_seeded_error_stays_on_one_line() -> None:
    with pytest.raises(ValidationError, match="one line"):
        error("S01", "a", "b\nc")


# --- mapping the bibliography -------------------------------------------------


def feed(*entries: tuple[str, str, str]) -> str:
    items = "".join(
        f"<entry><id>http://arxiv.org/abs/{i}</id><title>{t}</title>"
        f"<published>{p}T00:00:00Z</published></entry>"
        for i, t, p in entries
    )
    return f'<feed xmlns="http://www.w3.org/2005/Atom">{items}</feed>'


def oai(licence: str) -> str:
    return (
        '<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><GetRecord><record><metadata>'
        f'<arXiv xmlns="http://arxiv.org/OAI/arXiv/"><license>{licence}</license></arXiv>'
        "</metadata></record></GetRecord></OAI-PMH>"
    )


def arxiv_api(request: httpx.Request) -> httpx.Response:
    query = {k: v[0] for k, v in parse_qs(urlparse(str(request.url)).query).items()}
    if "oaipmh" in request.url.host:
        return httpx.Response(200, text=oai("http://creativecommons.org/licenses/by/4.0/"))
    if query.get("id_list") == "1905.00002":
        return httpx.Response(
            200, text=feed(("1905.00002v3", "A Survey of Harbours", "2019-05-01"))
        )
    search = query.get("search_query", "")
    if "drift" in search and search.startswith('ti:"'):
        return httpx.Response(
            200, text=feed(("2104.00004v1", "Drift in Tidal Gauges.", "2021-04-01"))
        )
    if "tidal" in search:
        return httpx.Response(200, text=feed(("2003.00005v1", "The Tidal Models", "2020-03-01")))
    return httpx.Response(200, text=feed())


def test_matched_preprints_are_added_and_the_rest_listed(dev: Path) -> None:
    built(dev)
    (dev / "build" / "references.bib").write_text(
        (dev / "build" / "references.bib").read_text()
        + "@article{brandt2020, title = {The Tidal Model}, year = {2020}}\n"
        + "@article{nowhere2017, title = {Unknown}, year = {2017}}\n"
    )
    pauses: list[float] = []
    client = httpx.Client(transport=httpx.MockTransport(arxiv_api))
    result = map_bib(dev, BENCHMARK, client, sleep=pauses.append)

    statuses = {row.bib_key: row.status for row in result.rows}
    assert statuses == {
        "okafor2021": "matched",
        "lindqvist2019": "matched",
        "brandt2020": "similar",
        "nowhere2017": "not-found",
    }
    assert result.added == ["okafor2021", "lindqvist2019"]
    with (dev / "papers.csv").open() as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0] == {
        "cite_key": "okafor2021",
        "arxiv_id": "2104.00004v1",
        "title": "Drift in Tidal Gauges.",
        "year": "2021",
        "licence": "CC-BY-4.0",
        "sha256": "",
    }
    assert rows[1]["arxiv_id"] == "1905.00002v3"
    with (dev / "bib_map.csv").open() as handle:
        mapped = {r["bib_key"]: r for r in csv.DictReader(handle)}
    assert mapped["brandt2020"]["arxiv_id"] == "2003.00005v1"
    assert all(p == 3.0 for p in pauses) and len(pauses) >= 6

    again = map_bib(dev, BENCHMARK, client, sleep=pauses.append)
    assert again.added == []


def test_a_paper_in_the_benchmark_is_never_added(dev: Path, tmp_path: Path) -> None:
    built(dev)
    benchmark = tmp_path / "bench"
    benchmark.mkdir()
    (benchmark / "papers.csv").write_text(
        "cite_key,arxiv_id,title,year,licence,sha256\n"
        "okafor2021,2104.00004v1,Drift in Tidal Gauges,2021,CC-BY-4.0,\n"
    )
    client = httpx.Client(transport=httpx.MockTransport(arxiv_api))
    result = map_bib(dev, benchmark, client, sleep=lambda _: None)
    assert {r.bib_key: r.status for r in result.rows}["okafor2021"] == "in-benchmark"
    assert "okafor2021" not in result.added

    report = check(dev, benchmark)
    assert report.ok
    (dev / "papers.csv").write_text(
        "cite_key,arxiv_id,title,year,licence,sha256\n"
        "okafor2021,2104.00004v2,Drift in Tidal Gauges,2021,CC-BY-4.0,\n"
    )
    report = check(dev, benchmark)
    assert any("no paper may be in both sets" in e for e in report.errors)


def test_titles_are_compared_without_case_accents_or_punctuation() -> None:
    assert normalize_title("Ångström-Scale {T}idal: Gauges!") == "angstrom scale t idal gauges"
    assert normalize_title("Drift in Tidal Gauges.") == normalize_title("drift in tidal gauges")


def test_licences_outside_the_allowed_set_are_unknown() -> None:
    assert parse_licence(oai("http://arxiv.org/licenses/nonexclusive-distrib/1.0/")) == (
        "arXiv-nonexclusive-1.0"
    )
    assert parse_licence(oai("http://creativecommons.org/licenses/by/3.0/")) is None


# --- the check and the command line ------------------------------------------


def test_the_check_warns_about_unindexed_and_uncited_papers(dev: Path) -> None:
    built(dev)
    (dev / "papers.csv").write_text(
        "cite_key,arxiv_id,title,year,licence,sha256\n"
        "okafor2021,2104.00004v1,Drift in Tidal Gauges,2021,CC-BY-4.0,\n"
        "method2022,2201.00006v1,Methods,2022,CC-BY-4.0,\n"
    )
    report = check(dev, BENCHMARK)
    assert report.ok, report.errors
    assert any(w.startswith("lindqvist2019: cited but not in papers.csv") for w in report.warnings)
    assert any(w.startswith("method2022: in papers.csv but not cited") for w in report.warnings)


def test_the_check_reports_a_seeded_error_that_no_longer_applies(dev: Path) -> None:
    built(dev)
    (dev / "seeded_errors.jsonl").write_text(
        error("S01", "not in the chapter", "x").model_dump_json() + "\n"
    )
    assert any("does not occur" in e for e in check(dev, BENCHMARK).errors)


def test_the_command_line_runs_the_steps(dev: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["dev", "--dir", str(dev), "check"]) == 0
    assert main(["dev", "--dir", str(dev), "chapter"]) == 1
    assert "--record-hash" in capsys.readouterr().err
    assert main(["dev", "--dir", str(dev), "seed"]) == 1
    assert "run `dev chapter` first" in capsys.readouterr().err


def test_a_refusal_for_load_is_retried_after_its_retry_after(dev: Path) -> None:
    built(dev)
    refused: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if not refused:
            refused.append(str(request.url))
            return httpx.Response(429, headers={"Retry-After": "7"})
        return arxiv_api(request)

    pauses: list[float] = []
    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = map_bib(dev, BENCHMARK, client, sleep=pauses.append)
    assert result.errors == []
    assert result.added == ["okafor2021", "lindqvist2019"]
    assert pauses[0] == 7.0


def test_lookups_stop_when_arxiv_keeps_refusing(dev: Path) -> None:
    built(dev)
    (dev / "build" / "references.bib").write_text(
        "".join(f"@article{{k{i}2020, title = {{Paper {i}}}, year = {{2020}}}}\n" for i in range(6))
    )
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(429)

    pauses: list[float] = []
    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = map_bib(dev, BENCHMARK, client, sleep=pauses.append)
    assert result.rows == []
    assert len(requests) == 3 * 4  # three entries, each tried four times
    assert pauses[:4] == [10.0, 20.0, 40.0, 3.0]
    assert result.errors[0] == "k02020: arXiv lookup failed (429 from export.arxiv.org)"
    assert "3 entries were not looked up" in result.errors[-1]


def test_manual_rows_survive_a_new_run_and_are_not_looked_up(dev: Path) -> None:
    built(dev)
    (dev / "bib_map.csv").write_text(
        "bib_key,status,arxiv_id,licence,bib_title,arxiv_title\n"
        "okafor2021,manual,2104.00009v1,CC0-1.0,Drift in Tidal Gauges,Gauges Drift\n"
    )
    searched: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        searched.append(str(request.url))
        return arxiv_api(request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = map_bib(dev, BENCHMARK, client, sleep=lambda _: None)
    assert [row.bib_key for row in result.rows] == ["lindqvist2019"]
    assert not any("drift" in url for url in searched)
    with (dev / "bib_map.csv").open() as handle:
        rows = list(csv.DictReader(handle))
    assert [r["bib_key"] for r in rows] == ["okafor2021", "lindqvist2019"]
    assert rows[0]["status"] == "manual" and rows[0]["arxiv_id"] == "2104.00009v1"
