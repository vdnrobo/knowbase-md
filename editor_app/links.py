"""Source-preserving Markdown destinations and renderer-exact heading catalogs."""

from difflib import SequenceMatcher
from html import escape, unescape
from html.parser import HTMLParser
import re
import unicodedata
from urllib.parse import urlsplit

from .workspace_storage import WorkspaceError


class Document(HTMLParser):
    def __init__(self, rendered):
        super().__init__(convert_charrefs=True)
        self.headings, self.ids, self.links = [], set(), []
        self.heading_origins = []
        self.origin = None
        self.current = None
        self.feed(rendered)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids.add(attrs["id"])
        if tag in ("a", "img") and attrs.get("href" if tag == "a" else "src"):
            self.links.append({"url": attrs["href" if tag == "a" else "src"], "image": tag == "img"})
        if re.fullmatch(r"h[1-6]", tag):
            self.current = {"level": int(tag[1]), "id": attrs.get("id", ""), "text": ""}
            self.origin = attrs.get("data-editor-source-heading")

    def handle_data(self, data):
        if self.current is not None:
            self.current["text"] += data

    def handle_endtag(self, tag):
        if re.fullmatch(r"h[1-6]", tag) and self.current is not None:
            self.current["text"] = self.current["text"].strip()
            self.headings.append(self.current)
            self.heading_origins.append(self.origin)
            self.current = None


def render_document(source, glossary=None):
    # Do not reimplement the site's extension stack or mutate main's globals.
    import main
    renderer = main.create_markdown_renderer(glossary)
    document = Document(renderer.convert(source))
    document.unknown_terms = set(getattr(renderer, "knowledge_unknown_terms", ()))
    return document


def heading_catalog(source):
    """Return [{level, id, text}] from the actual site's Python renderer."""
    return render_document(source).headings


def _mask_code(source, *, inline=True, comments=True, indented=True):
    masked = list(source)

    def hide(start, end):
        for pos in range(start, end):
            if masked[pos] not in "\r\n":
                masked[pos] = " "

    fence = None
    offset = 0
    for line in source.splitlines(keepends=True):
        # SuperFences can nest in blockquotes, lists, admonitions and tabs.
        stripped = re.sub(r"^(?:[ \t]*>[ \t]?)+", "", line)
        match = re.match(r"^[ \t]*(`{3,}|~{3,})(.*?)[\r\n]*$", stripped)
        if fence:
            hide(offset, offset + len(line))
            if match and match[1][0] == fence[0] and len(match[1]) >= len(fence) and not match[2].strip():
                fence = None
        elif match:
            fence = match[1]
            hide(offset, offset + len(line))
        elif indented and re.match(r"^(?: {4}|\t)", line) and not line.lstrip().startswith(("#", ">")):
            hide(offset, offset + len(line))
        offset += len(line)
    for match in re.finditer(r"<(pre|code|script|style)\b[^>]*>.*?</\1\s*>", "".join(masked), re.I | re.S):
        hide(*match.span())
    if comments:
        for match in re.finditer(r"<!--.*?(?:-->|\Z)", "".join(masked), re.S):
            hide(*match.span())
    if inline:
        visible = "".join(masked)
        index = 0
        while index < len(visible):
            if visible[index] != "`":
                index += 1
                continue
            end = index + 1
            while end < len(visible) and visible[end] == "`":
                end += 1
            run = visible[index:end]
            closing = re.search(r"(?<!`)" + re.escape(run) + r"(?!`)", visible[end:])
            if closing:
                stop = end + closing.end()
                hide(index, stop)
                index = stop
            else:
                index = end
    return "".join(masked)


def destinations(source):
    """Locate only link/image destinations, references, HTML URLs and relation metadata."""
    visible = _mask_code(source, indented=False)
    spans = []

    def add(start, end, kind="markdown"):
        if end > start and not any(start < item["end"] and end > item["start"] for item in spans):
            value = source[start:end]
            value = unescape(value)
            spans.append({"start": start, "end": end, "url": value, "kind": kind})

    def destination(start):
        while start < len(source) and source[start].isspace():
            start += 1
        if start < len(source) and source[start] == "<":
            end = source.find(">", start + 1)
            return (start + 1, end) if end >= 0 else (start, start)
        end, depth = start, 0
        while end < len(source):
            char = source[end]
            if char == "\\" and end + 1 < len(source):
                end += 2
                continue
            if char == "(":
                depth += 1
            elif char == ")":
                if depth == 0:
                    break
                depth -= 1
            elif char.isspace() or char == "<":
                break
            end += 1
        return start, end

    for match in re.finditer(r"(?m)^ {0,3}\[[^\]\n]+\]:[ \t]*", visible):
        add(*destination(match.end()))
    # Balance labels so nested image labels and escaped punctuation remain intact.
    stack = []
    index = 0
    while index < len(visible):
        if visible[index] == "\\":
            index += 2
            continue
        if visible[index] == "[":
            stack.append(index)
        elif visible[index] == "]" and stack:
            stack.pop()
            if index + 1 < len(visible) and visible[index + 1] == "(":
                start, end = destination(index + 2)
                # The destination may contain punctuation that would confuse label scanning.
                if end > start and (visible[start:end].strip() or source[start - 1:start] == "<"):
                    add(start, end)
                    index = end
                    continue
        index += 1
    for tag in re.finditer(r"<[A-Za-z][^>]*>", visible):
        for attr in re.finditer(r"\b(?:href|src|poster)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))", tag[0], re.I):
            group = next(i for i in (1, 2, 3) if attr[i] is not None)
            add(tag.start() + attr.start(group), tag.start() + attr.end(group), "html")
    for match in re.finditer(r"<((?:https?://|/|#)[^<>\s]+)>", visible):
        add(*match.span(1))
    # Only leading, recognized relation comments are content destinations.
    position = 0
    while True:
        match = re.match(r"\s*<!--(.*?)-->", source[position:], re.S)
        if not match:
            break
        comment_start = position + match.start(1)
        relation = re.fullmatch(r"\s*(?:requires|related|next)\s*:(.*)", match[1], re.I | re.S)
        if relation:
            base = comment_start + relation.start(1)
            for value in re.finditer(r"[^,\s]+", relation[1]):
                add(base + value.start(), base + value.end(), "metadata")
        position += match.end()
    spans.sort(key=lambda item: item["start"])
    # Indentation can mean code or nested Markdown. Probe candidates through the
    # actual block parser, including unused reference definitions, to distinguish
    # these cases without a second, subtly different Markdown grammar.
    import main
    prefix = "https://workspace-link.invalid/source/"
    marked = source
    for index in reversed(range(len(spans))):
        item = spans[index]
        if item["kind"] != "metadata":
            marked = marked[:item["start"]] + prefix + str(index) + marked[item["end"]:]
    renderer = main.create_markdown_renderer()
    document = Document(renderer.convert(marked))
    rendered = {item["url"] for item in document.links}
    rendered.update(value[0] for value in renderer.references.values())
    return [item for index, item in enumerate(spans) if item["kind"] == "metadata" or prefix + str(index) in rendered]


def rewrite_links(source, transform):
    """Call transform(url) for structured destinations; preserve all other source bytes."""
    for item in reversed(destinations(source)):
        value = transform(item["url"])
        if value != item["url"]:
            if item["kind"] == "html":
                value = escape(value, quote=True)
            source = source[:item["start"]] + value + source[item["end"]:]
    return source


def _with_attribute(chunk, kind, attribute):
    if kind == "html":
        return chunk[:-1] + " " + attribute + ">"
    attr = re.search(r"\{([^}\n]*)\}\s*$", chunk)
    if attr:
        return chunk[:attr.end(1)] + " " + attribute + chunk[attr.end(1):]
    if kind == "atx":
        chunk = re.sub(r"[ \t]+#+[ \t]*$", "", chunk)
    return chunk.rstrip() + " {" + attribute + "}"


def _heading_sources(source):
    visible = _mask_code(source, inline=False)
    lines = source.splitlines(keepends=True)
    masks = visible.splitlines(keepends=True)
    result, offset = [], 0
    for index, (line, mask) in enumerate(zip(lines, masks)):
        match = re.match(r"^(?:[ \t]*>[ \t]?)*[ \t]*(?:[-+*] |\d+[.)] )?(#{1,6})(?:[ \t]+|$)(.*?)[\r\n]*$", mask)
        if match:
            end = offset + len(line.rstrip("\r\n"))
            result.append({"start": offset, "end": end, "line": index, "kind": "atx"})
        elif index + 1 < len(lines) and mask.strip() and re.fullmatch(r"[ \t]*(?:=+|-+)[ \t]*[\r\n]*", masks[index + 1]):
            result.append({"start": offset, "end": offset + len(line.rstrip("\r\n")), "line": index, "kind": "setext"})
        offset += len(line)
    for match in re.finditer(r"<h[1-6]\b[^>]*>", visible, re.I):
        result.append({"start": match.start(), "end": match.end(), "line": source[:match.start()].count("\n"), "kind": "html"})
    result.sort(key=lambda item: item["start"])
    # Candidate syntax is not enough: indented code, math and HTML blocks can
    # contain heading-looking lines. Let the real renderer identify the sources.
    marked = source
    for index in reversed(range(len(result))):
        location = result[index]
        chunk = _with_attribute(source[location["start"]:location["end"]], location["kind"], f'data-editor-source-heading="{index}"')
        marked = marked[:location["start"]] + chunk + marked[location["end"]:]
    document = render_document(marked)
    if document.headings != heading_catalog(source) or any(value is None for value in document.heading_origins):
        raise WorkspaceError("Cannot safely map rendered headings to Markdown source")
    return [result[int(value)] for value in document.heading_origins]


def unicode_slug(text):
    value = unicodedata.normalize("NFKC", text).lower()
    value = re.sub(r"[^\w\s-]", "", value, flags=re.UNICODE)
    return re.sub(r"[-\s]+", "-", value).strip("-") or "section"


def anchor_headings(source, previous=None):
    """Anchor every source H1-H6; retain old renderer IDs, Unicode-slug new headings.

    Pass previous='' for new documents; previous=None freezes the current engine IDs.
    Prefer editing the returned source so IDs survive arbitrary heading reorder/renames.
    """
    headings = heading_catalog(source)
    locations = _heading_sources(source)
    if len(headings) != len(locations):
        raise WorkspaceError("Cannot safely map all rendered headings to Markdown source")
    old = heading_catalog(previous) if previous is not None else headings
    assigned = {}
    if previous is None:
        assigned = {i: h["id"] for i, h in enumerate(headings) if h["id"]}
    else:
        signature = lambda h: (h["level"], h["text"])
        matcher = SequenceMatcher(a=[signature(h) for h in old], b=[signature(h) for h in headings], autojunk=False)
        for tag, i, end_i, j, end_j in matcher.get_opcodes():
            if tag == "equal" or tag == "replace" and end_i - i == end_j - j:
                for left, right in zip(range(i, end_i), range(j, end_j)):
                    if old[left]["id"]:
                        assigned[right] = old[left]["id"]
    explicit = {}
    for index, location in enumerate(locations):
        chunk = source[location["start"]:location["end"]]
        if (location["kind"] == "html" and re.search(r"\bid\s*=", chunk, re.I) or
                location["kind"] != "html" and re.search(r"\{[^}\n]*(?:#[^\s}]+|\bid\s*=)[^}\n]*\}\s*$", chunk)):
            explicit[index] = headings[index]["id"]
    assigned.update(explicit)
    owners = {}
    for index, identifier in assigned.items():
        if identifier and identifier in owners:
            raise WorkspaceError("Duplicate heading ID: " + identifier)
        if identifier:
            owners[identifier] = index
    # Other HTML IDs are also reserved for newly generated anchors.
    used = render_document(source).ids - {h["id"] for h in headings} | set(assigned.values())
    for index, heading in enumerate(headings):
        if index not in assigned or not assigned[index]:
            base = unicode_slug(heading["text"])
            candidate, suffix = base, 2
            while candidate in used:
                candidate = f"{base}-{suffix}"
                suffix += 1
            assigned[index] = candidate
        used.add(assigned[index])
    for index in reversed(range(len(locations))):
        if index in explicit:
            continue
        location = locations[index]
        chunk = source[location["start"]:location["end"]]
        identifier = assigned[index]
        if location["kind"] == "html":
            chunk = _with_attribute(chunk, "html", 'id="' + escape(identifier, quote=True) + '"')
        else:
            chunk = _with_attribute(chunk, location["kind"], "#" + identifier)
        source = source[:location["start"]] + chunk + source[location["end"]:]
    return source


def insert_link(label, destination, *, image=False):
    """Build safe Markdown; angle destinations preserve spaces and parentheses."""
    parsed = urlsplit(destination)
    if (parsed.scheme.lower() not in ("", "http", "https", "mailto", "tel") or
            parsed.netloc and not parsed.scheme or any(ord(c) < 32 for c in destination) or "\\" in destination):
        raise WorkspaceError("Unsafe link destination")
    label = str(label).replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]").replace("\n", " ").replace("\r", " ")
    destination = destination.replace("<", "%3C").replace(">", "%3E")
    return ("!" if image else "") + "[" + label + "](<" + destination + ">)"
