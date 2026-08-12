"""
Integration tests for splent_feature_wordpress_import.

Integration tests exercise the importer against a real test database.
Media is faked (no files, no network); the posts come from a small
interchange JSON fixture next to this module.
"""

import os
from datetime import datetime

from splent_io.splent_feature_post.models import Post
from splent_io.splent_feature_wordpress_import.services import WordpressImportService

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "posts.json")


class FakeMediaItem:
    def __init__(self, url):
        self.url = url


class FakeMediaService:
    """Stands in for MediaService: no download, no file, just a local URL."""

    def __init__(self):
        self.imported = []

    def import_from_url(self, url, title="", alt=""):
        self.imported.append(url)
        return FakeMediaItem("/static/uploads/" + url.rsplit("/", 1)[-1])


def _service():
    service = WordpressImportService()
    service.media = FakeMediaService()
    return service


def test_import_from_file_creates_posts(test_client):
    with test_client.application.app_context():
        stats = _service().import_from_file(FIXTURE)

        assert stats["created"] == 3
        assert stats["skipped"] == 0
        assert stats["failures"] == []
        # The inline image and the featured cover.
        assert stats["media_imported"] == 2

        post = Post.query.filter_by(slug="six-contributions-and-a-keynote").first()
        assert post is not None
        assert post.title == "Six Contributions & a Keynote"
        assert post.status == "published"
        assert post.comment_status == "open"
        assert post.published_at == datetime(2026, 7, 17, 9, 45, 57)
        assert post.excerpt == "Great news about our contributions"
        assert post.featured_image == "/static/uploads/cover.jpg"
        assert [c.name for c in post.categories] == ["News"]
        assert "wp:paragraph" not in post.content
        assert 'src="/static/uploads/inline.jpg"' in post.content
        assert "srcset" not in post.content
        assert 'href="/2026/06/01/previous-post/"' in post.content
        assert 'href="https://example.org/paper.pdf"' in post.content

        minimal = Post.query.filter_by(slug="a-minimal-post").first()
        assert minimal is not None
        assert minimal.status == "published"
        assert minimal.content == "<p>Just a body.</p>"

        draft = Post.query.filter_by(slug="seminar-announcement").first()
        assert draft is not None
        assert draft.status == "draft"
        assert draft.published_at == datetime(2026, 6, 13, 8, 4, 13)


def test_import_from_file_skips_existing(test_client):
    with test_client.application.app_context():
        service = _service()
        service.import_from_file(FIXTURE)

        stats = service.import_from_file(FIXTURE)
        assert stats["created"] == 0
        assert stats["skipped"] == 3


def test_import_from_file_updates_existing(test_client):
    with test_client.application.app_context():
        service = _service()
        service.import_from_file(FIXTURE)

        stats = service.import_from_file(FIXTURE, update=True)
        assert stats["created"] == 0
        assert stats["updated"] == 3
        assert Post.query.filter_by(slug="a-minimal-post").count() == 1


def test_import_from_file_forces_draft_status(test_client):
    with test_client.application.app_context():
        stats = _service().import_from_file(FIXTURE, force_status="draft")
        assert stats["created"] == 3
        assert Post.query.filter_by(status="draft").count() == 3


def test_import_from_file_dry_run_writes_nothing(test_client):
    with test_client.application.app_context():
        service = _service()
        stats = service.import_from_file(FIXTURE, dry_run=True)
        assert stats["created"] == 3
        assert stats["media_imported"] == 0
        assert service.media.imported == []
        assert Post.query.count() == 0
