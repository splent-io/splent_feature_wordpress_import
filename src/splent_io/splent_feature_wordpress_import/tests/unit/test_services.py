"""
Unit tests for splent_feature_wordpress_import.

Unit tests verify individual classes and functions in isolation.
External dependencies (DB, HTTP, other services) MUST be mocked.
These tests should be fast and have zero side effects.
"""

from datetime import datetime

from splent_io.splent_feature_wordpress_import.services import (
    clean_excerpt,
    decode_entities,
    map_status,
    parse_date,
    rewrite_inline_html,
    slugify,
    strip_block_comments,
)


def test_decode_entities():
    assert decode_entities("Fish &amp; Chips &#8211; 2026") == "Fish & Chips – 2026"
    assert decode_entities("  plain  ") == "plain"
    assert decode_entities(None) == ""


def test_slugify():
    assert slugify("Hello, World!") == "hello-world"
    assert slugify("  Ya   se   sabe  ") == "ya-se-sabe"
    assert slugify("") == "post"


def test_map_status():
    assert map_status("publish") == "published"
    assert map_status("published") == "published"
    assert map_status("draft") == "draft"
    # Anything non-public is imported as a draft, never leaked.
    assert map_status("pending") == "draft"
    assert map_status(None) == "published"


def test_parse_date():
    assert parse_date("2026-07-17T09:45:57") == datetime(2026, 7, 17, 9, 45, 57)
    assert parse_date("nonsense") is None
    assert parse_date(None) is None


def test_strip_block_comments():
    content = (
        '<!-- wp:paragraph {"align":"left"} -->\n'
        "<p>Hello</p>\n"
        "<!-- /wp:paragraph -->"
    )
    assert strip_block_comments(content) == "<p>Hello</p>"


def test_strip_block_comments_keeps_semantic_html():
    content = '<figure class="wp-block-image"><img src="/x.jpg"></figure>'
    assert strip_block_comments(content) == content


def test_clean_excerpt():
    src = "<p>Six contributions accepted for VARIABILITY 2026 [&hellip;]</p>\n"
    assert clean_excerpt(src) == "Six contributions accepted for VARIABILITY 2026"


def test_clean_excerpt_plain_dots():
    assert clean_excerpt("<p>Intro [...]</p>") == "Intro"
    assert clean_excerpt(None) == ""


def test_rewrite_inline_imports_local_images():
    imported = []

    def fake_import(url):
        imported.append(url)
        return "/static/uploads/pic.jpg"

    content = (
        '<p><img class="size-full" '
        'src="https://old.site/wp-content/uploads/2026/07/pic.jpg" '
        'srcset="https://old.site/wp-content/uploads/pic-300x200.jpg 300w" '
        'sizes="(max-width: 300px) 100vw"></p>'
    )
    out, count = rewrite_inline_html(content, "old.site", fake_import)
    assert 'src="/static/uploads/pic.jpg"' in out
    assert "srcset" not in out
    assert "sizes" not in out
    assert 'class="size-full"' in out
    assert count == 1
    assert imported == ["https://old.site/wp-content/uploads/2026/07/pic.jpg"]


def test_rewrite_inline_leaves_external_images():
    content = '<img src="https://other.site/x.jpg" srcset="https://other.site/y 1x">'
    out, count = rewrite_inline_html(content, "old.site", lambda url: "/local")
    assert out == content
    assert count == 0


def test_rewrite_inline_failed_import_leaves_tag():
    content = '<img src="https://old.site/wp-content/uploads/x.jpg">'
    out, count = rewrite_inline_html(content, "old.site", lambda url: "")
    assert out == content
    assert count == 0


def test_rewrite_inline_relativizes_internal_links():
    content = '<a href="https://old.site/2026/07/17/some-post/">read</a>'
    out, count = rewrite_inline_html(content, "old.site", lambda url: "")
    assert out == '<a href="/2026/07/17/some-post/">read</a>'
    assert count == 0


def test_rewrite_inline_uploads_links_become_media():
    content = '<a href="https://old.site/wp-content/uploads/full.jpg">full size</a>'
    out, count = rewrite_inline_html(
        content, "old.site", lambda url: "/static/uploads/full.jpg"
    )
    assert 'href="/static/uploads/full.jpg"' in out
    assert count == 1


def test_rewrite_inline_external_links_untouched():
    content = '<a href="https://example.org/paper.pdf">paper</a>'
    out, count = rewrite_inline_html(content, "old.site", lambda url: "/local")
    assert out == content
    assert count == 0
