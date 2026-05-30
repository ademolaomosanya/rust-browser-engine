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
        """A selector token: alnum/-/_/#/* but NOT '.' (which splits parts)."""
        start = self.i
        while self.i < len(self.s) and (self.s[self.i].isalnum()
                                         or self.s[self.i] in "-_#*"):
            self.i += 1
        if self.i == start:
            raise SyntaxError("selector token expected at {}".format(self.i))
        return self.s[start:self.i]

    def _simple_selector(self):
        """One tag/class token, or a sequence like tag.class (Ex 6-8)."""
        parts = []
        while self.i < len(self.s) and self.s[self.i] not in (" ", ",", "{"):
            if self.s[self.i] == ".":
                self.i += 1
                parts.append(ClassSelector(self._sel_word()))   # Ex 6-3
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


class DrawText:
    def __init__(self, x, y, text, font, color="black"):
        self.left   = x
        self.top    = y
        self.text   = text
        self.font   = font
        self.color  = color
        self.bottom = y + font.metrics("linespace")

    def execute(self, scroll, canvas):
        canvas.create_text(
            self.left, self.top - scroll,
            text=self.text, font=self.font,
            anchor="nw", fill=self.color,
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


class DrawOutline:
    """Ch 7: hollow rectangle (border)."""
    def __init__(self, rect, color, thickness=1):
        self.top    = rect.top
        self.bottom = rect.bottom
        self.rect   = rect
        self.color  = color
        self.thickness = thickness

    def execute(self, scroll, canvas):
        canvas.create_rectangle(
            self.rect.left,  self.rect.top    - scroll,
            self.rect.right, self.rect.bottom - scroll,
            outline=self.color, width=self.thickness,
        )


class DrawLine:
    """Ch 7: a single line segment."""
    def __init__(self, x1, y1, x2, y2, color, thickness=1):
        self.top    = min(y1, y2)
        self.bottom = max(y1, y2)
        self.x1, self.y1 = x1, y1
        self.x2, self.y2 = x2, y2
        self.color     = color
        self.thickness = thickness

    def execute(self, scroll, canvas):
        canvas.create_line(
            self.x1, self.y1 - scroll,
            self.x2, self.y2 - scroll,
            fill=self.color, width=self.thickness,
        )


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
            self.open_tag(tree)
            for child in tree.children:
                self._recurse(child)
            self.close_tag(tree)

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
            for x, y, word, font, color, _ in self.display_list:
                cmds.append(DrawText(x, y, word, font, color))
        return cmds


def paint_tree(layout_obj, display_list):
    display_list.extend(layout_obj.paint())
    for child in layout_obj.children:
        paint_tree(child, display_list)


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
        cmds.append(DrawRect(Rect(0, 0, WIDTH, self.bottom).left,
                             0, WIDTH, self.bottom, "white"))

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
        if self.focus == "address bar":
            self.address_bar += char

    def backspace(self):               # Ex 7-1
        if self.focus == "address bar":
            self.address_bar = self.address_bar[:-1]

    def enter(self):
        if self.focus != "address bar": return
        raw = self.address_bar.strip()
        self.focus = None
        # Ex 7-6: non-URL text goes to search engine
        if raw and "://" not in raw and not raw.startswith("about:"):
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


class Tab:
    def __init__(self, chrome_height):
        self.chrome_height = chrome_height
        self.scroll  = 0
        self.url     = None
        self.nodes   = None
        self.document = None
        self.display_list = []
        self.history = []    # list of URL objects (visited)
        self.future  = []    # Ex 7-4: forward stack

    # ── loading ───────────────────────────────────────────────────────────────

    def load(self, url, push_history=True):
        try:
            body = url.request()
        except Exception as e:
            print("Load error:", e); body = ""

        if url.scheme == "view-source":
            body = _highlight_source(body)

        # Ex 7-7: mark as visited
        VISITED_URLS.add(str(url))

        if push_history:
            self.history.append(url)
            self.future.clear()   # Ex 7-4: navigating clears forward stack
        self.url   = url
        self.nodes = HTMLParser(body).parse()

        # CSS pipeline
        rules = _default_rules()
        # Ex 6-6: collect inline <style> tags
        for node in tree_to_list(self.nodes, []):
            if isinstance(node, Element) and node.tag == "style":
                for child in node.children:
                    if isinstance(child, Text):
                        rules.extend(CSSParser(child.text).parse())
        # External stylesheets via <link rel="stylesheet">
        for node in tree_to_list(self.nodes, []):
            if (isinstance(node, Element) and node.tag == "link"
                    and node.attributes.get("rel") == "stylesheet"
                    and "href" in node.attributes):
                try:
                    sheet_url = url.resolve(node.attributes["href"])
                    rules.extend(CSSParser(sheet_url.request()).parse())
                except Exception:
                    pass

        style(self.nodes, sorted(rules, key=cascade_priority))
        self._do_layout()

        # Ex 7-5: scroll to fragment if URL has one
        fragment = getattr(url, "fragment", "")
        if not fragment and "#" in str(url):
            fragment = str(url).split("#", 1)[1]
        if fragment:
            self._scroll_to_id(fragment)

    def _do_layout(self):
        self.document = DocumentLayout(self.nodes, WIDTH)
        self.document.layout()
        self.display_list = []
        paint_tree(self.document, self.display_list)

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
        """Find the clicked word's DOM node, then climb to find an <a>."""
        page_y = y + self.scroll
        node = self._node_at(x, page_y)
        # Climb the DOM to find an enclosing <a href=...>
        while node:
            if (isinstance(node, Element) and node.tag == "a"
                    and "href" in node.attributes):
                self.load(self.url.resolve(node.attributes["href"]))
                return
            node = getattr(node, "parent", None)

    def _node_at(self, x, y):
        """
        Per-word hit-test. Each inline BlockLayout stores per-word tuples
        (x, y, word, font, color, node), so we can recover the exact node.
        Falls back to the enclosing block's node if no word is hit.
        """
        block_hit = None
        for lo in tree_to_list(self.document, []):
            if not isinstance(lo, BlockLayout):
                continue
            if not (lo.x <= x < lo.x + lo.width and lo.y <= y < lo.y + lo.height):
                continue
            block_hit = lo
            for wx, wy, word, font, color, wnode in lo.display_list:
                if (wx <= x <= wx + font.measure(word)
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
            self.chrome.click(e.x, e.y)
        else:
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
        self.chrome.keypress(e.char)
        self.draw()

    def handle_enter(self, e):
        self.chrome.enter()
        self.draw()

    def handle_backspace(self, e):     # Ex 7-1
        self.chrome.backspace()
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
