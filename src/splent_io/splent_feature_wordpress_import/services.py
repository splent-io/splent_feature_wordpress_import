"""WordPress to SPLENT importer.

Brings the posts of a WordPress site into ``splent_feature_post``, pulling
every referenced image into ``splent_feature_media`` so the imported content
is served by the product instead of the old site.

Two entry points cover the two migration situations:

- ``import_from_api(base_url)`` talks to a live site through the public REST
  API (``/wp-json/wp/v2``). This is the normal path.
- ``import_from_file(path)`` reads an already exported JSON file in the
  interchange shape below, for sites that are gone or for exports produced
  by other tooling.

Interchange JSON shape
----------------------
``import_from_file`` expects a JSON list of post dicts. Only ``title`` is
mandatory; every other field degrades gracefully when absent::

    [
      {
        "title": "Post title",                # may contain HTML entities
        "slug": "post-title",                 # default is the slugified title
        "date": "2026-07-17T09:45:57",        # ISO 8601; default is import time
        "content_html": "<p>...</p>",         # raw or rendered WordPress HTML
        "excerpt_html": "<p>... [&hellip;]</p>",
        "categories": ["News"],               # category NAMES, not ids
        "featured_image_url": "https://...",  # absolute URL on the old site
        "status": "publish",                  # publish | published | draft
        "link": "https://old.site/2026/07/17/post-title/"
      }
    ]

Drafts exported without a ``date`` may carry ``date_modified`` instead, which
is used as the publication date fallback.

What a post goes through
------------------------
- The title is entity-decoded, the excerpt reduced to plain text with the
  WordPress "[...]" / "[&hellip;]" tail stripped, and Gutenberg block
  comments (``<!-- wp:... -->``) removed from the body.
- Inline ``<img>`` tags whose src lives on the source host are imported into
  the media library and rewritten to the local URL (``srcset``/``sizes`` are
  dropped so the local file always wins). ``<a href>`` links pointing at the
  source host are rewritten too: links into ``/wp-content/uploads/`` become
  local media URLs, everything else keeps its path relative because the post
  permalink structure is WordPress-compatible. External links are untouched.
- Categories are get-or-created by name; the featured image goes through
  ``MediaService.import_from_url`` (idempotent by source URL).
- A post whose slug already exists is skipped, or updated with ``update=True``.

Every entry point returns a stats dict::

    {"created": n, "updated": n, "skipped": n, "media_imported": n,
     "failures": [{"post": "<slug or id>", "reason": "..."}]}

``media_imported`` counts successful media resolutions; a URL already in the
library counts too (the import is idempotent, never duplicated).
"""

import html
import json
import logging
import re
from datetime import datetime
from urllib.parse import urlparse

from splent_io.splent_feature_media.services import MediaService
from splent_io.splent_feature_post.models import Category, Post
from splent_io.splent_feature_post.services import PostService
from splent_framework.dates import utcnow
from splent_framework.db import db

logger = logging.getLogger(__name__)

# Seconds before a REST API request is abandoned.
REQUEST_TIMEOUT = 30

# The API maximum; fewer results than this on a page means it was the last.
PER_PAGE = 100

# WordPress statuses the Post model understands; anything else (future,
# pending, private...) is imported as a draft so nothing leaks to the public
# site by accident.
_STATUS_MAP = {"publish": "published", "published": "published", "draft": "draft"}

# Gutenberg block delimiters, e.g. <!-- wp:paragraph --> and <!-- /wp:paragraph -->.
_BLOCK_COMMENT_RE = re.compile(r"<!--\s*/?wp:.*?-->\s*", re.DOTALL)

_TAG_RE = re.compile(r"<[^>]+>")

# The WordPress auto-excerpt tail, before and after entity decoding.
_EXCERPT_TAIL_RE = re.compile(r"\[(?:&hellip;|\.\.\.|…)\]")

_IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_IMG_SRC_RE = re.compile(r'\bsrc\s*=\s*"([^"]+)"', re.IGNORECASE)
_A_HREF_RE = re.compile(r'(<a\b[^>]*\bhref\s*=\s*")([^"]+)(")', re.IGNORECASE)


def decode_entities(value):
    """HTML entities to text, e.g. "Fish &amp; Chips" to "Fish & Chips"."""
    return html.unescape(value or "").strip()


def slugify(value):
    return re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-") or "post"


def map_status(value):
    return _STATUS_MAP.get((value or "publish").lower(), "draft")


def parse_date(value):
    """ISO 8601 string to datetime, or None when absent or unparseable."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def strip_block_comments(content):
    """Remove Gutenberg block comments, keeping the semantic HTML they wrap."""
    return _BLOCK_COMMENT_RE.sub("", content or "").strip()


def clean_excerpt(excerpt_html):
    """Rendered excerpt HTML to plain text without the WordPress "[...]" tail."""
    text = html.unescape(_TAG_RE.sub("", excerpt_html or ""))
    text = _EXCERPT_TAIL_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def rewrite_inline_html(content, source_host, import_url):
    """Point ``content``'s media and internal links away from ``source_host``.

    ``import_url`` maps an absolute URL on the source host to a local URL
    (empty or None leaves the tag alone). Inline images are imported and lose
    their ``srcset``/``sizes`` so the local file always wins; ``<a href>``
    links into ``/wp-content/uploads/`` are imported the same way (lightbox
    links to the full-size file), while other internal links only lose their
    host because the post permalink structure is WordPress-compatible.
    External URLs are untouched. Returns ``(content, imported)`` where
    ``imported`` is how many URLs were brought into the media library.
    """
    imported = 0

    def _import(url):
        nonlocal imported
        local = import_url(url)
        if local:
            imported += 1
        return local

    def _rewrite_img(match):
        tag = match.group(0)
        src = _IMG_SRC_RE.search(tag)
        if not src or urlparse(src.group(1)).netloc != source_host:
            return tag
        local = _import(src.group(1))
        if not local:
            return tag
        tag = tag.replace(src.group(0), f'src="{local}"')
        tag = re.sub(r'\s+srcset\s*=\s*"[^"]*"', "", tag, flags=re.IGNORECASE)
        tag = re.sub(r'\s+sizes\s*=\s*"[^"]*"', "", tag, flags=re.IGNORECASE)
        return tag

    def _rewrite_href(match):
        prefix, href, suffix = match.groups()
        parsed = urlparse(href)
        if parsed.netloc != source_host:
            return match.group(0)
        if "/wp-content/uploads/" in parsed.path:
            local = _import(href)
            return prefix + (local or href) + suffix
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        return prefix + path + suffix

    content = _IMG_TAG_RE.sub(_rewrite_img, content)
    content = _A_HREF_RE.sub(_rewrite_href, content)
    return content, imported


def _new_stats():
    return {
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "media_imported": 0,
        "failures": [],
    }


def _fail(stats, post, reason):
    stats["failures"].append({"post": str(post or "?"), "reason": reason})
    logger.warning("Import failure for %s: %s", post, reason)


class WordpressImportService:
    """Imports a WordPress site's posts into the post and media features.

    It owns no relational entity of its own, so it is a plain service rather
    than a repository-backed one. See the module docstring for the pipeline
    and the interchange JSON shape.
    """

    def __init__(self):
        self.media = MediaService()
        self.posts = PostService()
        self._category_names = {}
        self._categories_loaded = False
        self._media_urls = {}

    # ── Entry points ─────────────────────────────────────────────────────

    def import_from_api(
        self,
        base_url,
        status="publish",
        update=False,
        rewrite_inline=True,
        limit=None,
        dry_run=False,
    ):
        """Import posts from a live site's REST API. Returns a stats dict.

        Pages through ``<base_url>/wp-json/wp/v2/posts`` resolving category
        names and featured media on the way (both memoized). A failing post
        is recorded and skipped, never fatal. Note that WordPress only serves
        non-public statuses (``status="draft"``) to authenticated requests.
        """
        base_url = (base_url or "").rstrip("/")
        if not base_url:
            raise ValueError("base_url is required")

        source_host = urlparse(base_url).netloc
        stats = _new_stats()
        for raw in self._iter_api_posts(base_url, status, limit, stats):
            try:
                post = self._normalize_api_post(base_url, raw)
            except Exception as exc:
                _fail(stats, raw.get("slug") or raw.get("id"), str(exc))
                continue
            self._import_post(
                post,
                source_host,
                update=update,
                rewrite=rewrite_inline,
                dry_run=dry_run,
                stats=stats,
            )
        return stats

    def import_from_file(
        self,
        path,
        base_url=None,
        update=False,
        rewrite_inline=True,
        dry_run=False,
        force_status=None,
    ):
        """Import posts from an interchange JSON file. Returns a stats dict.

        The file shape is documented in the module docstring. The source host
        for inline rewriting comes from each post's ``link``, falling back to
        ``base_url``. ``force_status`` overrides every post's status, which
        is how a drafts export is kept out of the public site.
        """
        with open(path, encoding="utf-8") as f:
            posts = json.load(f)

        default_host = urlparse(base_url or "").netloc
        stats = _new_stats()
        for post in posts:
            source_host = urlparse(post.get("link") or "").netloc or default_host
            self._import_post(
                post,
                source_host,
                update=update,
                rewrite=rewrite_inline,
                dry_run=dry_run,
                stats=stats,
                force_status=force_status,
            )
        return stats

    # ── REST API access ──────────────────────────────────────────────────

    def _iter_api_posts(self, base_url, status, limit, stats):
        import requests

        yielded = 0
        page = 1
        while True:
            try:
                resp = requests.get(
                    f"{base_url}/wp-json/wp/v2/posts",
                    params={"per_page": PER_PAGE, "page": page, "status": status},
                    timeout=REQUEST_TIMEOUT,
                )
            except Exception as exc:
                _fail(stats, f"page {page}", f"request failed: {exc}")
                return
            if resp.status_code == 400:
                # Past the last page (rest_post_invalid_page_number).
                return
            if resp.status_code != 200:
                _fail(stats, f"page {page}", f"HTTP {resp.status_code}")
                return
            batch = resp.json()
            if not batch:
                return
            for raw in batch:
                yield raw
                yielded += 1
                if limit is not None and yielded >= limit:
                    return
            if len(batch) < PER_PAGE:
                return
            page += 1

    def _normalize_api_post(self, base_url, raw):
        """An API post object to the interchange dict ``_import_post`` reads."""
        names = [
            self._category_name(base_url, cid) for cid in raw.get("categories") or []
        ]
        return {
            "title": (raw.get("title") or {}).get("rendered", ""),
            "slug": raw.get("slug", ""),
            "date": raw.get("date") or raw.get("date_gmt"),
            "content_html": (raw.get("content") or {}).get("rendered", ""),
            "excerpt_html": (raw.get("excerpt") or {}).get("rendered", ""),
            "categories": [name for name in names if name],
            "featured_image_url": self._featured_media_url(
                base_url, raw.get("featured_media")
            ),
            "status": raw.get("status", "publish"),
            "link": raw.get("link", ""),
        }

    def _category_name(self, base_url, category_id):
        if not self._categories_loaded:
            self._load_categories(base_url)
        return self._category_names.get(category_id)

    def _load_categories(self, base_url):
        import requests

        self._categories_loaded = True
        page = 1
        while True:
            try:
                resp = requests.get(
                    f"{base_url}/wp-json/wp/v2/categories",
                    params={"per_page": PER_PAGE, "page": page},
                    timeout=REQUEST_TIMEOUT,
                )
                resp.raise_for_status()
            except Exception as exc:
                logger.warning("Could not list categories: %s", exc)
                return
            batch = resp.json()
            for cat in batch:
                self._category_names[cat["id"]] = decode_entities(cat.get("name"))
            if len(batch) < PER_PAGE:
                return
            page += 1

    def _featured_media_url(self, base_url, media_id):
        if not media_id:
            return ""
        if media_id in self._media_urls:
            return self._media_urls[media_id]

        import requests

        url = ""
        try:
            resp = requests.get(
                f"{base_url}/wp-json/wp/v2/media/{media_id}",
                timeout=REQUEST_TIMEOUT,
            )
            resp.raise_for_status()
            url = resp.json().get("source_url") or ""
        except Exception as exc:
            logger.warning("Could not resolve featured media %s: %s", media_id, exc)
        self._media_urls[media_id] = url
        return url

    # ── Importing one post ───────────────────────────────────────────────

    def _import_post(
        self,
        post,
        source_host,
        *,
        update,
        rewrite,
        dry_run,
        stats,
        force_status=None,
    ):
        title = decode_entities(post.get("title"))
        if not title:
            _fail(stats, post.get("slug") or post.get("id"), "missing title")
            return
        slug = post.get("slug") or slugify(title)

        try:
            existing = self.posts.get_by_slug(slug)
            if existing and not update:
                stats["skipped"] += 1
                logger.info("Skipped %s (already imported)", slug)
                return

            status = force_status or map_status(post.get("status"))
            excerpt = clean_excerpt(post.get("excerpt_html"))
            content = strip_block_comments(post.get("content_html"))
            published_at = parse_date(post.get("date") or post.get("date_modified"))

            if dry_run:
                # No media, no categories, no rows. Just the verdict.
                stats["updated" if existing else "created"] += 1
                return

            if rewrite and source_host:
                content, imported = rewrite_inline_html(
                    content, source_host, self._import_media
                )
                stats["media_imported"] += imported

            featured_image = ""
            featured_url = post.get("featured_image_url") or ""
            if featured_url:
                featured_image = self._import_media(featured_url)
                if featured_image:
                    stats["media_imported"] += 1

            categories = self._get_or_create_categories(post.get("categories"))

            if existing:
                existing.title = title
                existing.excerpt = excerpt
                existing.content = content
                existing.status = status
                existing.comment_status = "open"
                if published_at:
                    existing.published_at = published_at
                if featured_image:
                    existing.featured_image = featured_image
                if categories:
                    existing.categories = categories
                db.session.commit()
                stats["updated"] += 1
                logger.info("Updated %s", slug)
            else:
                db.session.add(
                    Post(
                        title=title,
                        slug=slug,
                        excerpt=excerpt,
                        content=content,
                        featured_image=featured_image,
                        published_at=published_at or utcnow(),
                        status=status,
                        comment_status="open",
                        categories=categories,
                    )
                )
                db.session.commit()
                stats["created"] += 1
                logger.info("Imported %s", slug)
        except Exception as exc:
            db.session.rollback()
            _fail(stats, slug, str(exc))

    def _import_media(self, url):
        """Pull ``url`` into the media library, returning the local URL or ""."""
        item = self.media.import_from_url(url)
        return item.url if item else ""

    def _get_or_create_categories(self, names):
        categories = []
        for name in names or []:
            name = decode_entities(name)
            if not name:
                continue
            slug = slugify(name)
            category = self.posts.get_category_by_slug(slug)
            if category is None:
                category = Category(name=name, slug=slug)
                db.session.add(category)
                db.session.flush()
            categories.append(category)
        return categories
