import socket
import ssl
import gzip
import time
import os
import platform
import tkinter
import tkinter.font

# ── Chapter 1: networking ────────────────────────────────────────────────────

SOCKET_CACHE = {}  # (scheme, host, port) -> (socket, file_obj)
HTTP_CACHE = {}    # url_string -> (expire_time, content)


class URL:
    def __init__(self, url):
        if url.startswith("data:"):
            self.scheme = "data"
            self.path = url[5:]
            return

        if url.startswith("view-source:"):
            self.scheme = "view-source"
            self.inner = URL(url[len("view-source:"):])
            return

        # Ex 2-6: about:blank (and any about: page) renders empty
        if url.startswith("about:"):
            self.scheme = "about"
            self.path = url[6:]
            return

        self.scheme, url = url.split("://", 1)
        assert self.scheme in ["http", "https", "file"], \
            "Unknown scheme: {}".format(self.scheme)

        if self.scheme == "file":
            self.path = url
            return

        if "/" not in url:
            url = url + "/"
        self.host, url = url.split("/", 1)
        self.path = "/" + url

        if ":" in self.host:
            self.host, port = self.host.split(":", 1)
            self.port = int(port)
        elif self.scheme == "http":
            self.port = 80
        elif self.scheme == "https":
            self.port = 443

    def __str__(self):
        if self.scheme in ("data", "about"):
            return "{}:{}".format(self.scheme, self.path)
        if self.scheme == "file":
            return "file://" + self.path
        if self.scheme == "view-source":
            return "view-source:" + str(self.inner)
        port_str = ""
        if (self.scheme == "http" and self.port != 80) or \
           (self.scheme == "https" and self.port != 443):
            port_str = ":{}".format(self.port)
        return "{}://{}{}{}".format(self.scheme, self.host, port_str, self.path)

    def _new_connection(self):
        s = socket.socket(
            family=socket.AF_INET,
            type=socket.SOCK_STREAM,
            proto=socket.IPPROTO_TCP,
        )
        s.connect((self.host, self.port))
        if self.scheme == "https":
            ctx = ssl.create_default_context()
            s = ctx.wrap_socket(s, server_hostname=self.host)
        return s, s.makefile("rb")

    def _send_request(self, s):
        req = "GET {} HTTP/1.1\r\n".format(self.path)
        req += "Host: {}\r\n".format(self.host)
        req += "Connection: keep-alive\r\n"
        req += "User-Agent: mini-browser/1.0\r\n"
        req += "Accept-Encoding: gzip\r\n"
        req += "\r\n"
        s.send(req.encode("utf8"))

    @staticmethod
    def _read_body(f, headers):
        if "chunked" in headers.get("transfer-encoding", ""):
            chunks = []
            while True:
                size_line = f.readline().decode("utf8", errors="replace").strip()
                chunk_size = int(size_line, 16)
                if chunk_size == 0:
                    f.readline()
                    break
                chunks.append(f.read(chunk_size))
                f.readline()
            return b"".join(chunks), True

        content_length = headers.get("content-length")
        if content_length is not None:
            return f.read(int(content_length)), True

        return f.read(), False

    def request(self, redirect_count=0):
        if redirect_count > 5:
            raise Exception("Too many redirects")

        if self.scheme == "about":
            return ""

        if self.scheme == "data":
            if "," in self.path:
                _, content = self.path.split(",", 1)
            else:
                content = self.path
            return content

        if self.scheme == "file":
            with open(self.path, "r", encoding="utf8") as fh:
                return fh.read()

        if self.scheme == "view-source":
            return self.inner.request()

        url_str = str(self)
        if url_str in HTTP_CACHE:
            expire_time, cached = HTTP_CACHE[url_str]
            if time.time() < expire_time:
                return cached

        cache_key = (self.scheme, self.host, self.port)
        try:
            if cache_key in SOCKET_CACHE:
                s, f = SOCKET_CACHE[cache_key]
            else:
                s, f = self._new_connection()
            self._send_request(s)
            statusline = f.readline().decode("utf8", errors="replace")
            if not statusline:
                raise OSError("server closed the connection")
        except OSError:
            SOCKET_CACHE.pop(cache_key, None)
            s, f = self._new_connection()
            self._send_request(s)
            statusline = f.readline().decode("utf8", errors="replace")

        _, status, _ = statusline.split(" ", 2)
        status = int(status)

        headers = {}
        while True:
            line = f.readline().decode("utf8", errors="replace")
            if line == "\r\n":
                break
            header, value = line.split(":", 1)
            headers[header.casefold()] = value.strip()

        if 300 <= status < 400:
            self._read_body(f, headers)
            location = headers.get("location", "")
            if location.startswith("/"):
                location = "{}://{}{}".format(self.scheme, self.host, location)
            return URL(location).request(redirect_count + 1)

        body_bytes, reusable = self._read_body(f, headers)

        if reusable:
            SOCKET_CACHE[cache_key] = (s, f)
        else:
            s.close()
            SOCKET_CACHE.pop(cache_key, None)

        if headers.get("content-encoding") == "gzip":
            body_bytes = gzip.decompress(body_bytes)

        content = body_bytes.decode("utf8", errors="replace")

        if status == 200:
            cc = headers.get("cache-control", "")
            if "no-store" not in cc:
                for part in cc.split(","):
                    part = part.strip()
                    if part.startswith("max-age="):
                        try:
                            max_age = int(part[8:])
                            HTTP_CACHE[url_str] = (time.time() + max_age, content)
                        except ValueError:
                            pass
                        break

        return content


# ── Chapters 2-5: graphics, text layout, HTML tree, block layout ─────────────

WIDTH, HEIGHT = 800, 600
HSTEP, VSTEP = 13, 18
SCROLL_STEP  = 100

_HERE       = os.path.dirname(os.path.abspath(__file__))
EMOJI_DIR   = os.path.join(_HERE, "emoji")
DEFAULT_URL = "file://{}/test.html".format(_HERE)

# ── font cache (Ch 3) ────────────────────────────────────────────────────────

FONTS = {}

def get_font(size, weight, style, family=None):
    key = (size, weight, style, family)
    if key not in FONTS:
        kwargs = dict(size=size, weight=weight, slant=style)
        if family:
            kwargs["family"] = family
        FONTS[key] = tkinter.font.Font(**kwargs)
    return FONTS[key]


# ── HTML tree nodes (Ch 4) ───────────────────────────────────────────────────

class Text:
    def __init__(self, text, parent):
        self.text     = text
        self.children = []
        self.parent   = parent

    def __repr__(self):
        return repr(self.text)


class Element:
    def __init__(self, tag, attributes, parent):
        self.tag        = tag
        self.attributes = attributes
        self.children   = []
        self.parent     = parent

    def __repr__(self):
        return "<{}>".format(self.tag)


# ── HTML parser (Ch 4) ───────────────────────────────────────────────────────

FORMATTING_TAGS = {"b", "i", "em", "strong", "small", "big", "sup", "abbr"}

ENTITY_MAP = {"lt": "<", "gt": ">", "amp": "&", "shy": "\N{soft hyphen}"}

def _resolve_entities(text):
    i, out = 0, ""
    while i < len(text):
        if text[i] == "&":
            end = text.find(";", i)
            if end != -1:
                out += ENTITY_MAP.get(text[i+1:end], "&")
                i = end + 1
                continue
        out += text[i]
        i += 1
    return out


class HTMLParser:
    SELF_CLOSING_TAGS = [
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    ]
    HEAD_TAGS = [
        "base", "basefont", "bgsound", "noscript",
        "link", "meta", "title", "style", "script",
    ]

    def __init__(self, body):
        self.body       = body
        self.unfinished = []

    # ── main parse loop ──────────────────────────────────────────────────────

    def parse(self):
        text    = ""
        in_tag  = False
        in_quote = None   # Ex 4-4: track open quote inside a tag
        i = 0
        while i < len(self.body):
            c = self.body[i]

            # Ex 4-1: skip HTML comments <!-- ... -->
            if not in_tag and self.body[i:i+4] == "<!--":
                end = self.body.find("-->", i + 4)
                i   = end + 3 if end != -1 else len(self.body)
                continue

            if in_tag and in_quote:
                # Ex 4-4: inside a quoted attribute value — only end on matching quote
                if c == in_quote:
                    in_quote = None
                text += c
            elif in_tag and c in ('"', "'"):
                # Ex 4-4: entering a quoted attribute value
                in_quote = c
                text += c
            elif c == "<":
                in_tag = True
                if text:
                    self.add_text(text)
                text = ""
            elif c == ">" and in_tag:
                in_tag   = False
                in_quote = None
                raw_tag  = text
                self.add_tag(raw_tag)

                # Ex 4-3: script content — scan raw until </script
                tag_name = raw_tag.split()[0].casefold() if raw_tag.split() else ""
                if tag_name == "script":
                    end = self.body.lower().find("</script", i + 1)
                    if end != -1:
                        script_body = self.body[i + 1:end]
                        if script_body.strip():
                            self.add_text(script_body)
                        close_gt = self.body.find(">", end)
                        self.add_tag("/script")
                        i = close_gt + 1 if close_gt != -1 else len(self.body)
                        text = ""
                        continue
                text = ""
            else:
                text += c
            i += 1

        if not in_tag and text:
            self.add_text(text)
        return self.finish()

    # ── attribute parsing ────────────────────────────────────────────────────

    def get_attributes(self, raw):
        """Ex 4-4: parse tag name + attributes, handling quoted values."""
        tag   = ""
        attrs = {}
        i     = 0

        while i < len(raw) and raw[i].isspace():
            i += 1
        while i < len(raw) and not raw[i].isspace() and raw[i] != "=":
            tag += raw[i]; i += 1
        tag = tag.casefold()

        while i < len(raw):
            while i < len(raw) and raw[i].isspace():
                i += 1
            if i >= len(raw):
                break
            key = ""
            while i < len(raw) and not raw[i].isspace() and raw[i] != "=":
                key += raw[i]; i += 1
            key = key.casefold()
            if not key:
                i += 1; continue
            if i < len(raw) and raw[i] == "=":
                i += 1
                if i < len(raw) and raw[i] in ('"', "'"):
                    q = raw[i]; i += 1; val = ""
                    while i < len(raw) and raw[i] != q:
                        val += raw[i]; i += 1
                    i += 1   # closing quote
                else:
                    val = ""
                    while i < len(raw) and not raw[i].isspace():
                        val += raw[i]; i += 1
                attrs[key] = val
            else:
                attrs[key] = ""

        return tag, attrs

    # ── tree construction ────────────────────────────────────────────────────

    def add_text(self, text):
        if text.isspace():
            return
        self.implicit_tags(None)
        parent = self.unfinished[-1]
        node   = Text(_resolve_entities(text), parent)
        parent.children.append(node)

    def add_tag(self, raw):
        tag, attrs = self.get_attributes(raw)
        if tag.startswith("!"):
            return                     # doctype / comments already skipped
        self.implicit_tags(tag)

        # Ex 4-2: auto-close <p> when new <p> arrives
        if tag == "p":
            self._maybe_close("p")
        # Ex 4-2: auto-close <li> at same nesting level
        elif tag == "li":
            self._maybe_close_li()

        if tag.startswith("/"):
            closing = tag[1:]
            if len(self.unfinished) == 1:
                return

            # Ex 4-6: mis-nested formatting — re-open displaced tags
            if (closing in FORMATTING_TAGS
                    and self.unfinished[-1].tag != closing):
                open_tags = [n.tag for n in self.unfinished]
                if closing in open_tags:
                    to_reopen = [
                        n.tag for n in self.unfinished[open_tags.index(closing)+1:]
                        if n.tag in FORMATTING_TAGS
                    ]
                    while self.unfinished[-1].tag != closing:
                        node = self.unfinished.pop()
                        self.unfinished[-1].children.append(node)
                    node = self.unfinished.pop()
                    self.unfinished[-1].children.append(node)
                    for rt in to_reopen:
                        self.add_tag(rt)
                    return

            node   = self.unfinished.pop()
            parent = self.unfinished[-1]
            parent.children.append(node)

        elif tag in self.SELF_CLOSING_TAGS:
            parent = self.unfinished[-1]
            node   = Element(tag, attrs, parent)
            parent.children.append(node)

        else:
            parent = self.unfinished[-1] if self.unfinished else None
            node   = Element(tag, attrs, parent)
            self.unfinished.append(node)

    # ── implicit tag insertion ───────────────────────────────────────────────

    def implicit_tags(self, tag):
        while True:
            open_tags = [n.tag for n in self.unfinished]
            if open_tags == [] and tag != "html":
                self.add_tag("html")
            elif open_tags == ["html"] and tag not in ["head", "body", "/html"]:
                if tag in self.HEAD_TAGS:
                    self.add_tag("head")
                else:
                    self.add_tag("body")
            elif open_tags == ["html", "head"] and \
                 tag not in ["/head"] + self.HEAD_TAGS:
                self.add_tag("/head")
            else:
                break

    def finish(self):
        if not self.unfinished:
            self.implicit_tags(None)
        while len(self.unfinished) > 1:
            node   = self.unfinished.pop()
            parent = self.unfinished[-1]
            parent.children.append(node)
        return self.unfinished.pop()

    # ── Ex 4-2 helpers ───────────────────────────────────────────────────────

    def _maybe_close(self, tag_name):
        open_tags = [n.tag for n in self.unfinished]
        if tag_name not in open_tags:
            return
        while self.unfinished and self.unfinished[-1].tag != tag_name:
            node = self.unfinished.pop()
            self.unfinished[-1].children.append(node)
        if self.unfinished and self.unfinished[-1].tag == tag_name:
            node = self.unfinished.pop()
            if self.unfinished:
                self.unfinished[-1].children.append(node)

    def _maybe_close_li(self):
        for tag in reversed([n.tag for n in self.unfinished]):
            if tag == "li":
                self._maybe_close("li"); return
            if tag in ("ul", "ol"):
                return   # don't cross a list boundary


# ── debug helper (Ch 4) ──────────────────────────────────────────────────────

def print_tree(node, indent=0):
    print(" " * indent, node)
    for child in node.children:
        print_tree(child, indent + 2)


# ── Ex 4-5: view-source syntax highlighting ───────────────────────────────────

def _esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def _highlight_source(body):
    """Wrap HTML source in <pre> with text content bolded."""
    out = "<pre>"
    i   = 0
    while i < len(body):
        if body[i:i+4] == "<!--":
            end   = body.find("-->", i + 4)
            chunk = body[i:end + 3] if end != -1 else body[i:]
            out  += _esc(chunk)
            i     = end + 3 if end != -1 else len(body)
        elif body[i] == "<":
            j    = body.find(">", i)
            tag  = body[i:j + 1] if j != -1 else body[i:]
            out += _esc(tag)
            i    = j + 1 if j != -1 else len(body)
        else:
            j     = body.find("<", i)
            text  = body[i:j] if j != -1 else body[i:]
            out  += "<b>" + _esc(text) + "</b>"
            i     = j if j != -1 else len(body)
    return out + "</pre>"


# ── Ch 5: draw commands ───────────────────────────────────────────────────────
# Separating what to draw from when/how to draw it lets us cull off-screen
# items and later add effects without touching the layout code.

class DrawText:
    def __init__(self, x, y, text, font):
        self.left   = x
        self.top    = y
        self.text   = text
        self.font   = font
        self.bottom = y + font.metrics("linespace")

    def execute(self, scroll, canvas):
        canvas.create_text(
            self.left, self.top - scroll,
            text=self.text, font=self.font,
            anchor="nw", fill="black",
        )


class DrawRect:
    def __init__(self, x1, y1, x2, y2, color):
        self.left   = x1
        self.top    = y1
        self.right  = x2
        self.bottom = y2
        self.color  = color

    def execute(self, scroll, canvas):
        canvas.create_rectangle(
            self.left,  self.top    - scroll,
            self.right, self.bottom - scroll,
            fill=self.color, width=0,
        )


# ── Ch 5: block layout elements ──────────────────────────────────────────────

BLOCK_ELEMENTS = [
    "html", "body", "article", "section", "nav", "aside",
    "h1", "h2", "h3", "h4", "h5", "h6", "hgroup", "header",
    "footer", "address", "p", "hr", "pre", "blockquote",
    "ol", "ul", "menu", "li", "dl", "dt", "dd", "figure",
    "figcaption", "main", "div", "table", "form", "fieldset",
    "legend", "details", "summary",
]


# ── Ch 5: layout tree ────────────────────────────────────────────────────────

class DocumentLayout:
    """Root of the layout tree; owns viewport geometry."""

    def __init__(self, node, width=WIDTH):
        self.node      = node
        self._vp_width = width
        self.parent    = None
        self.previous  = None
        self.children  = []

    def layout(self):
        self.x     = HSTEP
        self.y     = VSTEP
        self.width = self._vp_width - 2 * HSTEP
        child = BlockLayout(self.node, self, None)
        self.children = [child]
        child.layout()
        self.height = child.height

    def paint(self):
        return []


class BlockLayout:
    """
    Layout node for one HTML element or an anonymous group of siblings.

    Block mode  → one BlockLayout child per HTML-element child.
    Inline mode → runs the word/flush text-layout engine internally.
    """

    def __init__(self, node, parent, previous):
        self.node     = node      # Element | Text | list[node]
        self.parent   = parent
        self.previous = previous
        self.children = []
        self.display_list = []    # (abs_x, abs_y, word, font) – inline only
        self.x = self.y = self.width = self.height = None

    # ── layout mode ──────────────────────────────────────────────────────────

    def layout_mode(self):
        node = self.node
        if isinstance(node, (Text, list)):
            return "inline"
        if any(isinstance(c, Element) and c.tag in BLOCK_ELEMENTS
               for c in node.children):
            return "block"
        return "inline" if node.children else "block"

    # ── main layout pass ─────────────────────────────────────────────────────

    def layout(self):
        # width & x: top-down (parent knows first)
        self.x     = self.parent.x
        self.width = self.parent.width

        # Ex 5-3: indent <li> to leave room for bullet
        if isinstance(self.node, Element) and self.node.tag == "li":
            self.x     += 2 * HSTEP
            self.width -= 2 * HSTEP

        # y: sequential (previous sibling's bottom edge)
        self.y = (self.previous.y + self.previous.height
                  if self.previous else self.parent.y)

        mode = self.layout_mode()
        if mode == "block":
            previous = None
            for group in self._group_children():
                bl = BlockLayout(group, self, previous)
                self.children.append(bl)
                previous = bl
        else:
            self._init_inline()
            self._recurse(self.node)
            self.flush()

        for child in self.children:
            child.layout()

        # height: bottom-up (children must be done first)
        self.height = (sum(c.height for c in self.children)
                       if mode == "block" else self.cursor_y)

    # ── Ex 5-5: anonymous block boxes ────────────────────────────────────────

    def _group_children(self):
        """
        Group consecutive inline siblings into anonymous inline-block groups;
        each block-level child becomes its own group.
        Ex 5-6: <h6> merges with the immediately following sibling (run-in).
        """
        groups   = []
        inline_g = []
        kids     = list(self.node.children)
        i = 0
        while i < len(kids):
            child = kids[i]

            # Ex 5-2: drop <head> before any grouping so it never renders
            if isinstance(child, Element) and child.tag == "head":
                i += 1; continue

            # Ex 5-6: h6 run-in — merge heading with following sibling
            if (isinstance(child, Element) and child.tag == "h6"
                    and i + 1 < len(kids)):
                if inline_g:
                    groups.append(inline_g); inline_g = []
                groups.append([child, kids[i + 1]])
                i += 2
                continue

            if isinstance(child, Element) and child.tag in BLOCK_ELEMENTS:
                if inline_g:
                    groups.append(inline_g); inline_g = []
                groups.append(child)
            else:
                inline_g.append(child)
            i += 1

        if inline_g:
            groups.append(inline_g)
        return groups

    # ── inline layout machinery (Ch 3 + 4) ───────────────────────────────────

    def _init_inline(self):
        self.cursor_x = 0
        self.cursor_y = 0
        self.weight   = "normal"
        self.style    = "roman"
        self.size     = 12
        self.family   = None
        self.centered = False
        self.sup      = False
        self.abbr     = False
        self.pre      = False
        self.line     = []

    def _recurse(self, tree):
        if isinstance(tree, list):
            for node in tree: self._recurse(node)
        elif isinstance(tree, Text):
            if self.pre:
                self._pre_text(tree.text)
            else:
                for word in tree.text.split():
                    self.word(word)
        else:
            self.open_tag(tree.tag)
            for child in tree.children:
                self._recurse(child)
            self.close_tag(tree.tag)

    def open_tag(self, tag):
        if   tag == "b":     self.weight = "bold"
        elif tag == "i":     self.style  = "italic"
        elif tag == "small": self.size  -= 2
        elif tag == "big":   self.size  += 4
        elif tag == "br":    self.flush()
        elif tag == "h1":
            self.flush(); self.centered = True
            self.weight = "bold"; self.size = 18
        elif tag == "h6":
            self.flush(); self.weight = "bold"; self.size = 14
        elif tag == "sup":
            self.sup = True; self.size = max(4, self.size // 2)
        elif tag == "abbr":  self.abbr = True
        elif tag == "pre":
            self.flush(); self.pre = True; self.family = "Courier"

    def close_tag(self, tag):
        if   tag == "b":     self.weight = "normal"
        elif tag == "i":     self.style  = "roman"
        elif tag == "small": self.size  += 2
        elif tag == "big":   self.size  -= 4
        elif tag in ("p", "h2", "h3", "h4", "h5"):
            self.flush(); self.cursor_y += VSTEP
        elif tag == "h1":
            self.flush(); self.centered = False
            self.weight = "normal"; self.size = 12; self.cursor_y += VSTEP
        elif tag == "h6":
            self.flush(); self.weight = "normal"; self.size = 12
        elif tag == "sup":
            self.size *= 2; self.sup = False
        elif tag == "abbr":  self.abbr = False
        elif tag == "pre":
            self.flush(); self.pre = False; self.family = None

    def word(self, word):
        font = get_font(self.size, self.weight, self.style, self.family)
        SHY  = "\N{soft hyphen}"
        if self.abbr:
            self._abbr_word(word); return
        if SHY in word:
            self._shy_word(word, font); return
        w = font.measure(word)
        if self.cursor_x + w > self.width:
            self.flush()
        self.line.append((self.cursor_x, word, font, self.sup))
        self.cursor_x += w + font.measure(" ")

    def flush(self):
        if not self.line: return
        metrics  = [f.metrics() for _, _, f, _ in self.line]
        max_asc  = max(m["ascent"]  for m in metrics)
        max_desc = max(m["descent"] for m in metrics)
        baseline = self.cursor_y + 1.25 * max_asc

        if self.centered:
            max_x      = max(cx + f.measure(w) for cx, w, f, _ in self.line)
            center_off = (self.width - max_x) / 2
        else:
            center_off = 0

        for cx, word, font, is_sup in self.line:
            y_off = (baseline - max_asc) if is_sup else (baseline - font.metrics("ascent"))
            self.display_list.append(
                (self.x + cx + center_off, self.y + y_off, word, font)
            )
        self.cursor_y = baseline + 1.25 * max_desc
        self.cursor_x = 0
        self.line = []

    def _shy_word(self, word, font):
        SHY   = "\N{soft hyphen}"
        clean = word.replace(SHY, "")
        if self.cursor_x + font.measure(clean) <= self.width:
            self.line.append((self.cursor_x, clean, font, self.sup))
            self.cursor_x += font.measure(clean) + font.measure(" ")
            return
        parts = word.split(SHY)
        for i in range(len(parts) - 1, 0, -1):
            prefix = "".join(parts[:i]) + "-"
            if self.cursor_x + font.measure(prefix) <= self.width:
                self.line.append((self.cursor_x, prefix, font, self.sup))
                self.cursor_x += font.measure(prefix) + font.measure(" ")
                self.flush(); self.word(SHY.join(parts[i:])); return
        self.flush(); self.word(word)

    def _abbr_word(self, word):
        nf = get_font(self.size, self.weight, self.style, self.family)
        for c in word:
            if c.islower():
                f, ch = get_font(max(4, self.size-4), "bold", self.style, self.family), c.upper()
            else:
                f, ch = nf, c
            w = f.measure(ch)
            if self.cursor_x + w > self.width: self.flush()
            self.line.append((self.cursor_x, ch, f, False))
            self.cursor_x += w
        self.cursor_x += nf.measure(" ")

    def _pre_text(self, text):
        font = get_font(self.size, self.weight, self.style, self.family)
        for c in text:
            if c == "\n":
                had = bool(self.line); self.flush()
                if not had: self.cursor_y += font.metrics("linespace") * 1.25
            else:
                w = font.measure(c)
                if self.cursor_x + w > self.width: self.flush()
                self.line.append((self.cursor_x, c, font, False))
                self.cursor_x += w

    # ── paint phase ──────────────────────────────────────────────────────────

    def paint(self):
        cmds = []
        if isinstance(self.node, Element):
            tag   = self.node.tag
            attrs = self.node.attributes

            # <pre>: gray background
            if tag == "pre":
                cmds.append(DrawRect(self.x, self.y,
                                     self.x + self.width, self.y + self.height,
                                     "#e0e0e0"))

            # Ex 5-1: nav.links — light gray bar
            if tag == "nav" and attrs.get("class") == "links":
                cmds.append(DrawRect(self.x, self.y,
                                     self.x + self.width, self.y + self.height,
                                     "#ebebeb"))

            # Ex 5-3: bullet square for <li>
            if tag == "li":
                bx = self.x - HSTEP - 2
                by = self.y + VSTEP // 2 - 3
                cmds.append(DrawRect(bx, by, bx + 6, by + 6, "black"))

            # Ex 5-4: <nav id="toc"> — gray bg + "Contents" heading
            if tag == "nav" and attrs.get("id") == "toc":
                cmds.append(DrawRect(self.x, self.y,
                                     self.x + self.width, self.y + self.height,
                                     "#f4f4f4"))
                hf = get_font(13, "bold", "roman")
                cmds.append(DrawText(self.x, self.y, "Contents", hf))

        # Emit text commands for inline blocks
        if self.layout_mode() == "inline":
            for x, y, word, font in self.display_list:
                cmds.append(DrawText(x, y, word, font))

        return cmds


# ── Ch 5: paint traversal ─────────────────────────────────────────────────────

def paint_tree(layout_obj, display_list):
    display_list.extend(layout_obj.paint())
    for child in layout_obj.children:
        paint_tree(child, display_list)


# ── Browser class ────────────────────────────────────────────────────────────

def _is_emoji(c):
    cp = ord(c)
    return (0x1F300 <= cp <= 0x1FAFF or
            0x2600  <= cp <= 0x26FF  or
            0x2700  <= cp <= 0x27BF)


class Browser:
    def __init__(self, rtl=False):
        self.rtl      = rtl
        self.scroll   = 0
        self.width    = WIDTH
        self.height   = HEIGHT
        self.nodes    = None
        self.document = None
        self.display_list  = []
        self._emoji_cache  = {}

        self.window = tkinter.Tk()
        self.window.title("Mini Browser")
        self.canvas = tkinter.Canvas(
            self.window, width=WIDTH, height=HEIGHT, bg="white"
        )
        self.canvas.pack(fill="both", expand=True)

        self.window.bind("<Down>",       self.scrolldown)
        self.window.bind("<Up>",         self.scrollup)
        self.window.bind("<MouseWheel>", self.on_mousewheel)
        self.canvas.bind("<Configure>",  self.on_resize)

    # ── loading ──────────────────────────────────────────────────────────────

    def load(self, url):
        try:
            body = url.request()
        except Exception as e:
            print("Load error:", e); body = ""

        if url.scheme == "view-source":        # Ex 4-5
            body = _highlight_source(body)

        self.nodes = HTMLParser(body).parse()
        self._do_layout()
        self.draw()

    def _do_layout(self):
        self.document = DocumentLayout(self.nodes, self.width)
        self.document.layout()
        self.display_list = []
        paint_tree(self.document, self.display_list)

    # ── drawing ──────────────────────────────────────────────────────────────

    def draw(self):
        self.canvas.delete("all")
        for cmd in self.display_list:
            if cmd.top    > self.scroll + self.height: continue
            if cmd.bottom < self.scroll:               continue
            cmd.execute(self.scroll, self.canvas)
        self._draw_scrollbar()

    def _draw_scrollbar(self):
        if not self.document: return
        max_y = self.document.height + 2 * VSTEP
        if max_y <= self.height: return
        frac      = self.height / max_y
        thumb_h   = max(10, int(self.height * frac))
        thumb_top = int(self.height * self.scroll / max_y)
        self.canvas.create_rectangle(
            self.width - 8, thumb_top,
            self.width,     thumb_top + thumb_h,
            fill="blue", outline="",
        )

    # ── scrolling ────────────────────────────────────────────────────────────

    def _max_scroll(self):
        if not self.document: return 0
        return max(0, self.document.height + 2 * VSTEP - self.height)

    def scrolldown(self, e):
        self.scroll = min(self.scroll + SCROLL_STEP, self._max_scroll())
        self.draw()

    def scrollup(self, e):
        self.scroll = max(0, self.scroll - SCROLL_STEP)
        self.draw()

    def on_mousewheel(self, e):
        delta = (-e.delta * SCROLL_STEP // 3 if platform.system() == "Darwin"
                 else int(-e.delta / 120 * SCROLL_STEP))
        self.scroll = max(0, min(self.scroll + delta, self._max_scroll()))
        self.draw()

    # ── resize (Ex 2-3) ──────────────────────────────────────────────────────

    def on_resize(self, e):
        self.width  = e.width
        self.height = e.height
        if self.nodes:
            self._do_layout()
        self.draw()

    # ── emoji (Ex 2-5) ───────────────────────────────────────────────────────

    def _emoji_image(self, c):
        if c in self._emoji_cache: return self._emoji_cache[c]
        path = os.path.join(EMOJI_DIR, "{:04x}.png".format(ord(c)))
        img  = None
        if os.path.exists(path):
            try: img = tkinter.PhotoImage(file=path)
            except Exception: pass
        self._emoji_cache[c] = img
        return img


# ── entry point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    rtl  = "--rtl" in sys.argv
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    raw  = args[0] if args else DEFAULT_URL
    try:
        url = URL(raw)
    except Exception:
        url = URL("about:blank")
    b = Browser(rtl=rtl)
    b.load(url)
    tkinter.mainloop()
