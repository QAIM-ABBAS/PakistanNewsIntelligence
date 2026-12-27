"""Unit tests for URL normalization and Google News link handling."""

from __future__ import annotations

from urllib.parse import quote

import pytest

from app.sources.urls import InvalidURL, is_google_news_url, normalize_url


def test_normalize_url_basic_canonical_form() -> None:
    assert (
        normalize_url(" HTTPS://Example.TEST:443/news/Story/?utm_source=x&b=2&a=1#top ")
        == "https://example.test/news/Story?a=1&b=2"
    )
    assert normalize_url("http://example.test:80/") == "http://example.test/"
    assert normalize_url("http://example.test:8080/a/") == "http://example.test:8080/a"


def test_normalize_url_removes_tracking_and_sorts_query() -> None:
    url = (
        "https://example.test/news?id=42&utm_campaign=c&fbclid=abc&utm_medium=m"
        "&ref=home&gclid=xyz&oc=5&b=two&a=one"
    )
    assert normalize_url(url) == "https://example.test/news?a=one&b=two&id=42"


def test_normalize_url_is_idempotent() -> None:
    url = normalize_url("https://www.irib-news.ir/fa/news/6003690/سازش-23-پرونده?utm_source=a#frag")
    assert normalize_url(url) == url


def test_normalize_url_percent_encodes_persian_and_normalizes_escapes() -> None:
    raw = "https://www.irib-news.ir/fa/news/6003690/سازش-23-پرونده"
    encoded = (
        "https://www.irib-news.ir/fa/news/6003690/"
        "%D8%B3%D8%A7%D8%B2%D8%B4-23-%D9%BE%D8%B1%D9%88%D9%86%D8%AF%D9%87"
    )
    assert normalize_url(raw) == encoded
    assert normalize_url(raw.replace("www.", "")) == encoded.replace("www.", "")
    assert normalize_url("https://example.test/a/%7eb%2fc/%2f") == (
        "https://example.test/a/~b%2Fc/%2F"
    )


def test_normalize_url_idna_and_ipv6_hosts() -> None:
    assert normalize_url("https://مثال.آزمایشی/") == "https://xn--mgbh0fb.xn--hgbk6aj7f53bba/"
    assert normalize_url("http://[::1]:8080/a") == "http://[::1]:8080/a"
    assert normalize_url("http://[::1]:80/a") == "http://[::1]/a"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "ftp://example.test/a",
        "example.test/news/1",
        "https:///no-host",
        "https://user:pass@example.test/a",
        "https://example.test:not-a-port/a",
        "https://example.test:99999/a",
        "http://[bad-ipv6/a",
    ],
)
def test_invalid_urls_are_rejected(raw: str) -> None:
    with pytest.raises(InvalidURL):
        normalize_url(raw)


def test_google_news_detection() -> None:
    assert is_google_news_url("https://news.google.com/rss/articles/abc?oc=5")
    assert is_google_news_url("https://news.google.co.uk/rss/search?q=Pakistan")
    assert not is_google_news_url("https://www.dawn.com/news/1")


def test_google_news_legacy_redirect_is_unwrapped() -> None:
    encoded = (
        "https://news.google.com/url?q=https%3A%2F%2Fwww.dawn.com%2Fnews%2F2053942"
        "%3Futm_source%3Dgoogle%26ref%3Dfeed&sa=U&ved=abc"
    )
    assert normalize_url(encoded) == "https://www.dawn.com/news/2053942"
    legacy = "https://news.google.com/url?url=https%3A%2F%2Fexample.test%2Fstory%2F"
    assert normalize_url(legacy) == "https://example.test/story"


def test_google_news_opaque_token_is_kept_without_tracking() -> None:
    wrapper = "https://news.google.com/rss/articles/CBMi4gFBVV95cUxNZ05EMVRP?oc=5"
    assert normalize_url(wrapper) == "https://news.google.com/rss/articles/CBMi4gFBVV95cUxNZ05EMVRP"


def test_google_news_unwrap_depth_is_bounded() -> None:
    url = "https://example.test/start"
    for _ in range(6):
        url = f"https://news.google.com/url?url={quote(url, safe='')}"
    result = normalize_url(url)
    assert result.startswith("https://news.google.com/")
