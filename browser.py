import socket
import ssl
import gzip
import time
import os
import math
import base64
import platform
import urllib.parse
import tkinter
import tkinter.font
import skia                 # Ch 11: graphics (rasterizes to a bitmap)

try:
    import dukpy            # Ch 9: JavaScript engine (Duktape binding)
except ImportError:
    dukpy = None

# ── Ch 10: global cookie jar — maps host → (cookie_string, params dict) ───────
COOKIE_JAR = {}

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

        # Ex 7-5: split off the #fragment so it never reaches the server
        self.fragment = ""
        if "#" in self.path:
            self.path, self.fragment = self.path.split("#", 1)

        if ":" in self.host:
            self.host, port = self.host.split(":", 1)
            self.port = int(port)
        elif self.scheme == "http":
            self.port = 80
        elif self.scheme == "https":
            self.port = 443

    def origin(self):
        """Ch 10: scheme://host:port — the same-origin key."""
        return "{}://{}:{}".format(self.scheme, self.host, self.port)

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

    def resolve(self, url):
        """Ch 6: resolve a potentially-relative URL against this one."""
        if url.startswith("#"):
            # Ex 7-5: fragment-only — same page, different anchor
            return URL(str(self) + url)
        if "://" in url or url.startswith("data:") or url.startswith("about:"):
            return URL(url)

        # file:// has no host/port — resolve purely on the path
        if self.scheme == "file":
            base = self.path if url.startswith("/") else \
                   self.path.rsplit("/", 1)[0] + "/" + url
            parts = []
            for seg in base.split("/"):
                if seg == "..":
                    if parts: parts.pop()
                elif seg and seg != ".":
                    parts.append(seg)
            return URL("file:///" + "/".join(parts))

        if url.startswith("//"):
            return URL(self.scheme + ":" + url)
        if url.startswith("/"):
            return URL(self.scheme + "://" + self.host +
                       ":" + str(self.port) + url)
        # Relative path: resolve against current directory
        dir_path = self.path.rsplit("/", 1)[0]
        parts = []
        for seg in (dir_path + "/" + url).split("/"):
            if seg == "..":
                if parts: parts.pop()
            elif seg and seg != ".":
                parts.append(seg)
        return URL(self.scheme + "://" + self.host +
                   ":" + str(self.port) + "/" + "/".join(parts))

    def _new_connection(self):
        s = socket.socket(
            family=socket.AF_INET,
            type=socket.SOCK_STREAM,
            proto=socket.IPPROTO_TCP,
        )
        s.connect((self.host, self.port))
        if self.scheme == "https":
            ctx = ssl.create_default_context()
            # Ex 10-2: certificate errors propagate as ssl.SSLCertVerificationError
            s = ctx.wrap_socket(s, server_hostname=self.host)
        return s, s.makefile("rb")

    def _send_request(self, s, referrer=None, payload=None, referrer_policy=None):
        method = "POST" if payload is not None else "GET"
        req  = "{} {} HTTP/1.1\r\n".format(method, self.path)
        req += "Host: {}\r\n".format(self.host)
        req += "Connection: keep-alive\r\n"
        req += "User-Agent: mini-browser/1.0\r\n"
        req += "Accept-Encoding: gzip\r\n"

        # Ch 10: attach cookies, honouring SameSite=Lax
        if self.host in COOKIE_JAR:
            cookie, params = COOKIE_JAR[self.host]
            allow = True
            if referrer and params.get("samesite", "none") == "lax":
                if method != "GET":
                    allow = (self.host == referrer.host)
            if allow:
                req += "Cookie: {}\r\n".format(cookie)

        # Ex 10-6: Referer header, subject to Referrer-Policy
        if referrer is not None:
            send_ref = True
            if referrer_policy == "no-referrer":
                send_ref = False
            elif referrer_policy == "same-origin":
                send_ref = (referrer.origin() == self.origin())
            if send_ref:
                req += "Referer: {}\r\n".format(referrer.origin() + referrer.path)

        if payload is not None:
            length = len(payload.encode("utf8"))
            req += "Content-Length: {}\r\n".format(length)

        req += "\r\n"
        if payload is not None:
            req += payload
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

    def request(self, referrer=None, payload=None,
                referrer_policy=None, redirect_count=0):
        """Returns (headers_dict, body_str). referrer is a URL or None."""
        if redirect_count > 5:
            raise Exception("Too many redirects")

        if self.scheme == "about":
            return {}, ""

        if self.scheme == "data":
            content = self.path.split(",", 1)[1] if "," in self.path else self.path
            return {}, content

        if self.scheme == "file":
            with open(self.path, "r", encoding="utf8") as fh:
                return {}, fh.read()

        if self.scheme == "view-source":
            return self.inner.request(referrer)

        is_get = payload is None

        # Only GETs are cacheable
        url_str = str(self)
        if is_get and url_str in HTTP_CACHE:
            expire_time, cached_h, cached = HTTP_CACHE[url_str]
            if time.time() < expire_time:
                return cached_h, cached

        cache_key = (self.scheme, self.host, self.port)
        try:
            if cache_key in SOCKET_CACHE:
                s, f = SOCKET_CACHE[cache_key]
            else:
                s, f = self._new_connection()
            self._send_request(s, referrer, payload, referrer_policy)
            statusline = f.readline().decode("utf8", errors="replace")
            if not statusline:
                raise OSError("server closed the connection")
        except OSError:
            SOCKET_CACHE.pop(cache_key, None)
            s, f = self._new_connection()
            self._send_request(s, referrer, payload, referrer_policy)
            statusline = f.readline().decode("utf8", errors="replace")

        _, status, _ = statusline.split(" ", 2)
        status = int(status)

        headers = {}
        while True:
            line = f.readline().decode("utf8", errors="replace")
            if line == "\r\n" or line == "":
                break
            header, value = line.split(":", 1)
            headers[header.casefold()] = value.strip()

        # Ch 10: store cookies from Set-Cookie
        if "set-cookie" in headers:
            self._store_cookie(headers["set-cookie"])

        if 300 <= status < 400 and "location" in headers:
            self._read_body(f, headers)
            location = headers["location"]
            if location.startswith("/"):
                location = "{}://{}{}".format(self.scheme, self.host, location)
            return URL(location).request(referrer, None,
                                         referrer_policy, redirect_count + 1)

        body_bytes, reusable = self._read_body(f, headers)
        if reusable:
            SOCKET_CACHE[cache_key] = (s, f)
        else:
            s.close()
            SOCKET_CACHE.pop(cache_key, None)

        if headers.get("content-encoding") == "gzip":
            body_bytes = gzip.decompress(body_bytes)
        content = body_bytes.decode("utf8", errors="replace")

        if is_get and status == 200:
            cc = headers.get("cache-control", "")
            if "no-store" not in cc:
                for part in cc.split(","):
                    part = part.strip()
                    if part.startswith("max-age="):
                        try:
                            HTTP_CACHE[url_str] = (
                                time.time() + int(part[8:]), headers, content)
                        except ValueError:
                            pass
                        break

        return headers, content

    def _store_cookie(self, raw):
        """Ch 10: parse a Set-Cookie header value into COOKIE_JAR."""
        params = {}
        cookie = raw
        if ";" in raw:
            cookie, rest = raw.split(";", 1)
            for part in rest.split(";"):
                if "=" in part:
                    k, v = part.split("=", 1)
                    params[k.strip().casefold()] = v.strip().casefold()
                else:
                    params[part.strip().casefold()] = "true"
        COOKIE_JAR[self.host] = (cookie.strip(), params)


# ── Chapters 2-5: graphics, text layout, HTML tree, block layout ─────────────

WIDTH, HEIGHT = 800, 600
HSTEP, VSTEP = 13, 18
SCROLL_STEP  = 100
INPUT_WIDTH_PX = 200          # Ch 8: fixed width for <input>/<button>

_HERE       = os.path.dirname(os.path.abspath(__file__))
EMOJI_DIR   = os.path.join(_HERE, "emoji")
DEFAULT_URL = "file://{}/test.html".format(_HERE)


def _input_text(node):
    """Ch 8: visible text for an <input>/<button>."""
    if node.tag == "input":
        value = node.attributes.get("value", "")
        # Ex 10-1: password inputs render as asterisks
        if node.attributes.get("type") == "password":
            return "*" * len(value)
        return value
    # button: use its single text child if present
    if (len(node.children) == 1 and isinstance(node.children[0], Text)):
        return node.children[0].text
    # Ex 8-8: rich buttons — concatenate descendant text
    return "".join(c.text for c in tree_to_list(node, [])
                   if isinstance(c, Text)) if node.children else ""

# ── fonts (Ch 3 API, Ch 11 Skia backend) ─────────────────────────────────────
# A thin wrapper that keeps the tkinter-style .measure()/.metrics() API the
# layout code already uses, but is backed by a Skia font for rasterization.

class Font:
    def __init__(self, skia_font):
        self.skia_font = skia_font
        m = skia_font.getMetrics()
        self._ascent  = -m.fAscent     # Skia ascent is negative (above baseline)
        self._descent = m.fDescent

    def measure(self, text):
        return self.skia_font.measureText(text)

    def metrics(self, which=None):
        d = {"ascent": self._ascent,
             "descent": self._descent,
             "linespace": self._ascent + self._descent}
        return d[which] if which else d


FONTS = {}

def get_font(size, weight, style, family=None):
    key = (size, weight, style, family)
    if key not in FONTS:
        skia_weight = (skia.FontStyle.kBold_Weight if weight == "bold"
                       else skia.FontStyle.kNormal_Weight)
        skia_slant  = (skia.FontStyle.kItalic_Slant if style == "italic"
                       else skia.FontStyle.kUpright_Slant)
        style_info  = skia.FontStyle(skia_weight,
                                     skia.FontStyle.kNormal_Width, skia_slant)
        # family or a sensible default; Courier for monospace requests
        face_name = family if family else "Arial"
        typeface  = skia.Typeface(face_name, style_info)
        FONTS[key] = Font(skia.Font(typeface, size))
    return FONTS[key]


# ── Ch 11: color parsing (CSS color → skia color) ────────────────────────────

NAMED_COLORS = {
    "black": "#000000", "white": "#ffffff", "red": "#ff0000",
    "green": "#008000", "blue": "#0000ff", "gray": "#808080",
    "grey": "#808080", "lightgray": "#d3d3d3", "lightgrey": "#d3d3d3",
    "lightblue": "#add8e6", "orange": "#ffa500", "yellow": "#ffff00",
    "navy": "#000080", "purple": "#800080", "magenta": "#ff00ff",
    "darkorange": "#ff8c00", "transparent": "#00000000",
}

def parse_color(color):
    if not color:
        return skia.ColorBLACK
    if color in NAMED_COLORS:
        color = NAMED_COLORS[color]
    if color.startswith("#") and len(color) == 7:
        r = int(color[1:3], 16); g = int(color[3:5], 16); b = int(color[5:7], 16)
        return skia.Color(r, g, b)
    if color.startswith("#") and len(color) == 9:
        r = int(color[1:3], 16); g = int(color[3:5], 16)
        b = int(color[5:7], 16); a = int(color[7:9], 16)
        return skia.Color(r, g, b, a)
    return skia.ColorBLACK


# ── HTML tree nodes (Ch 4) ───────────────────────────────────────────────────

class Text:
    def __init__(self, text, parent):
        self.text       = text
        self.children   = []
        self.parent     = parent
        self.is_focused = False   # Ch 8: text never focuses, but uniform API

    def __repr__(self):
        return repr(self.text)


class Element:
    def __init__(self, tag, attributes, parent):
        self.tag        = tag
        self.attributes = attributes
        self.children   = []
        self.parent     = parent
        self.is_focused = False   # Ch 8: focus state for form inputs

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


# ── Ch 6: CSS engine ─────────────────────────────────────────────────────────

INHERITED_PROPERTIES = {
    "font-size":   "16px",
    "font-style":  "normal",
    "font-weight": "normal",
    "color":       "black",
}

VISITED_URLS = set()   # Ex 7-7


def tree_to_list(tree, lst):
    lst.append(tree)
    for child in tree.children:
        tree_to_list(child, lst)
    return lst


class CSSParser:
    def __init__(self, s):
        self.s = s
        self.i = 0

    # ── primitives ────────────────────────────────────────────────────────

    def whitespace(self):
        # Also skip /* ... */ comments
        while self.i < len(self.s):
            if self.s[self.i].isspace():
                self.i += 1
            elif self.s[self.i:self.i+2] == "/*":
                end = self.s.find("*/", self.i + 2)
                self.i = end + 2 if end != -1 else len(self.s)
            else:
                break

    def word(self):
        start = self.i
        while self.i < len(self.s) and (self.s[self.i].isalnum()
                                         or self.s[self.i] in "#-.%_"):
            self.i += 1
        if self.i == start:
            raise SyntaxError("word expected at {}".format(self.i))
        return self.s[start:self.i]

    def literal(self, lit):
        if self.i >= len(self.s) or self.s[self.i] != lit:
            raise SyntaxError("expected {!r}".format(lit))
        self.i += 1

    def ignore_until(self, chars):
        while self.i < len(self.s):
            if self.s[self.i] in chars:
                return self.s[self.i]
            self.i += 1
        return None

    # ── declarations ─────────────────────────────────────────────────────

    def pair(self):
        prop = self.word()
        self.whitespace()
        self.literal(":")
        self.whitespace()
        start = self.i
        while self.i < len(self.s) and self.s[self.i] not in (";", "}"):
            self.i += 1
        val = self.s[start:self.i].strip()
        important = val.endswith("!important")   # Ex 6-9
        if important:
            val = val[:-len("!important")].strip()
        return prop.casefold(), val, important

    def body(self):
        pairs, imp = {}, {}
        while self.i < len(self.s) and self.s[self.i] != "}":
            try:
                prop, val, is_imp = self.pair()
                (imp if is_imp else pairs)[prop] = val
                self.whitespace()
                if self.i < len(self.s) and self.s[self.i] == ";":
                    self.i += 1
                self.whitespace()
            except Exception:
                why = self.ignore_until([";", "}"])
                if why == ";":
                    self.i += 1; self.whitespace()
                else:
                    break
        return pairs, imp

    # ── selectors ─────────────────────────────────────────────────────────

    def _sel_word(self):
        """A selector token: alnum/-/_/* but NOT '.' or '#' (which split parts)."""
        start = self.i
        while self.i < len(self.s) and (self.s[self.i].isalnum()
                                         or self.s[self.i] in "-_*"):
            self.i += 1
        if self.i == start:
            raise SyntaxError("selector token expected at {}".format(self.i))
        return self.s[start:self.i]

    def _simple_selector(self):
        """One tag/class/id token, or a sequence like tag.class#id (Ex 6-8)."""
        parts = []
        while self.i < len(self.s) and self.s[self.i] not in (" ", ",", "{"):
            if self.s[self.i] == ".":
                self.i += 1
                parts.append(ClassSelector(self._sel_word()))   # Ex 6-3
            elif self.s[self.i] == "#":
                self.i += 1
                parts.append(IdSelector(self._sel_word()))      # id selector
            else:
                parts.append(TagSelector(self._sel_word().casefold()))
        if not parts:
            raise SyntaxError("selector expected")
        return parts[0] if len(parts) == 1 else SelectorSequence(parts)

    def selector(self):
        out = self._simple_selector()
        self.whitespace()
        while self.i < len(self.s) and self.s[self.i] not in ("{", ","):
            out = DescendantSelector(out, self._simple_selector())
            self.whitespace()
        return out

    def selector_list(self):
        """Comma-separated selectors share one declaration block."""
        sels = [self.selector()]
        while self.i < len(self.s) and self.s[self.i] == ",":
            self.i += 1; self.whitespace()
            sels.append(self.selector())
        return sels

    def parse(self):
        rules = []
        self.whitespace()
        while self.i < len(self.s):
            try:
                sels = self.selector_list()
                self.literal("{"); self.whitespace()
                pairs, imp = self.body()
                self.literal("}"); self.whitespace()
                for sel in sels:
                    if pairs: rules.append((sel, pairs))
                    if imp:   rules.append((_ImportantSelector(sel), imp))  # Ex 6-9
            except Exception:
                why = self.ignore_until(["}"])
                if why == "}":
                    self.i += 1; self.whitespace()
                else:
                    break
        return rules


# ── selector classes ──────────────────────────────────────────────────────────

class TagSelector:
    def __init__(self, tag):
        self.tag      = tag
        self.priority = 1

    def matches(self, node):
        return isinstance(node, Element) and self.tag == node.tag


class ClassSelector:
    """Ex 6-3: .classname selector, priority 10."""
    def __init__(self, cls):
        self.cls      = cls
        self.priority = 10

    def matches(self, node):
        return (isinstance(node, Element)
                and self.cls in node.attributes.get("class", "").split())


class IdSelector:
    """#id selector, priority 100."""
    def __init__(self, id_):
        self.id_      = id_
        self.priority = 100

    def matches(self, node):
        return (isinstance(node, Element)
                and node.attributes.get("id") == self.id_)


class SelectorSequence:
    """Ex 6-8: tag.class (all parts must match simultaneously)."""
    def __init__(self, parts):
        self.parts    = parts
        self.priority = sum(p.priority for p in parts)

    def matches(self, node):
        return all(p.matches(node) for p in self.parts)


class DescendantSelector:
    def __init__(self, ancestor, descendant):
        self.ancestor   = ancestor
        self.descendant = descendant
        self.priority   = ancestor.priority + descendant.priority

    def matches(self, node):
        if not self.descendant.matches(node): return False
        parent = node.parent
        while parent:
            if self.ancestor.matches(parent): return True
            parent = parent.parent
        return False


class _ImportantSelector:
    """Ex 6-9: wraps any selector with +10000 priority."""
    def __init__(self, inner):
        self.inner    = inner
        self.priority = inner.priority + 10000

    def matches(self, node): return self.inner.matches(node)


def cascade_priority(rule): return rule[0].priority


# ── Ex 6-5: font shorthand ────────────────────────────────────────────────────

def _expand_font(value):
    """'italic bold 120% Times' → individual font-* properties."""
    props = {}
    for tok in value.split():
        if tok in ("italic", "oblique"):
            props["font-style"] = tok
        elif tok in ("bold", "bolder", "lighter") or tok.isdigit():
            props["font-weight"] = tok
        elif tok.endswith("%") or tok.endswith("px") or tok.endswith("em"):
            props["font-size"] = tok
        else:
            props["font-family"] = tok
    return props


# ── style application ─────────────────────────────────────────────────────────

def style(node, rules):
    node.style = {}

    # Inherited properties: take from parent or use default
    for prop, default in INHERITED_PROPERTIES.items():
        node.style[prop] = (node.parent.style[prop] if node.parent else default)

    # Apply matching CSS rules in cascade order
    for selector, body in rules:
        if not selector.matches(node): continue
        for prop, val in body.items():
            if prop == "font":                    # Ex 6-5: font shorthand
                node.style.update(_expand_font(val))
            else:
                node.style[prop] = val

    # Inline style= attribute (highest priority short of !important)
    if isinstance(node, Element) and "style" in node.attributes:
        try:
            pairs, imp = CSSParser(node.attributes["style"]).body()
            for p, v in {**pairs, **imp}.items():
                node.style[p] = v
        except Exception:
            pass

    # Resolve %-based font sizes
    if node.style["font-size"].endswith("%"):
        parent_px = float(
            (node.parent.style["font-size"]
             if node.parent else INHERITED_PROPERTIES["font-size"])[:-2]
        )
        node.style["font-size"] = "{:.1f}px".format(
            float(node.style["font-size"][:-1]) / 100 * parent_px
        )

    # Ex 7-7: visited <a> elements render purple
    if (isinstance(node, Element) and node.tag == "a"
            and node.attributes.get("href", "") in VISITED_URLS):
        node.style["color"] = "purple"

    for child in node.children:
        style(child, rules)


# ── Ch 5 + 6 + 7: draw commands ──────────────────────────────────────────────

class Rect:
    """Ch 7: axis-aligned rectangle used for UI hit-testing."""
    def __init__(self, left, top, right, bottom):
        self.left   = left
        self.top    = top
        self.right  = right
        self.bottom = bottom

    def contains(self, x, y):
        return self.left <= x < self.right and self.top <= y < self.bottom


# Each command exposes scalar top/bottom/left/right (for culling & hit-testing)
# plus a skia.Rect `.rect` (for Blend bounds) and execute(canvas) to rasterize.

class DrawText:
    def __init__(self, x, y, text, font, color="black"):
        self.left  = x
        self.top   = y
        self.text  = text
        self.font  = font
        self.color = color
        self.right  = x + font.measure(text)
        self.bottom = y + font.metrics("linespace")
        self.rect   = skia.Rect.MakeLTRB(self.left, self.top,
                                         self.right, self.bottom)

    def execute(self, canvas):
        paint = skia.Paint(AntiAlias=True, Color=parse_color(self.color))
        baseline = self.top + self.font.metrics("ascent")
        canvas.drawString(self.text, float(self.left), float(baseline),
                          self.font.skia_font, paint)


class DrawRect:
    def __init__(self, x1, y1, x2, y2, color):
        self.left, self.top, self.right, self.bottom = x1, y1, x2, y2
        self.color = color
        self.rect  = skia.Rect.MakeLTRB(x1, y1, x2, y2)

    def execute(self, canvas):
        canvas.drawRect(self.rect, skia.Paint(Color=parse_color(self.color)))


class DrawRRect:
    """Ch 11: rounded rectangle (border-radius, clipping masks)."""
    def __init__(self, x1, y1, x2, y2, radius, color):
        self.left, self.top, self.right, self.bottom = x1, y1, x2, y2
        self.color = color
        self.rect  = skia.Rect.MakeLTRB(x1, y1, x2, y2)
        self.rrect = skia.RRect.MakeRectXY(self.rect, radius, radius)

    def execute(self, canvas):
        canvas.drawRRect(self.rrect, skia.Paint(Color=parse_color(self.color)))


class DrawOutline:
    """Ch 7: hollow rectangle (border)."""
    def __init__(self, rect, color, thickness=1):
        self.left, self.top  = rect.left, rect.top
        self.right, self.bottom = rect.right, rect.bottom
        self.color, self.thickness = color, thickness
        self.rect = skia.Rect.MakeLTRB(rect.left, rect.top,
                                       rect.right, rect.bottom)

    def execute(self, canvas):
        canvas.drawRect(self.rect, skia.Paint(
            Color=parse_color(self.color), StrokeWidth=self.thickness,
            Style=skia.Paint.kStroke_Style))


class DrawLine:
    """Ch 7: a single line segment."""
    def __init__(self, x1, y1, x2, y2, color, thickness=1):
        self.left, self.top  = min(x1, x2), min(y1, y2)
        self.right, self.bottom = max(x1, x2), max(y1, y2)
        self.x1, self.y1, self.x2, self.y2 = x1, y1, x2, y2
        self.color, self.thickness = color, thickness
        self.rect = skia.Rect.MakeLTRB(self.left, self.top,
                                       self.right, self.bottom)

    def execute(self, canvas):
        path = skia.Path().moveTo(self.x1, self.y1).lineTo(self.x2, self.y2)
        canvas.drawPath(path, skia.Paint(
            Color=parse_color(self.color), StrokeWidth=self.thickness,
            Style=skia.Paint.kStroke_Style))


# ── Ch 11: visual-effect container commands ──────────────────────────────────

def parse_blend_mode(name):
    return {
        "multiply":       skia.BlendMode.kMultiply,
        "difference":     skia.BlendMode.kDifference,
        "destination-in": skia.BlendMode.kDstIn,
        "source-over":    skia.BlendMode.kSrcOver,
    }.get(name, skia.BlendMode.kSrcOver)


class Blend:
    """opacity + mix-blend-mode applied to a group of child commands."""
    def __init__(self, opacity, blend_mode, children):
        self.opacity     = opacity
        self.blend_mode  = blend_mode
        self.children    = children
        self.should_save = bool(blend_mode) or opacity < 1
        self.rect = skia.Rect.MakeEmpty()
        for cmd in children:
            self.rect.join(cmd.rect)
        self.top, self.left   = self.rect.top(),   self.rect.left()
        self.bottom, self.right = self.rect.bottom(), self.rect.right()

    def execute(self, canvas):
        paint = skia.Paint(Alphaf=self.opacity,
                           BlendMode=parse_blend_mode(self.blend_mode))
        if self.should_save:
            canvas.saveLayer(None, paint)
        for cmd in self.children:
            cmd.execute(canvas)
        if self.should_save:
            canvas.restore()


# ── Ch 5 + 6: layout tree ─────────────────────────────────────────────────────

BLOCK_ELEMENTS = [
    "html", "body", "article", "section", "nav", "aside",
    "h1", "h2", "h3", "h4", "h5", "h6", "hgroup", "header",
    "footer", "address", "p", "hr", "pre", "blockquote",
    "ol", "ul", "menu", "li", "dl", "dt", "dd", "figure",
    "figcaption", "main", "div", "table", "form", "fieldset",
    "legend", "details", "summary",
]


class DocumentLayout:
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
    Layout for one HTML element or an anonymous sibling group.
    Block mode  → one BlockLayout child per HTML-element child.
    Inline mode → runs word/flush text engine; display_list stores (x,y,word,font,color,node).
    """

    def __init__(self, node, parent, previous):
        self.node     = node
        self.parent   = parent
        self.previous = previous
        self.children = []
        self.display_list = []   # (x, y, word, font, color, node) — inline only
        self.x = self.y = self.width = self.height = None

    # ── layout mode ──────────────────────────────────────────────────────────

    def layout_mode(self):
        if isinstance(self.node, (Text, list)): return "inline"
        # Ex 6-4: CSS display property takes precedence
        if hasattr(self.node, "style"):
            d = self.node.style.get("display")
            if d == "block":  return "block"
            if d == "inline": return "inline"
        # Fallback: block if any child is a block element
        if any(isinstance(c, Element) and c.tag in BLOCK_ELEMENTS
               for c in self.node.children):
            return "block"
        return "inline" if self.node.children else "block"

    # ── main layout pass ─────────────────────────────────────────────────────

    def layout(self):
        self.x     = self.parent.x
        self.width = self.parent.width

        # Ex 5-3: indent list items
        if isinstance(self.node, Element) and self.node.tag == "li":
            self.x     += 2 * HSTEP
            self.width -= 2 * HSTEP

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

        self.height = (sum(c.height for c in self.children)
                       if mode == "block" else self.cursor_y)

    # ── Ex 5-5 / 5-6: child grouping ─────────────────────────────────────────

    def _group_children(self):
        groups, inline_g = [], []
        kids = list(self.node.children)
        i = 0
        while i < len(kids):
            child = kids[i]
            if isinstance(child, Element) and child.tag == "head":
                i += 1; continue
            if isinstance(child, Element) and child.tag == "h6" and i + 1 < len(kids):
                if inline_g: groups.append(inline_g); inline_g = []
                groups.append([child, kids[i + 1]]); i += 2; continue
            # Ex 6-4: check CSS display; fallback to BLOCK_ELEMENTS
            is_block = False
            if isinstance(child, Element):
                if hasattr(child, "style"):
                    is_block = child.style.get("display") == "block"
                if not is_block:
                    is_block = child.tag in BLOCK_ELEMENTS
            if is_block:
                if inline_g: groups.append(inline_g); inline_g = []
                groups.append(child)
            else:
                inline_g.append(child)
            i += 1
        if inline_g: groups.append(inline_g)
        return groups

    # ── inline layout: font helpers ───────────────────────────────────────────

    def _node_size(self, node):
        if hasattr(node, "style"):
            s = node.style.get("font-size", "16px")
            if s.endswith("px"): return max(1, int(float(s[:-2]) * .75))
        return self.size

    def _node_font(self, node):
        if hasattr(node, "style"):
            wt  = node.style.get("font-weight", "normal")
            sl  = node.style.get("font-style",  "normal")
            if sl == "normal": sl = "roman"
            fam = node.style.get("font-family") or None
            return get_font(self._node_size(node), wt, sl, fam)
        return get_font(self.size, self.weight, self.style, self.family)

    def _node_color(self, node):
        return (node.style.get("color", "black")
                if hasattr(node, "style") else "black")

    # ── inline layout machinery ───────────────────────────────────────────────

    def _init_inline(self):
        self.cursor_x = 0
        self.cursor_y = 0
        self.weight   = "normal"   # fallback font state (when CSS unavailable)
        self.style    = "roman"
        self.size     = 12
        self.family   = None
        self.centered = False      # set from CSS text-align or tag context
        self.sup      = False
        self.abbr     = False
        self.pre      = False
        self.line     = []         # (cursor_x, word, font, is_sup, color, node)

    def _recurse(self, tree):
        if isinstance(tree, list):
            for n in tree: self._recurse(n)
        elif isinstance(tree, Text):
            if self.pre:
                self._pre_text(tree, tree.text)
            else:
                for word in tree.text.split():
                    self.word(tree, word)
        else:
            # Ch 8: input/button are atomic inline boxes, not recursed into
            if tree.tag in ("input", "button"):
                self.input(tree)
                return
            self.open_tag(tree)
            for child in tree.children:
                self._recurse(child)
            self.close_tag(tree)

    def input(self, node):
        """Ch 8: place an <input>/<button> as a fixed-width inline box."""
        # Ex 10-1: hidden inputs are invisible and take no space
        if node.tag == "input" and node.attributes.get("type") == "hidden":
            return
        w = INPUT_WIDTH_PX
        if self.cursor_x + w > self.width:
            self.flush()
        font  = self._node_font(node)
        color = self._node_color(node)
        text  = _input_text(node)
        # 6-tuple shape matches words; node.tag lets paint() special-case it
        self.line.append((self.cursor_x, text, font, False, color, node))
        self.cursor_x += w + font.measure(" ")

    def open_tag(self, node):
        tag = node.tag
        # Text-align centering from CSS (Ex 3-1 generalised)
        if hasattr(node, "style") and node.style.get("text-align") == "center":
            self.centered = True
        if   tag == "br":   self.flush()
        elif tag == "sup":  self.sup = True
        elif tag == "abbr": self.abbr = True
        elif tag == "pre":  self.flush(); self.pre = True

    def close_tag(self, node):
        tag = node.tag
        if hasattr(node, "style") and node.style.get("text-align") == "center":
            self.centered = False
        if tag in ("p", "h1", "h2", "h3", "h4", "h5", "h6"):
            self.flush(); self.cursor_y += VSTEP
        elif tag == "sup":  self.sup = False
        elif tag == "abbr": self.abbr = False
        elif tag == "pre":  self.flush(); self.pre = False

    def word(self, node, word):
        font  = self._node_font(node)
        color = self._node_color(node)
        SHY   = "\N{soft hyphen}"

        if self.abbr:
            self._abbr_word(node, word); return
        if SHY in word:
            self._shy_word(node, word, font); return

        w = font.measure(word)
        if self.cursor_x + w > self.width:
            self.flush()
        self.line.append((self.cursor_x, word, font, self.sup, color, node))
        self.cursor_x += w + font.measure(" ")

    def flush(self):
        if not self.line: return
        metrics  = [f.metrics() for _, _, f, _, _, _ in self.line]
        max_asc  = max(m["ascent"]  for m in metrics)
        max_desc = max(m["descent"] for m in metrics)
        baseline = self.cursor_y + 1.25 * max_asc

        if self.centered:
            max_x      = max(cx + f.measure(w) for cx, w, f, _, _, _ in self.line)
            center_off = (self.width - max_x) / 2
        else:
            center_off = 0

        for cx, word, font, is_sup, color, node in self.line:
            y_off = (baseline - max_asc) if is_sup else (baseline - font.metrics("ascent"))
            self.display_list.append(
                (self.x + cx + center_off, self.y + y_off, word, font, color, node)
            )
        self.cursor_y = baseline + 1.25 * max_desc
        self.cursor_x = 0
        self.line = []

    def _shy_word(self, node, word, font):
        SHY   = "\N{soft hyphen}"
        color = self._node_color(node)
        clean = word.replace(SHY, "")
        if self.cursor_x + font.measure(clean) <= self.width:
            self.line.append((self.cursor_x, clean, font, self.sup, color, node))
            self.cursor_x += font.measure(clean) + font.measure(" ")
            return
        parts = word.split(SHY)
        for i in range(len(parts) - 1, 0, -1):
            prefix = "".join(parts[:i]) + "-"
            if self.cursor_x + font.measure(prefix) <= self.width:
                self.line.append((self.cursor_x, prefix, font, self.sup, color, node))
                self.cursor_x += font.measure(prefix) + font.measure(" ")
                self.flush(); self.word(node, SHY.join(parts[i:])); return
        self.flush(); self.word(node, word)

    def _abbr_word(self, node, word):
        nf    = self._node_font(node)
        ns    = self._node_size(node)
        color = self._node_color(node)
        for c in word:
            if c.islower():
                fam = node.style.get("font-family") if hasattr(node, "style") else None
                f, ch = get_font(max(4, ns - 4), "bold", "roman", fam), c.upper()
            else:
                f, ch = nf, c
            w = f.measure(ch)
            if self.cursor_x + w > self.width: self.flush()
            self.line.append((self.cursor_x, ch, f, False, color, node))
            self.cursor_x += w
        self.cursor_x += nf.measure(" ")

    def _pre_text(self, node, text):
        font  = self._node_font(node)
        color = self._node_color(node)
        for c in text:
            if c == "\n":
                had = bool(self.line); self.flush()
                if not had: self.cursor_y += font.metrics("linespace") * 1.25
            else:
                w = font.measure(c)
                if self.cursor_x + w > self.width: self.flush()
                self.line.append((self.cursor_x, c, font, False, color, node))
                self.cursor_x += w

    # ── paint phase ──────────────────────────────────────────────────────────

    def paint(self):
        cmds = []
        if isinstance(self.node, Element):
            tag   = self.node.tag
            attrs = self.node.attributes

            # Background colour from CSS (Ex 5-1 generalised)
            bg = self.node.style.get("background-color") if hasattr(self.node, "style") else None
            if bg and bg not in ("transparent", ""):
                cmds.append(DrawRect(self.x, self.y,
                                     self.x + self.width, self.y + self.height, bg))

            # Ex 5-1: nav.links — light gray bar (fallback if CSS not set)
            if tag == "nav" and attrs.get("class") == "links" and not bg:
                cmds.append(DrawRect(self.x, self.y,
                                     self.x + self.width, self.y + self.height, "#ebebeb"))

            # Ex 5-3: bullet for <li>
            if tag == "li":
                bx = self.x - HSTEP - 2; by = self.y + VSTEP // 2 - 3
                cmds.append(DrawRect(bx, by, bx + 6, by + 6, "black"))

            # Ex 5-4: nav#toc
            if tag == "nav" and attrs.get("id") == "toc":
                if not bg:
                    cmds.append(DrawRect(self.x, self.y,
                                         self.x + self.width, self.y + self.height, "#f4f4f4"))
                hf = get_font(13, "bold", "roman")
                cmds.append(DrawText(self.x, self.y, "Contents", hf, "black"))

        if self.layout_mode() == "inline":
            for x, y, word, font, color, node in self.display_list:
                # Ch 8: input/button draw a background box + optional cursor
                if isinstance(node, Element) and node.tag in ("input", "button"):
                    bgc = (node.style.get("background-color", "")
                           if hasattr(node, "style") else "")
                    h = font.metrics("linespace")
                    if bgc and bgc not in ("transparent", ""):
                        cmds.append(DrawRect(x, y, x + INPUT_WIDTH_PX, y + h, bgc))
                    cmds.append(DrawText(x, y, word, font, color))
                    if node.is_focused:   # blinking text cursor
                        cx = x + font.measure(word)
                        cmds.append(DrawLine(cx, y, cx, y + h, "black"))
                else:
                    cmds.append(DrawText(x, y, word, font, color))
        return cmds

    def self_rect(self):
        return self.x, self.y, self.x + self.width, self.y + self.height

    def paint_effects(self, cmds):       # Ch 11
        return paint_visual_effects(self.node, cmds, self.self_rect())


def paint_visual_effects(node, cmds, rect):
    """Ch 11: wrap a subtree's commands in opacity / blend / clip effects."""
    if not (isinstance(node, Element) and hasattr(node, "style")):
        return cmds
    x1, y1, x2, y2 = rect
    opacity    = float(node.style.get("opacity", "1.0"))
    blend_mode = node.style.get("mix-blend-mode")

    # overflow: clip — mask children to a (possibly rounded) rectangle
    if node.style.get("overflow", "visible") == "clip":
        radius_str = node.style.get("border-radius", "0px")
        radius = float(radius_str[:-2]) if radius_str.endswith("px") else 0
        cmds = cmds + [Blend(1.0, "destination-in",
                             [DrawRRect(x1, y1, x2, y2, radius, "white")])]

    if opacity < 1 or blend_mode:
        return [Blend(opacity, blend_mode, cmds)]
    return cmds


def paint_tree(layout_obj, display_list):
    cmds = layout_obj.paint()
    for child in layout_obj.children:
        paint_tree(child, cmds)
    if hasattr(layout_obj, "paint_effects"):
        cmds = layout_obj.paint_effects(cmds)
    display_list.extend(cmds)


# ── Ch 7: browser chrome ─────────────────────────────────────────────────────

CHROME_HEIGHT = 0   # set after Chrome is instantiated

class Chrome:
    def __init__(self, browser):
        self.browser  = browser
        self.font     = get_font(14, "normal", "roman")
        self.fh       = self.font.metrics("linespace")
        self.padding  = 5
        self.focus    = None
        self.address_bar = ""

        # Tab bar
        self.tabbar_top    = 0
        self.tabbar_bottom = self.fh + 2 * self.padding

        plus_w = self.font.measure("+") + 2 * self.padding
        self.newtab_rect = Rect(
            self.padding, self.padding,
            self.padding + plus_w, self.padding + self.fh,
        )

        # URL bar (row below tab bar)
        self.urlbar_top    = self.tabbar_bottom
        self.urlbar_bottom = self.urlbar_top + self.fh + 2 * self.padding
        self.bottom        = self.urlbar_bottom

        back_w = self.font.measure("<") + 2 * self.padding
        # Ex 7-4: forward button next to back
        fwd_w  = self.font.measure(">") + 2 * self.padding
        self.back_rect = Rect(
            self.padding, self.urlbar_top + self.padding,
            self.padding + back_w, self.urlbar_bottom - self.padding,
        )
        self.fwd_rect = Rect(
            self.back_rect.right + self.padding, self.urlbar_top + self.padding,
            self.back_rect.right + self.padding + fwd_w, self.urlbar_bottom - self.padding,
        )
        self.address_rect = Rect(
            self.fwd_rect.right + self.padding, self.urlbar_top + self.padding,
            WIDTH - self.padding, self.urlbar_bottom - self.padding,
        )

    def tab_rect(self, i):
        tabs_start = self.newtab_rect.right + self.padding
        tab_w      = self.font.measure("Tab X") + 2 * self.padding
        return Rect(
            tabs_start + tab_w * i,     self.tabbar_top,
            tabs_start + tab_w * (i+1), self.tabbar_bottom,
        )

    # ── painting ─────────────────────────────────────────────────────────────

    def paint(self):
        cmds = []
        # Chrome background
        cmds.append(DrawRect(0, 0, WIDTH, self.bottom, "white"))

        # Tab bar
        for i, tab in enumerate(self.browser.tabs):
            r = self.tab_rect(i)
            cmds.append(DrawOutline(r, "black"))
            cmds.append(DrawText(r.left + self.padding, r.top + self.padding,
                                 "Tab {}".format(i), self.font, "black"))
            if tab is self.browser.active_tab:
                # Active tab merges with chrome below (no bottom border)
                cmds.append(DrawLine(0,        r.bottom, r.left,  r.bottom, "black"))
                cmds.append(DrawLine(r.right,  r.bottom, WIDTH,   r.bottom, "black"))

        # "+" new-tab button
        cmds.append(DrawOutline(self.newtab_rect, "black"))
        cmds.append(DrawText(
            self.newtab_rect.left + self.padding,
            self.newtab_rect.top,
            "+", self.font, "black"))

        # Divider between tab bar and URL bar
        cmds.append(DrawLine(0, self.bottom, WIDTH, self.bottom, "black"))

        # Back button
        back_color = "black" if self._can_go_back() else "#aaaaaa"  # Ex 7-4
        cmds.append(DrawOutline(self.back_rect, back_color))
        cmds.append(DrawText(self.back_rect.left + self.padding,
                             self.back_rect.top, "<", self.font, back_color))

        # Forward button (Ex 7-4)
        fwd_color = "black" if self._can_go_fwd() else "#aaaaaa"
        cmds.append(DrawOutline(self.fwd_rect, fwd_color))
        cmds.append(DrawText(self.fwd_rect.left + self.padding,
                             self.fwd_rect.top, ">", self.font, fwd_color))

        # Address bar
        cmds.append(DrawOutline(self.address_rect, "black"))
        if self.focus == "address bar":
            cmds.append(DrawText(
                self.address_rect.left + self.padding,
                self.address_rect.top,
                self.address_bar, self.font, "black"))
            cursor_x = (self.address_rect.left + self.padding
                        + self.font.measure(self.address_bar))
            cmds.append(DrawLine(cursor_x, self.address_rect.top,
                                 cursor_x, self.address_rect.bottom, "red"))
        else:
            url_str = str(self.browser.active_tab.url) if self.browser.active_tab else ""
            cmds.append(DrawText(
                self.address_rect.left + self.padding,
                self.address_rect.top,
                url_str, self.font, "black"))
        return cmds

    # ── interaction ───────────────────────────────────────────────────────────

    def click(self, x, y):
        self.focus = None
        if self.newtab_rect.contains(x, y):
            self.browser.new_tab(URL("about:blank"))
        elif self.back_rect.contains(x, y):
            self.browser.active_tab.go_back()
        elif self.fwd_rect.contains(x, y):      # Ex 7-4
            self.browser.active_tab.go_fwd()
        elif self.address_rect.contains(x, y):
            self.focus = "address bar"
            self.address_bar = ""
        else:
            for i, tab in enumerate(self.browser.tabs):
                if self.tab_rect(i).contains(x, y):
                    self.browser.active_tab = tab
                    break

    def keypress(self, char):
        """Returns True if the chrome consumed the keystroke."""
        if self.focus == "address bar":
            self.address_bar += char
            return True
        return False

    def backspace(self):               # Ex 7-1
        if self.focus == "address bar":
            self.address_bar = self.address_bar[:-1]
            return True
        return False

    def blur(self):                    # Ch 8: drop chrome focus
        self.focus = None

    def enter(self):
        if self.focus != "address bar": return
        raw = self.address_bar.strip()
        self.focus = None
        # Ex 7-6: non-URL text goes to search engine
        if raw and "://" not in raw and not raw.startswith("about:") \
                and not raw.startswith("view-source:"):
            raw = "https://duckduckgo.com/?q=" + raw.replace(" ", "+")
        try:
            url = URL(raw)
        except Exception:
            return
        self.browser.active_tab.load(url)

    def _can_go_back(self):
        tab = self.browser.active_tab
        return tab is not None and len(tab.history) > 1

    def _can_go_fwd(self):            # Ex 7-4
        tab = self.browser.active_tab
        return tab is not None and bool(tab.future)


# ── Ch 7: Tab ────────────────────────────────────────────────────────────────

_CSS_DEFAULTS = None   # lazy-loaded browser.css rules

def _default_rules():
    global _CSS_DEFAULTS
    if _CSS_DEFAULTS is None:
        css_path = os.path.join(_HERE, "browser.css")
        try:
            _CSS_DEFAULTS = CSSParser(open(css_path).read()).parse()
        except Exception:
            _CSS_DEFAULTS = []
    return list(_CSS_DEFAULTS)


# ── Ch 9: JavaScript context ──────────────────────────────────────────────────

EVENT_DISPATCH_JS = \
    "new Node(dukpy.handle).dispatchEvent(new Event(dukpy.type))"


def _serialize(node):
    """Ex 9-6: turn a DOM node back into HTML source."""
    if isinstance(node, Text):
        return node.text
    out = "<" + node.tag
    for k, v in node.attributes.items():
        out += ' {}="{}"'.format(k, v)
    out += ">"
    for c in node.children:
        out += _serialize(c)
    out += "</" + node.tag + ">"
    return out


class JSContext:
    def __init__(self, tab):
        self.tab = tab
        self.interp = dukpy.JSInterpreter()
        self.node_to_handle = {}
        self.handle_to_node = {}

        for name in ["log", "querySelectorAll", "getAttribute", "setAttribute",
                     "innerHTML_set", "innerHTML_get", "outerHTML_get",
                     "get_children", "createElement", "appendChild",
                     "insertBefore", "removeChild", "cookie_get", "cookie_set",
                     "XMLHttpRequest_send"]:
            self.interp.export_function(name, getattr(self, name))

        runtime_path = os.path.join(_HERE, "runtime.js")
        with open(runtime_path) as fh:
            self.interp.evaljs(fh.read())

    # ── running scripts ───────────────────────────────────────────────────────

    def run(self, script, code):
        try:
            return self.interp.evaljs(code)
        except dukpy.JSRuntimeError as e:
            print("Script", script, "crashed:", e)

    # ── handle bookkeeping ──────────────────────────────────────────────────────

    def get_handle(self, elt):
        if elt not in self.node_to_handle:
            handle = len(self.node_to_handle)
            self.node_to_handle[elt] = handle
            self.handle_to_node[handle] = elt
        return self.node_to_handle[elt]

    # ── exported DOM functions ──────────────────────────────────────────────────

    def log(self, *args):
        print(*args)

    def querySelectorAll(self, selector_text):
        selector = CSSParser(selector_text).selector()
        nodes = [n for n in tree_to_list(self.tab.nodes, [])
                 if selector.matches(n)]
        return [self.get_handle(n) for n in nodes]

    def getAttribute(self, handle, attr):
        elt = self.handle_to_node[handle]
        return elt.attributes.get(attr, "") or ""

    def setAttribute(self, handle, attr, value):
        elt = self.handle_to_node[handle]
        elt.attributes[attr] = value
        self.tab.render()

    def innerHTML_set(self, handle, s):
        doc = HTMLParser("<html><body>" + s + "</body></html>").parse()
        new_nodes = doc.children[0].children
        elt = self.handle_to_node[handle]
        elt.children = new_nodes
        for child in elt.children:
            child.parent = elt
        self.tab.render()

    def innerHTML_get(self, handle):          # Ex 9-6
        elt = self.handle_to_node[handle]
        return "".join(_serialize(c) for c in elt.children)

    def outerHTML_get(self, handle):          # Ex 9-6
        return _serialize(self.handle_to_node[handle])

    def get_children(self, handle):           # Ex 9-1
        elt = self.handle_to_node[handle]
        return [self.get_handle(c) for c in elt.children
                if isinstance(c, Element)]

    def createElement(self, tag):             # Ex 9-2
        return self.get_handle(Element(tag, {}, None))

    def appendChild(self, parent_h, child_h):  # Ex 9-2
        parent = self.handle_to_node[parent_h]
        child  = self.handle_to_node[child_h]
        if child.parent and child in child.parent.children:
            child.parent.children.remove(child)
        child.parent = parent
        parent.children.append(child)
        self.tab.render()

    def insertBefore(self, parent_h, new_h, ref_h):  # Ex 9-2
        parent = self.handle_to_node[parent_h]
        new    = self.handle_to_node[new_h]
        if new.parent and new in new.parent.children:
            new.parent.children.remove(new)
        new.parent = parent
        if ref_h == -1:
            parent.children.append(new)
        else:
            ref = self.handle_to_node[ref_h]
            parent.children.insert(parent.children.index(ref), new)
        self.tab.render()

    def removeChild(self, parent_h, child_h):  # Ex 9-3
        parent = self.handle_to_node[parent_h]
        child  = self.handle_to_node[child_h]
        if child in parent.children:
            parent.children.remove(child)
            child.parent = None
        self.tab.render()

    def cookie_get(self):                      # Ex 10-3
        host = self.tab.url.host if hasattr(self.tab.url, "host") else None
        if host in COOKIE_JAR:
            cookie, params = COOKIE_JAR[host]
            if params.get("httponly") == "true":   # JS can't read HttpOnly
                return ""
            return cookie
        return ""

    def cookie_set(self, s):                   # Ex 10-3
        if hasattr(self.tab.url, "host"):
            self.tab.url._store_cookie(s)

    def XMLHttpRequest_send(self, method, url, body):  # Ch 10 same-origin
        full = self.tab.url.resolve(url)
        if full.origin() != self.tab.url.origin():
            raise Exception("Cross-origin XHR blocked")
        payload = body if method.upper() == "POST" else None
        _, content = full.request(self.tab.url, payload)
        return content

    # ── event dispatch (with Ex 9-5 bubbling) ───────────────────────────────────

    def dispatch_event(self, type, elt):
        """Returns True if a listener called preventDefault()."""
        do_default = True
        node = elt
        while isinstance(node, Element):
            handle = self.get_handle(node)
            evt = self.interp.evaljs(EVENT_DISPATCH_JS, type=type, handle=handle)
            if isinstance(evt, dict):
                if not evt.get("do_default", True):
                    do_default = False
                if evt.get("stop_propagation", False):
                    break
            node = node.parent
        return not do_default


# ── Ch 7-10: Tab ──────────────────────────────────────────────────────────────

class Tab:
    def __init__(self, browser, chrome_height):
        self.browser = browser          # Ch 12: back-reference for scheduling
        self.chrome_height = chrome_height
        self.scroll  = 0
        self.url     = None
        self.nodes   = None
        self.document = None
        self.display_list = []
        self.history = []    # list of URL objects (visited)
        self.future  = []    # Ex 7-4: forward stack
        self.focus   = None  # Ch 8: focused input element
        self.rules   = []    # active stylesheet rules
        self.js      = None  # Ch 9: JSContext
        self.allowed_origins = None     # Ch 10: CSP
        self.needs_render = False       # Ch 12: dirty bit

    # ── loading ───────────────────────────────────────────────────────────────

    def load(self, url, payload=None, push_history=True):
        try:
            headers, body = url.request(self.url, payload)
        except Exception as e:
            print("Load error:", e)
            headers, body = {}, ""

        if url.scheme == "view-source":
            body = _highlight_source(body)

        VISITED_URLS.add(str(url))     # Ex 7-7

        if push_history:
            self.history.append(url)
            self.future.clear()
        self.url   = url
        self.focus = None
        self.nodes = HTMLParser(body).parse()

        # Ch 10: Content-Security-Policy default-src
        self.allowed_origins = None
        csp = headers.get("content-security-policy", "")
        if csp.split() and csp.split()[0] == "default-src":
            self.allowed_origins = [URL(o).origin() for o in csp.split()[1:]]

        # ── CSS pipeline ───────────────────────────────────────────────────────
        rules = _default_rules()
        for node in tree_to_list(self.nodes, []):
            if isinstance(node, Element) and node.tag == "style":     # Ex 6-6
                for child in node.children:
                    if isinstance(child, Text):
                        rules.extend(CSSParser(child.text).parse())
        for node in tree_to_list(self.nodes, []):
            if (isinstance(node, Element) and node.tag == "link"
                    and node.attributes.get("rel") == "stylesheet"
                    and "href" in node.attributes):
                sheet_url = url.resolve(node.attributes["href"])
                if not self.allowed_request(sheet_url):
                    print("Blocked stylesheet by CSP:", sheet_url)
                    continue
                try:
                    _, css = sheet_url.request(url)
                    rules.extend(CSSParser(css).parse())
                except Exception:
                    pass
        self.rules = rules

        # ── JavaScript (Ch 9) ────────────────────────────────────────────────────
        if dukpy is not None:
            self.js = JSContext(self)
            for node in tree_to_list(self.nodes, []):
                if (isinstance(node, Element) and node.tag == "script"):
                    src = node.attributes.get("src")
                    if src:
                        script_url = url.resolve(src)
                        if not self.allowed_request(script_url):
                            print("Blocked script by CSP:", script_url)
                            continue
                        try:
                            _, code = script_url.request(url)
                        except Exception:
                            continue
                        self.js.run(src, code)
                    else:
                        code = "".join(c.text for c in node.children
                                       if isinstance(c, Text))
                        if code.strip():
                            self.js.run("<inline>", code)

        self.set_needs_render()
        self.render()

        # Ex 7-5: scroll to fragment
        fragment = getattr(url, "fragment", "")
        if fragment:
            self._scroll_to_id(fragment)

    def allowed_request(self, url):
        """Ch 10: CSP check."""
        return self.allowed_origins is None or \
            url.origin() in self.allowed_origins

    # ── Ch 12: rendering pipeline + dirty bits ──────────────────────────────────

    def set_needs_render(self):
        self.needs_render = True
        if self.browser:
            self.browser.set_needs_animation_frame(self)

    def render(self):
        """Ch 8/12: style → layout → paint, but only when the DOM is dirty."""
        if not self.needs_render:
            return
        style(self.nodes, sorted(self.rules, key=cascade_priority))
        self.document = DocumentLayout(self.nodes, WIDTH)
        self.document.layout()
        self.display_list = []
        paint_tree(self.document, self.display_list)
        self.needs_render = False
        if self.browser:
            self.browser.set_needs_raster_and_draw()

    def run_animation_frame(self):
        """Ch 12: run requestAnimationFrame callbacks, then render."""
        if self.js is not None:
            try:
                self.js.interp.evaljs("__runRAFHandlers()")
            except Exception as e:
                print("rAF error:", e)
        self.render()

    def raster(self, canvas):
        """Ch 11: execute this tab's display list onto a Skia canvas."""
        for cmd in self.display_list:
            cmd.execute(canvas)

    # ── Ex 7-5: fragment scrolling ────────────────────────────────────────────

    def _scroll_to_id(self, frag):
        for lo in tree_to_list(self.document, []):
            if (isinstance(getattr(lo, "node", None), Element)
                    and lo.node.attributes.get("id") == frag):
                self.scroll = max(0, lo.y - self.chrome_height)
                return

    # ── navigation ────────────────────────────────────────────────────────────

    def go_back(self):
        # history[-1] is always the current page; the one before it is "back".
        if len(self.history) > 1:
            self.future.append(self.history.pop())   # stash current for forward
            prev = self.history[-1]                   # leave prev as new current
            self.load(prev, push_history=False)

    def go_fwd(self):                  # Ex 7-4
        if self.future:
            nxt = self.future.pop()
            self.history.append(nxt)
            self.load(nxt, push_history=False)

    # ── scrolling ─────────────────────────────────────────────────────────────

    def _max_scroll(self):
        if not self.document: return 0
        return max(0, self.document.height + 2 * VSTEP - self.tab_height())

    def tab_height(self):
        return HEIGHT - (self.chrome_height or 0)

    def scrolldown(self):
        self.scroll = min(self.scroll + SCROLL_STEP, self._max_scroll())

    def scrollup(self):
        self.scroll = max(0, self.scroll - SCROLL_STEP)

    def scroll_delta(self, delta):
        self.scroll = max(0, min(self.scroll + delta, self._max_scroll()))

    # ── drawing ───────────────────────────────────────────────────────────────

    def draw(self, canvas, chrome_bottom):
        for cmd in self.display_list:
            if cmd.top    > self.scroll + self.tab_height(): continue
            if cmd.bottom < self.scroll:                     continue
            cmd.execute(self.scroll - chrome_bottom, canvas)

    # ── click handling (Ex 7-11 approach: display list hit-test) ─────────────

    def click(self, x, y):
        """Hit-test the click, then handle links, inputs, buttons (+ JS)."""
        self.blur()                         # Ex 8-3: clear old focus first
        page_y = y + self.scroll
        node = self._node_at(x, page_y)

        while node:
            if isinstance(node, Element) and node.tag == "a" \
                    and "href" in node.attributes:
                if self.js and self.js.dispatch_event("click", node):
                    return                  # JS called preventDefault
                self.load(self.url.resolve(node.attributes["href"]))
                return
            elif isinstance(node, Element) and node.tag == "input":
                if self.js and self.js.dispatch_event("click", node):
                    return
                # Ex 8-4: checkboxes toggle; text inputs take focus
                if node.attributes.get("type") == "checkbox":
                    if node.attributes.get("checked") is None:
                        node.attributes["checked"] = ""
                    else:
                        del node.attributes["checked"]
                else:
                    node.attributes["value"] = ""
                    self.focus = node
                    node.is_focused = True
                self.set_needs_render()
                return
            elif isinstance(node, Element) and node.tag == "button":
                if self.js and self.js.dispatch_event("click", node):
                    return
                form = node
                while form and not (isinstance(form, Element)
                                    and form.tag == "form"):
                    form = form.parent
                if form:
                    self.submit_form(form)
                return
            node = getattr(node, "parent", None)

    def keypress(self, char):
        """Ch 8: type into the focused input element."""
        if self.focus and isinstance(self.focus, Element):
            if self.js and self.js.dispatch_event("keydown", self.focus):
                return
            self.focus.attributes["value"] = \
                self.focus.attributes.get("value", "") + char
            self.render()

    def backspace(self):                    # input editing
        if self.focus and isinstance(self.focus, Element):
            v = self.focus.attributes.get("value", "")
            self.focus.attributes["value"] = v[:-1]
            self.render()

    def blur(self):                         # Ex 8-3
        if self.focus and isinstance(self.focus, Element):
            self.focus.is_focused = False
        self.focus = None

    def submit_form(self, form):
        """Ch 8: gather inputs, POST (or GET) to the form's action."""
        if self.js and self.js.dispatch_event("submit", form):
            return
        inputs = [n for n in tree_to_list(form, [])
                  if isinstance(n, Element) and n.tag == "input"
                  and "name" in n.attributes]
        pairs = []
        for inp in inputs:
            # Ex 8-4: unchecked checkboxes are omitted
            if inp.attributes.get("type") == "checkbox" \
                    and inp.attributes.get("checked") is None:
                continue
            name  = urllib.parse.quote(inp.attributes["name"])
            value = urllib.parse.quote(inp.attributes.get("value", ""))
            pairs.append(name + "=" + value)
        body = "&".join(pairs)

        action = form.attributes.get("action", "")
        url = self.url.resolve(action)
        method = form.attributes.get("method", "post").lower()
        if method == "get":                 # Ex 8-2: GET form → query string
            sep = "&" if "?" in url.path else "?"
            url = self.url.resolve(action + sep + body)
            self.load(url)
        else:
            self.load(url, payload=body)

    def _node_at(self, x, y):
        """
        Per-word hit-test. Inline BlockLayouts store per-word tuples
        (x, y, word, font, color, node); inputs span INPUT_WIDTH_PX.
        """
        block_hit = None
        for lo in tree_to_list(self.document, []):
            if not isinstance(lo, BlockLayout):
                continue
            if not (lo.x <= x < lo.x + lo.width and lo.y <= y < lo.y + lo.height):
                continue
            block_hit = lo
            for wx, wy, word, font, color, wnode in lo.display_list:
                is_input = isinstance(wnode, Element) and \
                    wnode.tag in ("input", "button")
                w = INPUT_WIDTH_PX if is_input else font.measure(word)
                if (wx <= x <= wx + w
                        and wy <= y <= wy + font.metrics("linespace")):
                    return wnode
        return getattr(block_hit, "node", None)

    # kept for Ex 7-2 middle-click (block-level hit-test)
    def _obj_at(self, x, y):
        node = self._node_at(x, y)

        class _Shim:
            pass
        shim = _Shim()
        shim.node = node
        return shim if node is not None else None

    # ── Ex 7-3: page title ────────────────────────────────────────────────────

    def get_title(self):
        for node in tree_to_list(self.nodes, []):
            if isinstance(node, Element) and node.tag == "title":
                for child in node.children:
                    if isinstance(child, Text):
                        return child.text
        return ""

    # ── scrollbar (delegated from Browser) ────────────────────────────────────

    def draw_scrollbar(self, canvas, chrome_bottom):
        if not self.document: return
        max_y = self.document.height + 2 * VSTEP
        th    = self.tab_height()
        if max_y <= th: return
        frac      = th / max_y
        thumb_h   = max(10, int(th * frac))
        thumb_top = chrome_bottom + int(th * self.scroll / max_y)
        canvas.create_rectangle(
            WIDTH - 8, thumb_top,
            WIDTH,     thumb_top + thumb_h,
            fill="blue", outline="",
        )


# ── Ch 7: Browser ────────────────────────────────────────────────────────────

class Browser:
    def __init__(self):
        self.window = tkinter.Tk()
        self.window.title("Mini Browser")

        self.canvas = tkinter.Canvas(
            self.window, width=WIDTH, height=HEIGHT, bg="white"
        )
        self.canvas.pack(fill="both", expand=True)

        self.tabs       = []
        self.active_tab = None
        self.chrome     = Chrome(self)
        self.focus      = None   # Ch 8: None | "content" (page) — chrome owns its own

        self.window.bind("<Down>",       self.handle_down)
        self.window.bind("<Up>",         self.handle_up)
        self.window.bind("<MouseWheel>", self.handle_wheel)
        self.window.bind("<Button-1>",   self.handle_click)
        self.window.bind("<Button-2>",   self.handle_mid_click)   # Ex 7-2
        self.window.bind("<Key>",        self.handle_key)
        self.window.bind("<Return>",     self.handle_enter)
        self.window.bind("<BackSpace>",  self.handle_backspace)   # Ex 7-1

    # ── public API ────────────────────────────────────────────────────────────

    def new_tab(self, url):
        tab = Tab(self.chrome.bottom)
        tab.load(url)
        self.tabs.append(tab)
        self.active_tab = tab
        self.draw()

    # ── drawing ───────────────────────────────────────────────────────────────

    def draw(self):
        self.canvas.delete("all")
        if self.active_tab:
            self.active_tab.draw(self.canvas, self.chrome.bottom)
            self.active_tab.draw_scrollbar(self.canvas, self.chrome.bottom)
        for cmd in self.chrome.paint():
            cmd.execute(0, self.canvas)
        # Ex 7-3: window title
        title = self.active_tab.get_title() if self.active_tab else ""
        self.window.title(title or "Mini Browser")

    # ── event handlers ────────────────────────────────────────────────────────

    def handle_down(self, e):
        if self.active_tab: self.active_tab.scrolldown()
        self.draw()

    def handle_up(self, e):
        if self.active_tab: self.active_tab.scrollup()
        self.draw()

    def handle_wheel(self, e):
        if not self.active_tab: return
        delta = (-e.delta * SCROLL_STEP // 3 if platform.system() == "Darwin"
                 else int(-e.delta / 120 * SCROLL_STEP))
        self.active_tab.scroll_delta(delta)
        self.draw()

    def handle_click(self, e):
        if e.y < self.chrome.bottom:
            self.focus = None                      # focus moves to chrome
            if self.active_tab: self.active_tab.blur()
            self.chrome.click(e.x, e.y)
        else:
            self.focus = "content"                 # focus moves to page
            self.chrome.blur()
            self.active_tab.click(e.x, e.y - self.chrome.bottom)
        self.draw()

    def handle_mid_click(self, e):     # Ex 7-2: middle-click opens link in new tab
        if not self.active_tab or e.y < self.chrome.bottom: return
        page_y = e.y - self.chrome.bottom + self.active_tab.scroll
        lo     = self.active_tab._obj_at(e.x, page_y)
        if not lo: return
        node = getattr(lo, "node", None)
        while node:
            if isinstance(node, Element) and node.tag == "a" and "href" in node.attributes:
                self.new_tab(self.active_tab.url.resolve(node.attributes["href"]))
                return
            node = getattr(node, "parent", None)

    def handle_key(self, e):
        if not (e.char and 0x20 <= ord(e.char) < 0x7f): return
        if self.chrome.keypress(e.char):           # chrome consumed it
            pass
        elif self.focus == "content" and self.active_tab:
            self.active_tab.keypress(e.char)        # Ch 8: type into input
        self.draw()

    def handle_enter(self, e):
        # Ex 8-1: Enter inside a focused text input submits its form
        if self.focus == "content" and self.active_tab and self.active_tab.focus:
            tab = self.active_tab
            form = tab.focus
            while form and not (isinstance(form, Element) and form.tag == "form"):
                form = form.parent
            if form:
                tab.submit_form(form)
        else:
            self.chrome.enter()
        self.draw()

    def handle_backspace(self, e):     # Ex 7-1 / Ch 8
        if self.chrome.backspace():
            pass
        elif self.focus == "content" and self.active_tab:
            self.active_tab.backspace()
        self.draw()

    # legacy single-URL entry point (used by __main__)
    def load(self, url):
        self.new_tab(url)


# ── entry point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    raw  = args[0] if args else DEFAULT_URL
    try:
        url = URL(raw)
    except Exception:
        url = URL("about:blank")
    b = Browser()
    b.load(url)
    tkinter.mainloop()
