"""Unit tests for `config/sources.yaml` and the source config loader."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.sources.config import SourceConfig, enabled_sources, load_sources_config

ROOT = Path(__file__).resolve().parents[2]
SOURCES_YAML = ROOT / "config" / "sources.yaml"

# Final MVP source list approved by the owner on 2026-12-27.
EXPECTED_SOURCES = {
    "mehr-fa": {
        "url": "https://www.mehrnews.com/rss",
        "language": "fa",
        "fetch_pages": True,
    },
    "tasnim-fa": {
        "url": "https://www.tasnimnews.ir/fa/rss/feed/0/0/8/1/TopStories",
        "language": "fa",
        "fetch_pages": True,
    },
    "irib-news-fa": {
        "url": "https://www.irib-news.ir/fa/rss/allnews",
        "language": "fa",
        "fetch_pages": True,
    },
    "khabaronline-fa": {
        "url": "https://www.khabaronline.ir/feeds/",
        "language": "fa",
        "fetch_pages": True,
        "url_from": "guid",
    },
    "dawn-en": {
        "url": "https://www.dawn.com/feeds/pakistan/",
        "language": "en",
        "fetch_pages": False,  # feed text only
    },
    "irna-fa": {
        "type": "playwright",
        "url": "https://www.irna.ir/search?a=1&q=%D9%BE%D8%A7%DA%A9%D8%B3%D8%AA%D8%A7%D9%86&sort=date&tp=1001730",
        "language": "fa",
        "fetch_pages": False,  # Playwright adapter fetches article pages itself
        "listing_link_selector": "li.news .desc h3 a",
        "article_text_selector": ".item-text",
        "article_title_selector": "h1.title",
        "max_items": 20,
        "ignore_robots": True,  # owner-approved override for /search
        "browser_channel": "chrome",
        "browser_locale": "fa-IR",
        "browser_timezone": "Asia/Tehran",
        "accept_language": "fa-IR,fa,en-US,en",
        "browser_profile_dir": ".playwright-profiles/irna-fa",
    },
    "isna-fa": {
        "url": "https://www.isna.ir/rss",
        "language": "fa",
        "fetch_pages": False,  # feed-only
    },
}
ENABLED_SOURCE_IDS = {"dawn-en", "irna-fa"}
EXCLUDED_HOSTS = ("bbc.", "aljazeera", "khabarfarsi", "farsnews")
GOOGLE_NEWS_CONFIG = {
    "id": "google-news-en",
    "type": "google_news",
    "url": "https://news.google.com/rss/search?q=Pakistan&hl=en-US&gl=US&ceid=US:en",
    "language": "en",
    "fetch_pages": True,
}


def test_repo_sources_yaml_matches_approved_mvp_list() -> None:
    configs = load_sources_config(SOURCES_YAML)
    assert [config.id for config in configs] == [*list(EXPECTED_SOURCES), "google-news-en"]
    for config in configs[: len(EXPECTED_SOURCES)]:
        expected = EXPECTED_SOURCES[config.id]
        assert config.name
        assert config.type == expected.get("type", "rss")
        assert config.url == expected["url"]
        assert config.language == expected["language"]
        assert config.enabled is (config.id in ENABLED_SOURCE_IDS)
        assert config.fetch_pages is expected["fetch_pages"]
        assert config.url_from == expected.get("url_from", "link")
        assert config.fetch_interval_seconds > 0
        lowered = config.url.lower()
        assert not any(host in lowered for host in EXCLUDED_HOSTS), config.url
        if config.type == "playwright":
            assert config.listing_link_selector == expected["listing_link_selector"]
            assert config.article_text_selector == expected["article_text_selector"]
            assert config.article_title_selector == expected["article_title_selector"]
            assert config.max_items == expected["max_items"]
            assert config.ignore_robots is expected["ignore_robots"]
            assert config.browser_channel == expected["browser_channel"]
            assert config.browser_locale == expected["browser_locale"]
            assert config.browser_timezone == expected["browser_timezone"]
            assert config.accept_language == expected["accept_language"]
            assert config.browser_profile_dir == expected["browser_profile_dir"]

    google = configs[-1]
    assert google.type == GOOGLE_NEWS_CONFIG["type"]
    assert google.url == GOOGLE_NEWS_CONFIG["url"]
    assert google.language == GOOGLE_NEWS_CONFIG["language"]
    assert google.fetch_pages is GOOGLE_NEWS_CONFIG["fetch_pages"]
    assert google.enabled is False  # opt-in only, never collected unless the owner enables it
    assert google.fetch_interval_seconds > 0


def test_repo_sources_yaml_has_only_irna_and_dawn_enabled() -> None:
    configs = load_sources_config(SOURCES_YAML)
    assert [config.id for config in enabled_sources(configs)] == ["dawn-en", "irna-fa"]


def test_enabled_flag_switches_sources_off(tmp_path: Path) -> None:
    path = tmp_path / "sources.yaml"
    path.write_text(
        """
sources:
  - id: on-source
    name: Enabled Source
    url: https://example.test/feed
    language: en
    enabled: true
  - id: off-source
    name: Disabled Source
    url: https://example.test/off
    language: fa
    enabled: false
""",
        encoding="utf-8",
    )
    configs = load_sources_config(path)
    assert [config.id for config in configs] == ["on-source", "off-source"]
    assert [config.enabled for config in configs] == [True, False]
    assert [config.id for config in enabled_sources(configs)] == ["on-source"]


def test_minimal_source_uses_defaults(tmp_path: Path) -> None:
    path = tmp_path / "sources.yaml"
    path.write_text(
        """
sources:
  - id: minimal
    name: Minimal
    url: https://example.test/rss
    language: fa
""",
        encoding="utf-8",
    )
    (config,) = load_sources_config(path)
    assert isinstance(config, SourceConfig)
    assert config.type == "rss"
    assert config.enabled is True
    assert config.fetch_interval_seconds == 300
    assert config.fetch_pages is True
    assert config.url_from == "link"
    assert config.listing_link_selector is None
    assert config.max_items == 20
    assert config.site_delay_seconds == 2.0
    assert config.page_timeout_seconds == 30.0
    assert config.ignore_robots is False
    assert config.browser_channel is None
    assert config.browser_locale is None
    assert config.browser_timezone is None
    assert config.accept_language is None
    assert config.user_agent is None
    assert config.browser_profile_dir is None


def test_playwright_source_uses_defaults_and_requires_link_selector(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """
sources:
  - id: pw-source
    name: Playwright Source
    type: playwright
    url: https://example.test/search?q=test
    language: fa
    listing_link_selector: "li.result a"
""",
    )
    (config,) = load_sources_config(path)
    assert config.type == "playwright"
    assert config.listing_link_selector == "li.result a"
    assert config.article_text_selector is None
    assert config.max_items == 20
    assert config.site_delay_seconds == 2.0
    assert config.ignore_robots is False
    assert config.browser_channel is None
    assert config.browser_locale is None
    assert config.browser_timezone is None
    assert config.accept_language is None
    assert config.user_agent is None
    assert config.browser_profile_dir is None

    missing = _write(
        tmp_path,
        """
sources:
  - id: pw-source
    name: Playwright Source
    type: playwright
    url: https://example.test/search?q=test
    language: fa
""",
    )
    with pytest.raises(ValueError, match="listing_link_selector"):
        load_sources_config(missing)

    invalid = _write(
        tmp_path,
        """
sources:
  - id: pw-source
    name: Playwright Source
    type: playwright
    url: https://example.test/search?q=test
    language: fa
    listing_link_selector: "li a"
    max_items: 0
""",
    )
    with pytest.raises(ValueError, match="max_items"):
        load_sources_config(invalid)


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "sources.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_duplicate_ids_rejected(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """
sources:
  - id: same
    name: A
    url: https://example.test/a
    language: fa
  - id: same
    name: B
    url: https://example.test/b
    language: fa
""",
    )
    with pytest.raises(ValueError, match="duplicate source id"):
        load_sources_config(path)


@pytest.mark.parametrize(
    ("text", "match"),
    [
        (
            "sources:\n  - id: x\n    name: X\n    url: ftp://example.test/a\n    language: fa\n",
            "absolute http",
        ),
        (
            "sources:\n  - id: x\n    name: X\n    url: https://example.test/a\n    language: ur\n",
            "language",
        ),
        (
            "sources:\n  - id: Bad_ID\n    name: X\n    url: https://example.test/a\n"
            "    language: fa\n",
            "id",
        ),
        (
            "sources:\n  - id: x\n    name: X\n    url: https://example.test/a\n"
            "    language: fa\n    unknown_field: 1\n",
            "unknown_field",
        ),
        (
            "sources:\n  - id: x\n    name: X\n    url: https://example.test/a\n"
            "    language: fa\n    url_from: redirect\n",
            "url_from",
        ),
        ("sources: []\n", "sources"),
        ("other: 1\n", "sources"),
    ],
)
def test_invalid_sources_rejected(tmp_path: Path, text: str, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        load_sources_config(_write(tmp_path, text))


def test_invalid_yaml_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="invalid YAML"):
        load_sources_config(_write(tmp_path, "sources: [unclosed"))


def test_empty_file_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="file is empty"):
        load_sources_config(_write(tmp_path, "\n"))


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_sources_config(tmp_path / "missing.yaml")
