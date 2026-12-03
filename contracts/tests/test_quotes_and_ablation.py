"""The shared quote normalisation and the ablation profiles."""

import pytest
from citeguard_contracts import (
    AblationProfile,
    Switches,
    normalize_quote,
    parse_profile,
    quote_occurs_in,
    switches,
)


@pytest.mark.parametrize(
    ("raw", "normal"),
    [
        ("  several   spaces\tand\nlines ", "several spaces and lines"),
        ("the ﬁrst eﬀect", "the first effect"),  # ligatures
        ("an exper-\niment", "an experiment"),  # hyphenation at a line break
        ("an exper-  \n   iment", "an experiment"),
        ("state-of-the-art", "state-of-the-art"),  # a real hyphen stays
        ("2019-\n2021", "2019-\n2021".replace("\n", " ")),  # digits: not hyphenation
        ("zero​width soft­hyphen", "zerowidth softhyphen"),  # Cf removed
        ("ＡＢＣ full width", "ABC full width"),  # NFKC
        ("Accuracy of 94.2%", "Accuracy of 94.2%"),  # case preserved
    ],
)
def test_normalize_quote(raw: str, normal: str) -> None:
    assert normalize_quote(raw) == normal


def test_normalisation_is_idempotent() -> None:
    text = "An e​xper-\n iment with ﬁne   tuning."
    assert normalize_quote(normalize_quote(text)) == normalize_quote(text)


def test_quote_occurs_in_matches_across_layout_differences() -> None:
    page = "We report an accu-\nracy of 94.2 % on the\nﬁnal test set."
    assert quote_occurs_in("an accuracy of 94.2 % on the final test set", page)
    assert not quote_occurs_in("an accuracy of 94.3 % on the final test set", page)
    assert not quote_occurs_in("An accuracy of 94.2 %", page)  # case matters
    assert not quote_occurs_in("   ", page)  # an empty quote is never grounded


def test_profiles_match_the_evaluation_protocol() -> None:
    assert [p.value for p in AblationProfile] == [
        "full",
        "mono",
        "free-json",
        "dense-only",
        "no-cache",
        "unsanitized",
    ]


def test_each_profile_turns_off_only_its_factor() -> None:
    assert switches("full") == Switches()
    assert switches("no-cache") == Switches(claim_cache=False, author_memory=False)
    assert switches("unsanitized") == Switches(
        sanitize_evidence=False, judge_without_tools=False, hidden_text_filter=False
    )
    assert switches("dense-only") == Switches(lexical_retrieval=False, graph_retrieval=False)
    assert switches("free-json") == Switches(constrained_output=False)
    assert switches("mono") == Switches(multi_agent=False)


def test_parse_profile() -> None:
    assert parse_profile(None) is AblationProfile.FULL
    assert parse_profile("  ") is AblationProfile.FULL
    assert parse_profile(" Dense-Only ") is AblationProfile.DENSE_ONLY
    with pytest.raises(ValueError):
        switches("dense_only")
