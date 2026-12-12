from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime
import hashlib
import csv
import html
import hmac
import mimetypes
import os
import re
import secrets
import sqlite3
import time
from urllib.parse import parse_qs, quote, unquote, urlparse
from xml.etree import ElementTree

import markdown
import feedback
import knowledge
import learning_paths
import motor_research
from markdown.extensions import Extension
from markdown.postprocessors import Postprocessor
from markdown.preprocessors import Preprocessor
from markdown.treeprocessors import Treeprocessor

ENV_FILE = ".env"


def load_env_file(path):
    if not os.path.isfile(path):
        return

    with open(path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue

            if line.startswith("export "):
                line = line[len("export "):].strip()

            if "=" not in line:
                continue

            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()

            if not key or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                continue

            if (
                len(value) >= 2
                and value[0] == value[-1]
                and value[0] in {'"', "'"}
            ):
                value = value[1:-1]

            os.environ.setdefault(key, value)


load_env_file(ENV_FILE)

HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "80"))

ARTICLES_DIR = "./articles"
STATIC_DIR = "./static"
ANNOUNCEMENT_FILE = "./announcement.md"
FAVICON_FILE = "./favicon.ico"
SITE_VERSION = "2.2.0"
SITE_THEMES = (
    ("classic", "Классическая"),
    ("winter", "Зимняя"),
    ("new-year", "Новогодняя"),
    ("spring", "Весенняя"),
    ("summer", "Летняя"),
    ("autumn", "Осенняя"),
    ("67", "67"),
    ("magic", "Волшебная"),
    ("hello-kitty", "Hello Kitty"),
    ("548", "548"),
    ("robo548", "Robo548"),
    ("minions", "Миньоны"),
)
ACTIVITY_DB_PATH = os.path.join(os.environ.get("DATA_DIR", "./data"), "activity.sqlite3")
VISITOR_COOKIE_NAME = "site_visitor"
VISITOR_COOKIE_MAX_AGE = 365 * 24 * 60 * 60
VISITOR_WINDOW_SECONDS = 24 * 60 * 60
GITHUB_URL = "https://github.com/vdnrobo/knowbase-md"
FOOTER_TEXT = (
    f"VDN 2026 · v{SITE_VERSION} · made by humans on Earth"
)
PROTECTED_MARKER = "<!-- protected -->"
PASSWORD_ENV_PREFIX = "ARTICLE_PASSWORD_"
AUTH_COOKIE_PREFIX = "article_auth_"
MAX_FORM_BYTES = 4096
AUTHORS_DIR = "./authors"
LEARNING_PATHS_DIR = "./learning-paths"
MEDIA_EXTENSIONS = {
    ".avif",
    ".gif",
    ".ico",
    ".jpeg",
    ".jpg",
    ".png",
    ".svg",
    ".webp",
}
AUTHOR_PHOTO_EXTENSIONS = {".avif", ".jpeg", ".jpg", ".png", ".svg", ".webp"}


class FigureImageTreeprocessor(Treeprocessor):
    def run(self, root):
        for parent in root.iter():
            children = list(parent)
            for index, child in enumerate(children):
                if child.tag != "p":
                    continue

                if (child.text or "").strip():
                    continue

                paragraph_children = list(child)
                if len(paragraph_children) != 1:
                    continue

                image = paragraph_children[0]
                if image.tag != "img" or (image.tail or "").strip():
                    continue

                figure = ElementTree.Element("figure")
                image.tail = None
                figure.append(image)

                caption = (image.get("alt") or "").strip()
                if caption:
                    figcaption = ElementTree.SubElement(figure, "figcaption")
                    figcaption.text = caption

                parent[index] = figure


class FigureImageExtension(Extension):
    def extendMarkdown(self, md):
        md.treeprocessors.register(
            FigureImageTreeprocessor(md),
            "figure_images",
            15,
        )


class MathPreservePreprocessor(Preprocessor):
    placeholder_prefix = "MATHJAX_PLACEHOLDER_"
    math_pattern = re.compile(
        r"(?s)(\$\$.*?\$\$|\\\[.*?\\\]|\\\(.*?\\\)|(?<!\\)\$(?!\s)(?:\\.|[^$\\])+\$)"
    )

    def run(self, lines):
        self.md.mathjax_stash = []
        processed_lines = []
        text_chunk = []
        in_fence = False

        def flush_text_chunk():
            if not text_chunk:
                return
            chunk = "\n".join(text_chunk)
            processed_lines.extend(
                self.math_pattern.sub(self.preserve_math, chunk).split("\n")
            )
            text_chunk.clear()

        for line in lines:
            if re.match(r"^\s*(```|~~~)", line):
                flush_text_chunk()
                in_fence = not in_fence
                processed_lines.append(line)
                continue

            if in_fence:
                processed_lines.append(line)
                continue

            text_chunk.append(line)

        flush_text_chunk()

        return processed_lines

    def preserve_math(self, match):
        index = len(self.md.mathjax_stash)
        self.md.mathjax_stash.append(match.group(0))
        return f"{self.placeholder_prefix}{index}_END"


class MathPreservePostprocessor(Postprocessor):
    placeholder_pattern = re.compile(r"MATHJAX_PLACEHOLDER_(\d+)_END")

    def run(self, text):
        stash = getattr(self.md, "mathjax_stash", [])

        def restore_math(match):
            index = int(match.group(1))
            if index >= len(stash):
                return match.group(0)
            return stash[index]

        return self.placeholder_pattern.sub(restore_math, text)


class OrderedListContinuationTreeprocessor(Treeprocessor):
    placeholder_pattern = re.compile(r"^MATHJAX_PLACEHOLDER_(\d+)_END$")

    def run(self, root):
        self.continue_ordered_lists(root)

    def continue_ordered_lists(self, parent):
        ordered_list_count = None

        for child in list(parent):
            if child.tag == "ol":
                if ordered_list_count is not None and "start" not in child.attrib:
                    child.set("start", str(ordered_list_count + 1))

                ordered_list_count = self.get_ordered_list_end(child)
                self.continue_ordered_lists(child)
                continue

            if self.is_display_math_paragraph(child):
                continue

            ordered_list_count = None
            self.continue_ordered_lists(child)

    def get_ordered_list_end(self, ordered_list):
        start = int(ordered_list.get("start", "1"))
        items = sum(1 for child in list(ordered_list) if child.tag == "li")
        return start + items - 1

    def is_display_math_paragraph(self, element):
        if element.tag != "p" or list(element):
            return False

        text = (element.text or "").strip()
        match = self.placeholder_pattern.match(text)
        if not match:
            return False

        stash = getattr(self.md, "mathjax_stash", [])
        index = int(match.group(1))
        if index >= len(stash):
            return False

        math = stash[index].strip()
        return math.startswith("$$") or math.startswith("\\[")


class MathPreserveExtension(Extension):
    def extendMarkdown(self, md):
        md.preprocessors.register(
            MathPreservePreprocessor(md),
            "preserve_math",
            175,
        )
        md.treeprocessors.register(
            OrderedListContinuationTreeprocessor(md),
            "continue_ordered_lists_around_math",
            25,
        )
        md.postprocessors.register(
            MathPreservePostprocessor(md),
            "restore_math",
            5,
        )


def read_text_file(path, default=""):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()
    except FileNotFoundError:
        return default


def render_site_footer():
    return f"""
        <footer class="site-footer">
            {html.escape(FOOTER_TEXT)} · <a href="{GITHUB_URL}" target="_blank" rel="noopener">GitHub</a>
            · <a href="/bookmarks">Закладки</a> · <a href="/updates">Обновления</a>
            · <a href="/paths">Учебные маршруты</a>
        </footer>
        <script src="/static/images.js" async></script>
        <script src="/static/navigation.js" async></script>
        <script src="/static/vendor/marked.umd.js" defer></script>
        <script src="/static/vendor/purify.min.js" defer></script>
        <script src="/static/quiz.js" defer></script>
        <script src="/static/teaching.js" defer></script>
        <script src="/static/reader.js" defer></script>
    """


def get_enabled_themes():
    configured = os.environ.get("ENABLED_THEMES", "").strip()
    enabled = {value.strip().lower() for value in configured.split(",")} if configured else {
        value for value, _ in SITE_THEMES
    }
    enabled.add("classic")
    return tuple((value, label) for value, label in SITE_THEMES if value in enabled)


def render_theme_bootstrap():
    enabled = ",".join(value for value, _ in get_enabled_themes())
    return (
        f'<meta name="site-themes" content="{enabled}">'
        '<script src="/static/theme.js"></script>'
    )


def render_theme_switcher():
    options = "".join(
        f'<option value="{value}">{label}</option>'
        for value, label in get_enabled_themes()
    )
    return f"""
        <div class="season-background" aria-hidden="true">
            <span class="season-background-secondary"></span>
        </div>
        <div class="page-actions">
        <a class="utility-icon-link" href="/bookmarks" title="Закладки" aria-label="Закладки"><img src="/static/icons/bookmark.svg" alt="" width="20" height="20"></a>
        <label class="theme-switcher" hidden>
            <span>Тема</span>
            <select id="site-theme" data-theme-select>{options}</select>
        </label>
        <label class="color-mode-switch" hidden title="Тёмный режим">
            <input type="checkbox" role="switch" data-color-mode-switch aria-label="Тёмный режим">
            <span class="color-mode-track" aria-hidden="true">
                <span class="color-mode-thumb"></span>
                <img src="/static/icons/sun.svg" alt="" width="18" height="18">
                <img src="/static/icons/moon.svg" alt="" width="18" height="18">
            </span>
        </label>
        </div>
    """


def render_page_header(url="/", label="VDN на Robo548", aria_label="На главную"):
    return f"""
        <header class="site-toolbar">
            <a class="page-mark" href="{html.escape(url)}" aria-label="{html.escape(aria_label)}">
                <img class="page-mark-icon" src="/static/site-icon.svg" alt="" width="32" height="32">
                <span>{html.escape(label)}</span>
            </a>
            {render_theme_switcher()}
        </header>
    """


def normalize_category_slug(category_slug):
    normalized = re.sub(r"[^A-Z0-9]+", "_", category_slug.upper()).strip("_")
    return normalized or "CATEGORY"


def get_category_password_env(category_slug):
    return f"{PASSWORD_ENV_PREFIX}{normalize_category_slug(category_slug)}"


def get_category_auth_cookie_name(category):
    suffix = category["password_env"][len(PASSWORD_ENV_PREFIX):].lower()
    return f"{AUTH_COOKIE_PREFIX}{suffix}"


def get_category_password(category):
    return os.environ.get(category["password_env"], "")


def build_auth_token(category, password):
    message = f"{category['slug']}:article-access".encode("utf-8")
    return hmac.new(password.encode("utf-8"), message, hashlib.sha256).hexdigest()


def parse_article_metadata(content):
    body = content.lstrip()
    metadata = {
        "protected": False,
        "author_slugs": [],
        "editor_slugs": [],
    }

    while body.startswith("<!--"):
        comment_end = body.find("-->")
        if comment_end == -1:
            break

        comment = body[4:comment_end].strip()
        lower_comment = comment.lower()

        if lower_comment == "protected":
            metadata["protected"] = True
            body = body[comment_end + 3:].lstrip()
            continue

        people_match = re.match(r"(authors?|editors?)\s*:\s*(.*)$", comment, re.IGNORECASE)
        if people_match:
            field = "author_slugs" if people_match.group(1).lower().startswith("author") else "editor_slugs"
            slugs = [
                slug.strip()
                for slug in people_match.group(2).split(",")
                if slug.strip()
            ]
            for slug in slugs:
                if slug not in metadata[field]:
                    metadata[field].append(slug)
            body = body[comment_end + 3:].lstrip()
            continue

        extra_match = re.fullmatch(r'(requires|related|next|updated|update-note)\s*:\s*([\s\S]*)', comment, re.IGNORECASE)
        if extra_match:
            field, value = extra_match.groups()
            field = field.lower().replace('-', '_')
            metadata[field] = [item.strip() for item in value.split(',') if item.strip()] if field in knowledge.RELATIONS else value.strip()
            body = body[comment_end + 3:].lstrip()
            continue

        break

    return metadata, body


def strip_leading_html_comments(content):
    body = content.lstrip()

    while body.startswith("<!--"):
        comment_end = body.find("-->")
        if comment_end == -1:
            break
        body = body[comment_end + 3:].lstrip()

    return body


def get_article_title(content, fallback):
    for line in strip_leading_html_comments(content).splitlines():
        match = re.match(r"^#\s+(.+?)\s*$", line)
        if match:
            return re.sub(r"\s+\{(?=[^{}]*#[^{}\s]+)[^{}]*\}\s*$", "", match.group(1)).strip()

    return fallback


def split_markdown_title(content, fallback):
    body = strip_leading_html_comments(content)
    lines = body.splitlines()

    for index, line in enumerate(lines):
        match = re.match(r"^#\s+(.+?)\s*$", line)
        if match:
            title = match.group(1).strip()
            description = "\n".join(lines[index + 1:]).strip()
            return title, description

    return fallback, body.strip()


def count_toc_items(tokens):
    total = 0
    for token in tokens:
        total += 1
        total += count_toc_items(token.get("children", []))
    return total


def create_markdown_renderer(glossary=None, heading_links=False, extra_extensions=()):
    extensions = ["footnotes", "attr_list", "def_list", "tables", "abbr", "md_in_html", "toc", "admonition", "pymdownx.superfences", "pymdownx.tabbed",
                  FigureImageExtension(), MathPreserveExtension(), knowledge.KnowledgeExtension(glossary), knowledge.TeachingBlocksExtension()]
    if heading_links:
        extensions.append(knowledge.HeadingLinksExtension())
    extensions.extend(extra_extensions)
    return markdown.Markdown(
        extensions=extensions,
        extension_configs={
            "toc": {
                "toc_depth": "1-6",
                "permalink": False,
            },
            "pymdownx.tabbed": {"alternate_style": True},
            "pymdownx.superfences": {"custom_fences": [{"name": "*", "class": "", "format": knowledge.format_fenced_code}]},
        },
        output_format="html5",
    )


def render_markdown(content, glossary=None, heading_links=False, extra_extensions=()):
    md = create_markdown_renderer(glossary, heading_links, extra_extensions)
    content_html = md.convert(content)
    toc_html = md.toc if count_toc_items(md.toc_tokens) else ""
    return content_html, toc_html


def load_learning_paths(articles):
    glossary = knowledge.load_glossary(ARTICLES_DIR)
    def render(content, **kwargs):
        return render_markdown(content, glossary, **kwargs)
    return learning_paths.load_paths(LEARNING_PATHS_DIR, articles, render)


def render_description_markdown(content):
    content_html, _ = render_markdown(content)
    def replace_url(match):
        url = match.group(1).rstrip(".,;:!?")
        trailing = match.group(1)[len(url):]
        return f'<a href="{url}">{url}</a>{trailing}'

    content_html = re.sub(r"(?<![\"'=])(https?://[^\s<)]+)", replace_url, content_html)
    return content_html


def load_announcement():
    content = read_text_file(ANNOUNCEMENT_FILE)
    if not content:
        return ""

    content_html, _ = render_markdown(content)
    return f"""
        <section class="announcement">
            {content_html}
        </section>
    """


def safe_join(base_dir, *parts):
    base_path = os.path.abspath(base_dir)
    file_path = os.path.abspath(os.path.join(base_path, *parts))

    if os.path.commonpath([base_path, file_path]) != base_path:
        return None

    return file_path


def find_article_media(path):
    parts = [unquote(part) for part in path.strip("/").split("/") if part]
    if len(parts) < 2:
        return None

    extension = os.path.splitext(parts[-1])[1].lower()
    if extension not in MEDIA_EXTENSIONS:
        return None

    category_dir = os.path.join(ARTICLES_DIR, parts[0])
    file_path = safe_join(category_dir, *parts[1:])
    if file_path and os.path.isfile(file_path):
        return file_path

    return None


def find_author_photo_file(author_slug):
    for extension in sorted(AUTHOR_PHOTO_EXTENSIONS):
        file_path = safe_join(AUTHORS_DIR, author_slug, f"photo{extension}")
        if file_path and os.path.isfile(file_path):
            return file_path, extension

    return None, ""


def find_author_photo(path):
    parts = [unquote(part) for part in path.strip("/").split("/") if part]
    if len(parts) != 3 or parts[0] != "authors":
        return None

    filename = parts[2]
    if not filename.startswith("photo."):
        return None

    extension = os.path.splitext(filename)[1].lower()
    if extension not in AUTHOR_PHOTO_EXTENSIONS:
        return None

    file_path = safe_join(AUTHORS_DIR, parts[1], filename)
    if file_path and os.path.isfile(file_path):
        return file_path

    return None


def load_authors():
    authors = {}
    if not os.path.isdir(AUTHORS_DIR):
        return authors

    for author_slug in sorted(os.listdir(AUTHORS_DIR)):
        author_dir = os.path.join(AUTHORS_DIR, author_slug)
        if not os.path.isdir(author_dir):
            continue

        profile = read_text_file(os.path.join(author_dir, "profile.md"))
        title, description = split_markdown_title(profile, author_slug)
        description_html = ""
        if description:
            description_html = render_description_markdown(description)

        photo_file, photo_extension = find_author_photo_file(author_slug)
        photo_url = ""
        if photo_file:
            photo_url = f"/authors/{quote(author_slug)}/photo{photo_extension}"

        authors[author_slug] = {
            "slug": author_slug,
            "title": title,
            "description": description,
            "description_html": description_html,
            "photo_url": photo_url,
            "url": f"/authors/{quote(author_slug)}",
            "articles": [],
            "edited_articles": [],
        }

    return authors


def get_or_create_author(authors, author_slug):
    if author_slug not in authors:
        authors[author_slug] = {
            "slug": author_slug,
            "title": author_slug,
            "description": "",
            "description_html": "",
            "photo_url": "",
            "url": f"/authors/{quote(author_slug)}",
            "articles": [],
            "edited_articles": [],
        }

    return authors[author_slug]


def sort_authors(authors):
    return sorted(
        authors.values(),
        key=lambda author: (author["title"].casefold(), author["slug"].casefold()),
    )


def get_category_authors(category):
    seen = set()
    category_authors = []
    for article in category["articles"]:
        for author in article["authors"]:
            if author["slug"] in seen:
                continue
            seen.add(author["slug"])
            category_authors.append(author)

    return sort_authors({author["slug"]: author for author in category_authors})


def render_author_links(authors):
    if not authors:
        return ""

    links = [
        f'<a href="{author["url"]}">{html.escape(author["title"])}</a>'
        for author in authors
    ]
    return ", ".join(links)


def render_article_authors(article, class_name):
    authors = article["authors"]
    label = "Авторы" if len(authors) > 1 else "Автор"
    return render_article_contributors(authors, class_name, label)


def render_article_editors(article):
    editors = article["editors"]
    label = "Редакторы" if len(editors) > 1 else "Редактор"
    return render_article_contributors(editors, "article-page-authors article-page-editors", label)


def render_article_contributors(contributors, class_name, label):
    if not contributors:
        return ""

    author_items = ""
    for author in contributors:
        author_items += f"""
            <a class="article-author-link" href="{author["url"]}">
                {render_author_photo(author, "article-author-photo")}
                <span>{html.escape(author["title"])}</span>
            </a>
        """

    return f"""
        <div class="{class_name}">
            <span class="article-author-label">{label}:</span>
            <div class="article-author-list">
                {author_items}
            </div>
        </div>
    """


def render_category_authors(category):
    authors = get_category_authors(category)
    if not authors:
        return ""

    label = "Авторы" if len(authors) > 1 else "Автор"
    author_items = ""
    for author in authors:
        author_items += f"""
            <a class="category-author-link" href="{author["url"]}">
                {render_author_photo(author, "category-author-photo")}
                <span>{html.escape(author["title"])}</span>
            </a>
        """

    return f"""
        <span class="category-authors">
            <span class="category-author-label">{label}:</span>
            {author_items}
        </span>
    """


def render_author_photo(author, class_name):
    if author["photo_url"]:
        return (
            f'<img class="{class_name}" src="{author["photo_url"]}" '
            f'alt="{html.escape(author["title"])}">'
        )

    initials = "".join(
        part[0].upper()
        for part in re.findall(r"[A-Za-zА-Яа-яЁё0-9]+", author["title"])[:2]
    )
    if not initials:
        initials = "?"

    return f'<div class="{class_name} author-photo-placeholder">{html.escape(initials)}</div>'


def render_home_authors(authors):
    people = sort_authors(authors)
    if not people:
        return ""

    slides = ""
    for index, author in enumerate(people, start=1):
        description = author["description_html"] or "<p>Описание пока не добавлено.</p>"
        slides += f"""
            <article class="home-author-slide" role="group" aria-roledescription="слайд" aria-label="{index} из {len(people)}">
                {render_author_photo(author, "home-author-photo")}
                <div class="home-author-body">
                    <h3 class="home-author-name">
                        <a class="home-author-link" href="{html.escape(author["url"])}">{html.escape(author["title"])}</a>
                    </h3>
                    <div class="home-author-description author-description">{description}</div>
                </div>
            </article>
        """

    controls = ""
    if len(people) > 1:
        controls = f"""
            <div class="home-authors-controls" data-author-controls hidden>
                <button class="home-authors-arrow" type="button" data-author-previous aria-label="Предыдущий автор" title="Предыдущий автор" aria-controls="home-author-list">
                    <img src="/static/icons/chevron-left.svg" alt="" width="20" height="20">
                </button>
                <span class="home-authors-position" data-author-position role="status" aria-live="polite" aria-atomic="true">1 / {len(people)}</span>
                <button class="home-authors-arrow" type="button" data-author-next aria-label="Следующий автор" title="Следующий автор" aria-controls="home-author-list">
                    <img src="/static/icons/chevron-right.svg" alt="" width="20" height="20">
                </button>
            </div>
        """

    return f"""
        <section class="home-authors" aria-labelledby="home-authors-title" data-author-carousel>
            <div class="home-authors-header">
                <h2 id="home-authors-title">Авторы</h2>
                {controls}
            </div>
            <div class="home-author-list" id="home-author-list">
                {slides}
            </div>
        </section>
    """


def render_article_list_item(article, protected=False, show_authors=False):
    authors = ""
    if show_authors:
        authors = render_article_authors(article, "article-item-authors")
    badge = ""
    protected_class = ""
    if protected:
        protected_class = " protected-article"
        badge = '<span class="protected-badge">закрыто</span>'

    return f"""
        <li class="article-item{protected_class}" data-search="{html.escape(article["search_text"])}">
            <a href="{article["url"]}">{html.escape(article["title"])}</a>
            {badge}
            {authors}
        </li>
    """


def parse_article_number(article_slug):
    match = re.match(r"^(\d{2})", article_slug)
    if not match:
        return None

    return int(match.group(1))


def load_category_sections(category_dir):
    sections_path = os.path.join(category_dir, "sections.txt")
    if not os.path.isfile(sections_path):
        return []

    sections = []
    with open(sections_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue

            match = re.match(r"^(\d{2})\s*-\s*(\d{2})\s*:\s*(.+)$", line)
            if not match:
                continue

            start = int(match.group(1))
            end = int(match.group(2))
            title = match.group(3).strip()

            if start > end or not title:
                continue

            sections.append({
                "start": start,
                "end": end,
                "title": title,
            })

    return sections


def get_article_section(article, sections):
    article_number = article["number"]
    if article_number is None:
        return None

    for section in sections:
        if section["start"] <= article_number <= section["end"]:
            return section

    return None


def build_home_article_search_text(category, article, category_search_text):
    return (
        f'{category_search_text} {article["title"]} '
        f'{article["search_text"]}'
    )


def render_home_article_lists(category, category_search_text):
    sections = category["sections"]
    if not sections:
        return render_home_article_group(
            category,
            category["articles"],
            category_search_text,
        )

    groups = [
        {
            "title": section["title"],
            "section": section,
            "articles": [],
        }
        for section in sections
    ]
    ungrouped_articles = []

    for article in category["articles"]:
        section = get_article_section(article, sections)
        if section is None:
            ungrouped_articles.append(article)
            continue

        group_index = sections.index(section)
        groups[group_index]["articles"].append(article)

    rendered_groups = ""
    for group in groups:
        if not group["articles"]:
            continue

        rendered_groups += render_home_article_group(
            category,
            group["articles"],
            category_search_text,
            group["title"],
            f'{group["section"]["start"]:02d}-{group["section"]["end"]:02d}',
        )

    if ungrouped_articles:
        rendered_groups += render_home_article_group(
            category,
            ungrouped_articles,
            category_search_text,
            "Без раздела",
            "ungrouped",
        )

    return rendered_groups


def render_home_article_group(category, articles, category_search_text, title="", id_suffix="main"):
    links = ""
    protected_links = ""
    group_search_text = f"{category_search_text} {title}"

    for article in articles:
        article["search_text"] = build_home_article_search_text(
            category,
            article,
            group_search_text,
        )
        if article["protected"]:
            protected_links += render_article_list_item(
                article,
                protected=True,
            )
        else:
            links += render_article_list_item(article)

    regular_list = ""
    if links:
        regular_list = f"""
            <ul class="article-list">
                {links}
            </ul>
        """

    protected_list = ""
    if protected_links:
        protected_id_source = f"{category['slug']}-{id_suffix}"
        protected_id = f"protected-{normalize_category_slug(protected_id_source).lower()}"
        protected_list = f"""
            <div class="protected-articles" data-protected-articles>
                <button class="protected-toggle" type="button" aria-expanded="false" aria-controls="{html.escape(protected_id)}">
                    Показать защищённые статьи
                </button>
                <ul id="{html.escape(protected_id)}" class="article-list protected-article-list" hidden>
                    {protected_links}
                </ul>
            </div>
        """

    if not regular_list and not protected_list:
        return ""

    heading = ""
    group_class = "category-section"
    if title:
        heading = f'<h2 class="category-section-title">{html.escape(title)}</h2>'
    else:
        group_class += " category-section-plain"

    return f"""
        <section class="{group_class}" data-category-section>
            {heading}
            {regular_list}
            {protected_list}
        </section>
    """


def render_author_article_item(article):
    badge = ""
    protected_class = ""
    if article["protected"]:
        protected_class = " protected-article"
        badge = '<span class="protected-badge">закрыто</span>'

    category = article["category"]
    search_text = f'{category["title"]} {article["title"]} {article["search_text"]}'

    return f"""
        <li class="article-item{protected_class}" data-search="{html.escape(search_text)}">
            <a href="{article["url"]}">{html.escape(article["title"])}</a>
            {badge}
        </li>
    """


def render_author_article_groups(articles, empty_message):
    articles_by_category = {}
    for article in sorted(
        articles,
        key=lambda item: (
            item["category"]["slug"].casefold(),
            item["slug"].casefold(),
        ),
    ):
        category = article["category"]
        articles_by_category.setdefault(category["slug"], {
            "category": category,
            "articles": [],
        })["articles"].append(article)

    groups = ""
    for group in articles_by_category.values():
        category = group["category"]
        article_items = "".join(
            render_author_article_item(article)
            for article in group["articles"]
        )
        groups += f"""
            <section class="author-article-group">
                <h3><a href="{html.escape(category["url"])}">{html.escape(category["title"])}</a></h3>
                <ul class="article-list">
                    {article_items}
                </ul>
            </section>
        """

    return groups or f'<p class="no-results">{html.escape(empty_message)}</p>'


def open_activity_database():
    os.makedirs(os.path.dirname(os.path.abspath(ACTIVITY_DB_PATH)), exist_ok=True)
    connection = sqlite3.connect(ACTIVITY_DB_PATH, timeout=5)
    try:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS visitors ("
            "visitor_id TEXT PRIMARY KEY, last_seen REAL NOT NULL)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS visitors_last_seen ON visitors (last_seen)"
        )
        connection.execute(
            "CREATE TABLE IF NOT EXISTS publications ("
            "url TEXT PRIMARY KEY, first_seen REAL NOT NULL)"
        )
    except sqlite3.Error:
        connection.close()
        raise
    return connection


def record_visitor(visitor_id, now=None):
    now = time.time() if now is None else now
    visitor_hash = hashlib.sha256(visitor_id.encode("ascii")).hexdigest()
    connection = open_activity_database()
    try:
        with connection:
            connection.execute(
                "DELETE FROM visitors WHERE last_seen <= ?",
                (now - VISITOR_WINDOW_SECONDS,),
            )
            connection.execute(
                "INSERT INTO visitors (visitor_id, last_seen) VALUES (?, ?) "
                "ON CONFLICT(visitor_id) DO UPDATE SET last_seen = excluded.last_seen",
                (visitor_hash, now),
            )
            return connection.execute("SELECT COUNT(*) FROM visitors").fetchone()[0]
    finally:
        connection.close()


def get_recent_articles(articles, limit=5):
    public_articles = [article for article in articles.values() if not article["protected"]]
    timestamps = {}
    for article in public_articles:
        path = os.path.join(ARTICLES_DIR, article["category"]["slug"], article["slug"] + ".md")
        try:
            timestamps[article["url"]] = os.path.getmtime(path)
        except OSError:
            timestamps[article["url"]] = 0

    connection = open_activity_database()
    try:
        with connection:
            # Seed an existing library from file dates; keep publication order on later edits.
            initialized = connection.execute("SELECT 1 FROM publications LIMIT 1").fetchone()
            now = time.time()
            connection.executemany(
                "INSERT OR IGNORE INTO publications (url, first_seen) VALUES (?, ?)",
                [
                    (article["url"], now if initialized else timestamps[article["url"]])
                    for article in public_articles
                ],
            )
            publication_dates = dict(connection.execute("SELECT url, first_seen FROM publications"))
    finally:
        connection.close()

    return [
        (article, publication_dates[article["url"]])
        for article in sorted(
            public_articles,
            key=lambda item: (-publication_dates[item["url"]], item["url"]),
        )[:limit]
    ]


def render_home_sidebar(visitor_count, recent_articles, articles=None):
    count = str(visitor_count) if visitor_count is not None else "—"
    recent_items = ""
    for article, timestamp in recent_articles or []:
        date = datetime.fromtimestamp(timestamp)
        recent_items += f"""
            <li>
                <a href="{html.escape(article["url"], quote=True)}">{html.escape(article["title"])}</a>
                <span class="recent-article-category">{html.escape(article["category"]["title"])}</span>
                <time datetime="{date.date().isoformat()}">{date.strftime("%d.%m.%Y")}</time>
            </li>
        """

    recent_content = (
        f'<ol class="recent-articles">{recent_items}</ol>' if recent_items
        else '<p class="sidebar-empty">Пока нет открытых статей.</p>'
    )
    if recent_articles is None:
        recent_content = '<p class="sidebar-empty">Список временно недоступен.</p>'
    return f"""
        <aside class="home-sidebar" aria-label="Активность сайта">
            <section class="home-visitor-stats" aria-labelledby="visitor-stats-title">
                <h2 id="visitor-stats-title">Посетители</h2>
                <p class="visitor-count">{count}</p>
                <p class="visitor-period">За последние 24 часа</p>
            </section>
            <section class="home-recent" aria-labelledby="recent-articles-title">
                <h2 id="recent-articles-title">Новые статьи</h2>
                {recent_content}
            </section>
            <section class="home-recent" aria-labelledby="updated-articles-title">
                <h2 id="updated-articles-title"><a href="/updates">Обновления</a></h2>
                {knowledge.render_updates(articles or {}, limit=5)}
            </section>
        </aside>
    """


def load_content():
    categories = []
    articles_by_url = {}
    authors = load_authors()
    glossary = knowledge.load_glossary(ARTICLES_DIR)

    if not os.path.isdir(ARTICLES_DIR):
        return categories, articles_by_url, authors

    for category_slug in sorted(os.listdir(ARTICLES_DIR)):
        category_dir = os.path.join(ARTICLES_DIR, category_slug)
        if not os.path.isdir(category_dir):
            continue

        category_title = read_text_file(
            os.path.join(category_dir, "category.txt"),
            category_slug,
        )
        category_description = read_text_file(
            os.path.join(category_dir, "description.txt"),
        )
        category_description_html = ""
        if category_description:
            category_description_html = render_description_markdown(category_description)
        category_sections = load_category_sections(category_dir)

        category = {
            "slug": category_slug,
            "url": f"/categories/{quote(category_slug)}",
            "title": category_title,
            "description": category_description,
            "description_html": category_description_html,
            "sections": category_sections,
            "password_env": get_category_password_env(category_slug),
            "articles": [],
        }

        for filename in sorted(os.listdir(category_dir)):
            if not filename.endswith(".md"):
                continue

            article_slug = os.path.splitext(filename)[0]
            article_path = os.path.join(category_dir, filename)

            with open(article_path, "r", encoding="utf-8") as f:
                content = f.read()

            metadata, content = parse_article_metadata(content)
            article_authors = [
                get_or_create_author(authors, author_slug)
                for author_slug in metadata["author_slugs"]
            ]
            article_editors = [
                get_or_create_author(authors, editor_slug)
                for editor_slug in metadata["editor_slugs"]
            ]
            contributor_search_text = " ".join(
                author["title"] for author in article_authors + article_editors
            )
            content_html, toc_html = render_markdown(content, glossary, heading_links=True)
            article_title = get_article_title(content, article_slug)
            search_content = article_title if metadata["protected"] else content
            url = f"/{quote(category_slug)}/{quote(article_slug)}"
            article = {
                "title": article_title,
                "content": content_html,
                "toc": toc_html,
                "url": url,
                "search_text": f"{search_content} {contributor_search_text}",
                "protected": metadata["protected"],
                "category": category,
                "slug": article_slug,
                "number": parse_article_number(article_slug),
                "authors": article_authors,
                "editors": article_editors,
                "updated": knowledge.valid_date(metadata.get("updated")),
                "update_note": metadata.get("update_note", ""),
                "requires": metadata.get("requires", []),
                "related": metadata.get("related", []),
                "next": metadata.get("next", []),
                "source_path": article_path,
            }

            category["articles"].append(article)
            articles_by_url[url] = article
            for author in article_authors:
                author["articles"].append(article)
            for editor in article_editors:
                editor["edited_articles"].append(article)

        if category["articles"]:
            categories.append(category)

    categories.sort(key=lambda category: category["slug"].casefold())
    return categories, articles_by_url, authors


class Handler(feedback.FeedbackMixin, BaseHTTPRequestHandler):
    def feedback_database_path(self):
        return os.path.join(os.path.dirname(os.path.abspath(ACTIVITY_DB_PATH)), "feedback.sqlite3")

    def render_utility_page(self, title, body, status=200, headers=None, *, wide=False, extra_head=""):
        container_class = "container article-container research-container" if wide else "container"
        self.send_html(f'''<!DOCTYPE html><html lang="ru"><head>
            <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
            <title>{html.escape(title)} — База знаний</title>
            <link rel="icon" href="/favicon.ico" type="image/x-icon">
            {render_theme_bootstrap()}<link rel="stylesheet" href="/static/style.css">{extra_head}
            <script src="/static/site.js" defer></script></head><body>
            <div class="{container_class}">{render_page_header()}<main><h1>{html.escape(title)}</h1>{body}</main>{render_site_footer()}</div>
            </body></html>''', status, headers)

    def end_headers(self):
        feedback_cookie = getattr(self, "feedback_cookie", None)
        if feedback_cookie:
            self.send_header("Set-Cookie", feedback_cookie)
            self.feedback_cookie = None
        visitor_cookie = getattr(self, "visitor_cookie", None)
        if visitor_cookie:
            self.send_header("Set-Cookie", visitor_cookie)
            self.visitor_cookie = None
        if getattr(self, "is_content_page", False):
            self.send_header("Cache-Control", "private, no-store")
        super().end_headers()

    def track_visitor(self):
        user_agent = self.headers.get("User-Agent", "")
        if re.search(r"bot|crawler|spider|preview|curl/|python-urllib", user_agent, re.IGNORECASE):
            connection = open_activity_database()
            try:
                return connection.execute(
                    "SELECT COUNT(*) FROM visitors WHERE last_seen > ?",
                    (time.time() - VISITOR_WINDOW_SECONDS,),
                ).fetchone()[0]
            finally:
                connection.close()

        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except CookieError:
            cookies = SimpleCookie()
        cookie = cookies.get(VISITOR_COOKIE_NAME)
        visitor_id = cookie.value if cookie else ""
        if not re.fullmatch(r"[a-f0-9]{32}", visitor_id):
            visitor_id = secrets.token_hex(16)
            forwarded_proto = self.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
            secure = "; Secure" if forwarded_proto == "https" else ""
            self.visitor_cookie = (
                f"{VISITOR_COOKIE_NAME}={visitor_id}; Path=/; "
                f"Max-Age={VISITOR_COOKIE_MAX_AGE}; HttpOnly; SameSite=Lax{secure}"
            )
        return record_visitor(visitor_id)

    def send_html(self, content, status=200, headers=None):
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(content.encode("utf-8"))

    def send_file(self, file_path, content_type=None):
        guessed_type = mimetypes.guess_type(file_path)[0]

        self.send_response(200)
        self.send_header("Content-type", content_type or guessed_type or "application/octet-stream")
        self.end_headers()

        with open(file_path, "rb") as f:
            self.wfile.write(f.read())

    def has_article_access(self, article):
        if not article["protected"]:
            return True

        category = article["category"]
        password = get_category_password(category)
        if not password:
            return False

        cookie_header = self.headers.get("Cookie", "")
        cookies = SimpleCookie()
        try:
            cookies.load(cookie_header)
        except CookieError:
            return False

        cookie_name = get_category_auth_cookie_name(category)
        auth_cookie = cookies.get(cookie_name)
        if not auth_cookie:
            return False

        expected_token = build_auth_token(category, password)
        return hmac.compare_digest(auth_cookie.value, expected_token)

    def render_password_page(self, article, status=200, error=""):
        category = article["category"]
        site_footer = render_site_footer()
        escaped_title = html.escape(article["title"])
        escaped_category = html.escape(category["title"])
        action = html.escape(learning_paths.article_request_url(self.path, article, getattr(self, 'learning_paths', {})))

        error_html = ""
        if error:
            error_html = f'<p class="auth-error">{html.escape(error)}</p>'

        self.send_html(f"""
            <!DOCTYPE html>
            <html lang="ru">
            <head>
                <meta charset="utf-8">
                <meta name="viewport" content="width=device-width, initial-scale=1">
                <title>Доступ ограничен — {escaped_title}</title>
                <link rel="icon" href="/favicon.ico" type="image/x-icon" sizes="any">
                {render_theme_bootstrap()}
                <link rel="stylesheet" href="/static/style.css">
                <script src="/static/site.js" defer></script>
            </head>
            <body>
                <div class="container auth-container">
                    {render_page_header()}
                    <main class="auth-card">
                        <p class="auth-kicker">Закрытая статья</p>
                        <h1>{escaped_title}</h1>
                        <p class="auth-note">
                            Эта статья относится к разделу
                            «<a href="{html.escape(category["url"])}">{escaped_category}</a>».
                            Введите пароль раздела, чтобы открыть все защищённые статьи внутри него.
                        </p>
                        {error_html}
                        <form class="auth-form" method="post" action="{action}">
                            <label for="article-password">Пароль</label>
                            <div class="auth-form-row">
                                <input id="article-password" name="password" type="password" autocomplete="current-password" required autofocus>
                                <button type="submit">Открыть</button>
                            </div>
                        </form>
                    </main>
                    {site_footer}
                </div>
            </body>
            </html>
        """, status=status)

    def do_POST(self):
        self.visitor_cookie = None
        self.is_content_page = False
        path = urlparse(self.path).path
        categories, articles, authors = load_content()
        self.learning_paths, _ = load_learning_paths(articles)

        if path == "/admin/feedback":
            self.handle_feedback_admin("POST")
            return
        if path.endswith("/feedback") and path[:-len("/feedback")] in articles:
            self.handle_article_feedback(articles[path[:-len("/feedback")]])
            return

        if path not in articles or not articles[path]["protected"]:
            self.send_response(404)
            self.end_headers()
            return

        article = articles[path]
        category = article["category"]
        password = get_category_password(category)

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            content_length = 0

        if content_length > MAX_FORM_BYTES:
            self.render_password_page(
                article,
                status=413,
                error="Слишком большой запрос. Попробуйте ввести пароль ещё раз.",
            )
            return

        raw_body = self.rfile.read(content_length).decode("utf-8", errors="replace")
        form = parse_qs(raw_body)
        submitted_password = form.get("password", [""])[0]

        if password and hmac.compare_digest(submitted_password, password):
            cookie_name = get_category_auth_cookie_name(category)
            token = build_auth_token(category, password)
            cookie_path = f"/{quote(category['slug'])}"

            self.send_response(303)
            self.send_header("Location", learning_paths.article_request_url(self.path, article, self.learning_paths))
            self.send_header(
                "Set-Cookie",
                f"{cookie_name}={token}; Path={cookie_path}; HttpOnly; SameSite=Lax",
            )
            self.end_headers()
            return

        error = "Пароль не подошёл."
        if not password:
            error = "Доступ к этому разделу пока не настроен."

        self.render_password_page(article, status=403, error=error)

    def do_GET(self):
        self.visitor_cookie = None
        self.is_content_page = False
        path = urlparse(self.path).path

        if path == "/admin/feedback":
            self.handle_feedback_admin()
            return

        if re.match(r"^/[^/]+/files(?:/|$)", unquote(path)):
            attachment = knowledge.attachment_path(ARTICLES_DIR, path)
            if attachment:
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", "attachment; filename=\"download\"; filename*=UTF-8''" + quote(attachment.name, safe=""))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(attachment.stat().st_size))
                self.end_headers()
                with open(attachment, "rb") as source:
                    while chunk := source.read(65536):
                        self.wfile.write(chunk)
            else:
                self.send_response(404)
                self.end_headers()
            return

        if path == "/favicon.ico" and os.path.isfile(FAVICON_FILE):
            self.send_file(FAVICON_FILE, "image/x-icon")
            return

        if path == motor_research.ROUTE:
            self.is_content_page = True
            try:
                data = motor_research.load_data(ARTICLES_DIR)
            except (OSError, UnicodeError, ValueError, csv.Error) as error:
                self.log_error("Motor research data unavailable: %s", error)
                self.render_utility_page(motor_research.TITLE,
                    '<p role="alert">Данные исследования временно недоступны. Проверьте наличие и формат CSV.</p>', status=503)
                return
            try:
                self.track_visitor()
            except (OSError, sqlite3.Error) as error:
                self.log_error("Cannot update visitor statistics: %s", error)
            self.render_utility_page(motor_research.TITLE, motor_research.render(data), wide=True,
                extra_head='<link rel="stylesheet" href="/static/motor-research.css">')
            return

        # --- STATIC FILES ---
        if path.startswith("/static/"):
            file_path = safe_join(STATIC_DIR, unquote(path[len("/static/"):]))

            if file_path and os.path.isfile(file_path):
                self.send_file(file_path)
            else:
                self.send_response(404)
                self.end_headers()

            return

        media_path = find_article_media(path)
        if media_path:
            self.send_file(media_path)
            return

        author_photo_path = find_author_photo(path)
        if author_photo_path:
            self.send_file(author_photo_path)
            return

        categories, articles, authors = load_content()
        paths, _ = load_learning_paths(articles)
        self.learning_paths = paths
        path_page = next((route for route in paths.values() if route['url'] == path), None)

        category_page = next(
            (category for category in categories if category["url"] == path),
            None,
        )
        if path == "/":
            self.is_content_page = True
        elif path in ("/authors", "/bookmarks", "/updates", "/paths") or path in articles or category_page is not None or path_page is not None:
            self.is_content_page = True
        elif path.startswith("/authors/"):
            parts = [unquote(part) for part in path.strip("/").split("/") if part]
            self.is_content_page = len(parts) == 2 and parts[1] in authors

        visitor_count = None
        if self.is_content_page:
            try:
                visitor_count = self.track_visitor()
            except (OSError, sqlite3.Error) as error:
                self.log_error("Cannot update visitor statistics: %s", error)

        if path == "/bookmarks":
            self.render_utility_page("Закладки", '<p data-bookmarks-empty role="status">Закладок пока нет.</p><ul class="bookmark-list" data-bookmark-list></ul><noscript><p>Закладки недоступны без JavaScript.</p></noscript>' + knowledge.catalog_html(articles))
            return
        if path == "/updates":
            self.render_utility_page("Обновления", knowledge.render_updates(articles))
            return
        if path == "/paths":
            self.render_utility_page("Учебные маршруты", learning_paths.render_path_list(paths))
            return
        if path_page is not None:
            first_step = learning_paths.step_url(path_page['steps'][0], path_page)
            body = '<p><a href="/paths">Все маршруты</a></p>'
            body += f'<p><a class="primary-link" href="{html.escape(first_step)}">Начать маршрут</a></p>'
            body += '<div class="learning-path-body">' + path_page['content'] + '</div>'
            self.render_utility_page(path_page['title'], body)
            return

        # --- MAIN PAGE ---
        if path == "/":
            try:
                recent_articles = get_recent_articles(articles)
            except (OSError, sqlite3.Error) as error:
                self.log_error("Cannot load recent articles: %s", error)
                recent_articles = None
            sidebar = render_home_sidebar(visitor_count, recent_articles, articles)
            self.send_response(200)
            self.send_header("Content-type", "text/html; charset=utf-8")
            self.end_headers()

            announcement = load_announcement()
            site_footer = render_site_footer()
            category_blocks = ""
            home_authors = render_home_authors(authors)
            for category in categories:
                description = ""
                if category["description"]:
                    description = (
                        f'<div class="category-description">'
                        f'{category["description_html"]}</div>'
                    )

                category_search_text = (
                    f'{category["title"]} {category["description"]}'
                )
                article_lists = render_home_article_lists(
                    category,
                    category_search_text,
                )

                category_blocks += f"""
                    <details id="category-{html.escape(category["slug"])}" class="category" open data-search-category data-search="{html.escape(category_search_text)}">
                        <summary>
                            <span class="category-title">{html.escape(category["title"])}</span>
                            {render_category_authors(category)}
                        </summary>
                        {description}
                        <p class="category-page-link"><a href="{html.escape(category["url"])}">Открыть раздел</a></p>
                        {article_lists}
                    </details>
                """

            self.wfile.write(f"""
            <!DOCTYPE html>
            <html lang="ru">
            <head>
                <meta charset="utf-8">
                <meta name="viewport" content="width=device-width, initial-scale=1">
                <title>vdn@robo548</title>
                <link rel="icon" href="/favicon.ico" type="image/x-icon" sizes="any">
                {render_theme_bootstrap()}
                <link rel="stylesheet" href="/static/style.css">
                <script src="/static/site.js" defer></script>
            </head>
            <body class="home-page">
                <div class="home-layout">
                <main class="container home-content">
                    <header class="site-brand">
                        <div class="site-brand-main">
                            <img class="site-brand-icon" src="/static/site-icon.svg" alt="" width="48" height="48">
                            <div>
                                <p class="site-brand-kicker">VDN на Robo548</p>
                                <h1>База знаний</h1>
                            </div>
                        </div>
                        {render_theme_switcher()}
                    </header>
                    {announcement}
                    <section class="continue-reading" data-continue-reading hidden>
                        <h2>Продолжить чтение</h2><a data-continue-link href="/">Статья</a>
                    </section>
                    {knowledge.catalog_html(articles)}
                    <div class="search-box">
                        <label for="site-search">Поиск</label>
                        <input id="site-search" type="search" placeholder="Название, категория или текст статьи">
                    </div>
                    <p id="no-results" class="no-results" hidden>Ничего не найдено.</p>
                    {learning_paths.render_path_list(paths, home=True)}
                    {category_blocks}
                    {home_authors}
                    {site_footer}
                </main>
                {sidebar}
                </div>
            </body>
            </html>
            """.encode("utf-8"))

        # --- CATEGORY PAGE ---
        elif category_page is not None:
            category = category_page
            category_search_text = f'{category["title"]} {category["description"]}'
            article_lists = render_home_article_lists(category, category_search_text)
            description = ""
            if category["description_html"]:
                description = (
                    '<div class="category-description">'
                    f'{category["description_html"]}</div>'
                )
            self.send_html(f"""
            <!DOCTYPE html>
            <html lang="ru">
            <head>
                <meta charset="utf-8">
                <meta name="viewport" content="width=device-width, initial-scale=1">
                <title>{html.escape(category["title"])} — База знаний</title>
                <link rel="icon" href="/favicon.ico" type="image/x-icon" sizes="any">
                {render_theme_bootstrap()}
                <link rel="stylesheet" href="/static/style.css">
                <script src="/static/site.js" defer></script>
            </head>
            <body class="category-page">
                <div class="container">
                    {render_page_header()}
                    <main>
                        <header class="category-page-header">
                            <h1>{html.escape(category["title"])}</h1>
                            {render_category_authors(category)}
                            {description}
                        </header>
                        <div class="search-box">
                            <label for="site-search">Поиск по разделу</label>
                            <input id="site-search" type="search" placeholder="Название, автор или текст статьи">
                        </div>
                        <p id="no-results" class="no-results" hidden>Ничего не найдено.</p>
                        <div class="category-articles" data-search-category data-search="{html.escape(category_search_text)}">
                            {article_lists}
                        </div>
                    </main>
                    {render_site_footer()}
                </div>
            </body>
            </html>
            """)

        # --- AUTHORS LIST ---
        elif path == "/authors":
            site_footer = render_site_footer()
            author_cards = ""
            for author in sort_authors(authors):
                articles_count = len(author["articles"])
                edited_count = len(author["edited_articles"])
                description = author["description_html"] or "<p>Описание пока не добавлено.</p>"
                author_cards += f"""
                    <article class="author-card">
                        <a class="author-card-photo-link" href="{author["url"]}">
                            {render_author_photo(author, "author-card-photo")}
                        </a>
                        <div class="author-card-body">
                            <h2><a href="{author["url"]}">{html.escape(author["title"])}</a></h2>
                            <div class="author-description">{description}</div>
                            <p class="author-article-count">Как автор: {articles_count} · Как редактор: {edited_count}</p>
                        </div>
                    </article>
                """

            if not author_cards:
                author_cards = '<p class="no-results">Авторы пока не добавлены.</p>'

            self.send_html(f"""
            <!DOCTYPE html>
            <html lang="ru">
            <head>
                <meta charset="utf-8">
                <meta name="viewport" content="width=device-width, initial-scale=1">
                <title>Авторы</title>
                <link rel="icon" href="/favicon.ico" type="image/x-icon" sizes="any">
                {render_theme_bootstrap()}
                <link rel="stylesheet" href="/static/style.css">
                <script src="/static/site.js" defer></script>
            </head>
            <body>
                <div class="container">
                    {render_page_header()}
                    <main>
                        <h1>Авторы</h1>
                        <div class="author-grid">
                            {author_cards}
                        </div>
                    </main>
                    {site_footer}
                </div>
            </body>
            </html>
            """)

        # --- AUTHOR PAGE ---
        elif path.startswith("/authors/"):
            parts = [unquote(part) for part in path.strip("/").split("/") if part]
            if len(parts) != 2 or parts[0] != "authors" or parts[1] not in authors:
                site_footer = render_site_footer()
                self.send_html(f"""
                <!DOCTYPE html>
                <html lang="ru">
                <head>
                    <meta charset="utf-8">
                    <meta name="viewport" content="width=device-width, initial-scale=1">
                    <title>Автор не найден</title>
                    <link rel="icon" href="/favicon.ico" type="image/x-icon" sizes="any">
                    {render_theme_bootstrap()}
                    <link rel="stylesheet" href="/static/style.css">
                    <script src="/static/site.js" defer></script>
                </head>
                <body>
                    <div class="container not-found">
                        {render_page_header(label="VDN · Robo548")}
                        <p class="not-found-code">404</p>
                        <h1>Автор не найден</h1>
                        <p class="not-found-text">Такой автор пока не добавлен.</p>
                        <a class="primary-link" href="/authors">К списку авторов</a>
                        {site_footer}
                    </div>
                </body>
                </html>
                """, status=404)
            else:
                author = authors[parts[1]]
                site_footer = render_site_footer()
                description = author["description_html"] or "<p>Описание пока не добавлено.</p>"
                article_groups = render_author_article_groups(
                    author["articles"], "Авторские статьи пока не указаны.",
                )
                edited_groups = render_author_article_groups(
                    author["edited_articles"], "Редакторские статьи пока не указаны.",
                )

                self.send_html(f"""
                <!DOCTYPE html>
                <html lang="ru">
                <head>
                    <meta charset="utf-8">
                    <meta name="viewport" content="width=device-width, initial-scale=1">
                    <title>{html.escape(author["title"])}</title>
                    <link rel="icon" href="/favicon.ico" type="image/x-icon" sizes="any">
                    {render_theme_bootstrap()}
                    <link rel="stylesheet" href="/static/style.css">
                    <script src="/static/site.js" defer></script>
                </head>
                <body>
                    <div class="container">
                        {render_page_header("/authors", "Авторы", "К списку авторов")}
                        <main>
                            <section class="author-profile">
                                {render_author_photo(author, "author-profile-photo")}
                                <div class="author-profile-body">
                                    <h1>{html.escape(author["title"])}</h1>
                                    <div class="author-description">{description}</div>
                                </div>
                            </section>
                            <section class="author-articles author-written-articles">
                                <h2>Статьи автора</h2>
                                {article_groups}
                            </section>
                            <section class="author-articles author-edited-articles">
                                <h2>Статьи под редакцией</h2>
                                {edited_groups}
                            </section>
                        </main>
                        {site_footer}
                    </div>
                </body>
                </html>
                """)

        # --- ARTICLE PAGE ---
        elif path in articles:
            article = articles[path]
            if not self.has_article_access(article):
                self.render_password_page(article)
                return

            category = article["category"]
            site_footer = render_site_footer()
            article_index = category["articles"].index(article)
            article_authors = render_article_authors(article, "article-page-authors")
            article_editors = render_article_editors(article)
            article_tools = knowledge.article_tools(article)
            article_prerequisites = knowledge.render_relations(article, articles, fields=('requires',))
            article_relations = knowledge.render_relations(article, articles, fields=('related', 'next'))
            article_feedback = self.render_article_feedback(article)
            active_path = learning_paths.active_path(self.path, article, paths)
            article_paths = learning_paths.render_article_paths(article, paths, active_path)
            route_slug = active_path['slug'] if active_path else ''
            previous_article = (
                category["articles"][article_index - 1] if article_index > 0 else None
            )
            next_article = (
                category["articles"][article_index + 1]
                if article_index < len(category["articles"]) - 1
                else None
            )

            def render_article_nav_item(item, label, class_name):
                if not item:
                    return (
                        f'<span class="article-nav-item {class_name} is-disabled">'
                        f'{html.escape(label)}</span>'
                    )

                title = html.escape(item["title"])
                return (
                    f'<a class="article-nav-item {class_name}" href="{item["url"]}" '
                    f'title="{title}">{html.escape(label)}</a>'
                )

            article_nav = f"""
                <nav class="article-bottom-nav" aria-label="Навигация по статьям">
                    <div class="article-bottom-nav-inner">
                        {render_article_nav_item(previous_article, "← Предыдущая", "is-prev")}
                        <a class="article-nav-item is-home" href="/">На главную</a>
                        {render_article_nav_item(next_article, "Следующая →", "is-next")}
                    </div>
                </nav>
            """
            toc = ""
            if article["toc"]:
                toc = f"""
                    <aside class="toc-panel" data-toc-panel>
                        <div class="toc-header">
                            <h2>Оглавление</h2>
                            <button class="toc-toggle" type="button" aria-expanded="true" aria-controls="article-toc">
                                Свернуть
                            </button>
                        </div>
                        <nav id="article-toc" class="toc" aria-label="Оглавление">
                            {article["toc"]}
                        </nav>
                    </aside>
                """

            self.send_response(200)
            self.send_header("Content-type", "text/html; charset=utf-8")
            self.end_headers()

            self.wfile.write(f"""
            <!DOCTYPE html>
            <html lang="ru">
            <head>
                <meta charset="utf-8">
                <meta name="viewport" content="width=device-width, initial-scale=1">
                <title>{html.escape(article["title"])}</title>
                <link rel="icon" href="/favicon.ico" type="image/x-icon" sizes="any">
                {render_theme_bootstrap()}
                <link rel="stylesheet" href="/static/style.css">
                <script>
                    window.MathJax = {{
                        tex: {{
                            inlineMath: [["\\\\(", "\\\\)"], ["$", "$"]],
                            displayMath: [["\\\\[", "\\\\]"], ["$$", "$$"]],
                            processEscapes: true,
                        }},
                        options: {{
                            skipHtmlTags: ["script", "noscript", "style", "textarea", "pre", "code"],
                        }},
                    }};
                </script>
                <script src="https://cdn.jsdelivr.net/npm/mathjax@3/es5/tex-chtml.js" defer></script>
                <script src="https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/highlight.min.js" defer></script>
                <script src="/static/site.js" defer></script>
            </head>
            <body class="article-page">
                <div class="container article-container">
                    {render_page_header()}
                    <div class="article-layout">
                        {toc}
                        <main class="article-main">
                            <nav class="article-category" aria-label="Раздел статьи">
                                <a href="{html.escape(category["url"])}">{html.escape(category["title"])}</a>
                            </nav>
                            {article_authors}
                            {article_editors}
                            {article_tools}
                            {article_prerequisites}
                            {article_paths}
                            <article class="article-body" data-article-url="{html.escape(article['url'])}" data-article-title="{html.escape(article['title'])}" data-article-category="{html.escape(category['title'])}" data-learning-route="{html.escape(route_slug)}">
                                {article["content"]}
                            </article>
                            {article_relations}
                            {article_feedback}
                        </main>
                    </div>
                    {site_footer}
                </div>
                {article_nav}
            </body>
            </html>
            """.encode("utf-8"))

        # --- 404 ---
        else:
            site_footer = render_site_footer()
            category_links = ""
            for category in categories:
                category_links += (
                    f'<li><a href="{html.escape(category["url"])}">'
                    f'{html.escape(category["title"])}</a></li>'
                )

            suggestions = ""
            if category_links:
                suggestions = f"""
                    <div class="not-found-suggestions">
                        <h2>Пока робот ищет страницу...</h2>
                        <p>Можете перейти в один из разделов:</p>
                        <ul>
                            {category_links}
                        </ul>
                    </div>
                """

            self.send_response(404)
            self.send_header("Content-type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(f"""
        <!DOCTYPE html>
        <html lang="ru">
        <head>
            <meta charset="utf-8">
            <meta name="viewport" content="width=device-width, initial-scale=1">
            <title>404 — Робот потерял страницу</title>
            <link rel="icon" href="/favicon.ico" type="image/x-icon" sizes="any">
            {render_theme_bootstrap()}
            <link rel="stylesheet" href="/static/style.css">
            <script src="/static/site.js" defer></script>
        </head>
        <body>

        <div class="container not-found">

            {render_page_header(label="VDN · Robo548")}

            <div class="robot">
                🤖
            </div>

            <div class="search-light"></div>

            <p class="not-found-code">404</p>

            <h1>Кажется, робот свернул не туда...</h1>

            <p class="not-found-text">
                Запрошенная страница не найдена.
                Наш маленький робот уже отправился на поиски,
                но пока безуспешно.
            </p>

            <a class="primary-link" href="/">
                ← Вернуться на главную
            </a>

            {suggestions}

            {site_footer}

        </div>

        </body>
        </html>
        """.encode("utf-8"))


def main():
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Сервер запущен на порту {PORT}")
    httpd.serve_forever()


if __name__ == "__main__":
    main()
