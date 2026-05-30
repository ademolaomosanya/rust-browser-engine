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


# ── Chapter 2 & 3: graphics + text layout ────────────────────────────────────

WIDTH, HEIGHT = 800, 600
HSTEP, VSTEP = 13, 18
SCROLL_STEP = 100

_HERE = os.path.dirname(os.path.abspath(__file__))
EMOJI_DIR = os.path.join(_HERE, "emoji")
DEFAULT_URL = "file://{}/test.html".format(_HERE)

# ── font cache (Ch 3) ─────────────────────────────────────────────────────────
# Creating a Font object per word is slow; cache by (size, weight, style, family).

FONTS = {}

def get_font(size, weight, style, family=None):
    key = (size, weight, style, family)
    if key not in FONTS:
        kwargs = dict(size=size, weight=weight, slant=style)
        if family:
            kwargs["family"] = family
        FONTS[key] = tkinter.font.Font(**kwargs)
    return FONTS[key]


# ── token types (Ch 3) ───────────────────────────────────────────────────────

class Text:
    def __init__(self, text):
        self.text = text

class Tag:
    def __init__(self, tag):
        self.tag = tag


# ── lexer (Ch 3) ─────────────────────────────────────────────────────────────
# Returns a list of Text / Tag objects instead of a plain string.

def lex(body):
    out = []
    buf = ""
    in_tag = False
    i = 0
    while i < len(body):
        c = body[i]
        if c == "<":
            in_tag = True
            if buf:
                out.append(Text(buf))
            buf = ""
        elif c == ">":
            in_tag = False
            out.append(Tag(buf))
            buf = ""
        elif c == "&" and not in_tag:
            end = body.find(";", i)
            if end != -1:
                entity = body[i + 1:end]
                mapping = {"lt": "<", "gt": ">", "amp": "&",
                           "shy": "\N{soft hyphen}"}   # Ex 3-3
                buf += mapping.get(entity, "&")
                i = end
            else:
                buf += c
        else:
            buf += c
        i += 1
    if not in_tag and buf:
        out.append(Text(buf))
    return out


# ── Layout class (Ch 3) ──────────────────────────────────────────────────────

class Layout:
    """
    Converts a token list into a display_list of (x, y, word, font) tuples.

    Two-phase approach:
      Phase 1 – word():  place words on the current line (x positions only).
      Phase 2 – flush(): compute baseline and emit final (x, y, word, font).
    """

    def __init__(self, tokens, width=WIDTH, rtl=False):
        self.display_list = []
        self.width = width
        self.rtl = rtl

        # cursor & line buffer
        self.cursor_x = (width - HSTEP) if rtl else HSTEP
        self.cursor_y = VSTEP
        self.line = []          # [(x, word, font, is_sup), ...]

        # font state
        self.weight = "normal"
        self.style  = "roman"
        self.size   = 12
        self.family = None      # None → tkinter default

        # exercise state flags
        self.centered = False   # Ex 3-1
        self.sup      = False   # Ex 3-2
        self.abbr     = False   # Ex 3-4
        self.pre      = False   # Ex 3-5

        for tok in tokens:
            self.token(tok)
        self.flush()

    # ── token dispatch ───────────────────────────────────────────────────────

    def token(self, tok):
        if isinstance(tok, Text):
            if self.pre:
                self._pre_text(tok.text)   # Ex 3-5: preserve whitespace
            else:
                for word in tok.text.split():
                    self.word(word)

        elif isinstance(tok, Tag):
            t = tok.tag

            # inline formatting
            if   t == "b":       self.weight = "bold"
            elif t == "/b":      self.weight = "normal"
            elif t == "i":       self.style  = "italic"
            elif t == "/i":      self.style  = "roman"
            elif t == "small":   self.size  -= 2
            elif t == "/small":  self.size  += 2
            elif t == "big":     self.size  += 4
            elif t == "/big":    self.size  -= 4

            # line / paragraph breaks
            elif t == "br":
                self.flush()
            elif t == "/p":
                self.flush()
                self.cursor_y += VSTEP

            # Ex 3-1: h1 centering
            elif t.startswith("h1"):
                self.flush()
                self.centered = True
                self.weight   = "bold"
                self.size     = 18
            elif t == "/h1":
                self.flush()
                self.centered = False
                self.weight   = "normal"
                self.size     = 12
                self.cursor_y += VSTEP

            # Ex 3-2: superscript
            elif t == "sup":
                self.sup   = True
                self.size  = max(4, self.size // 2)
            elif t == "/sup":
                self.size *= 2
                self.sup   = False

            # Ex 3-4: abbreviation / small caps
            elif t == "abbr":   self.abbr = True
            elif t == "/abbr":  self.abbr = False

            # Ex 3-5: preformatted
            elif t == "pre":
                self.flush()
                self.pre    = True
                self.family = "Courier"
            elif t == "/pre":
                self.flush()
                self.pre    = False
                self.family = None

    # ── word placement (phase 1) ─────────────────────────────────────────────

    def word(self, word):
        font = get_font(self.size, self.weight, self.style, self.family)
        SHY  = "\N{soft hyphen}"

        # Ex 3-4: small caps — process character-by-character
        if self.abbr:
            self._abbr_word(word)
            return

        # Ex 3-3: soft-hyphen line breaking
        if SHY in word:
            self._shy_word(word, font)
            return

        w = font.measure(word)
        if self.rtl:
            if self.cursor_x - w < HSTEP:
                self.flush()
            self.line.append((self.cursor_x - w, word, font, self.sup))
            self.cursor_x -= w + font.measure(" ")
        else:
            if self.cursor_x + w > self.width - HSTEP:
                self.flush()
            self.line.append((self.cursor_x, word, font, self.sup))
            self.cursor_x += w + font.measure(" ")

    # ── exercise helpers ─────────────────────────────────────────────────────

    def _shy_word(self, word, font):
        """Ex 3-3: break at the last soft-hyphen that fits on the line."""
        SHY = "\N{soft hyphen}"
        clean = word.replace(SHY, "")
        if self.cursor_x + font.measure(clean) <= self.width - HSTEP:
            # Fits whole — just strip shy chars and place normally
            self.line.append((self.cursor_x, clean, font, self.sup))
            self.cursor_x += font.measure(clean) + font.measure(" ")
            return

        parts = word.split(SHY)
        for i in range(len(parts) - 1, 0, -1):
            prefix = "".join(parts[:i]) + "-"
            if self.cursor_x + font.measure(prefix) <= self.width - HSTEP:
                self.line.append((self.cursor_x, prefix, font, self.sup))
                self.cursor_x += font.measure(prefix) + font.measure(" ")
                self.flush()
                self.word(SHY.join(parts[i:]))   # recurse on remainder
                return

        # No break found — flush and try again on a fresh line
        self.flush()
        self.word(word)

    def _abbr_word(self, word):
        """Ex 3-4: small caps — lowercase → smaller bold uppercase."""
        normal_font = get_font(self.size, self.weight, self.style, self.family)
        for c in word:
            if c.islower():
                f = get_font(max(4, self.size - 4), "bold", self.style, self.family)
                ch = c.upper()
            else:
                f = normal_font
                ch = c
            w = f.measure(ch)
            if self.cursor_x + w > self.width - HSTEP:
                self.flush()
            self.line.append((self.cursor_x, ch, f, False))
            self.cursor_x += w
        self.cursor_x += normal_font.measure(" ")

    def _pre_text(self, text):
        """Ex 3-5: preformatted — preserve spaces and newlines, use monospace."""
        font = get_font(self.size, self.weight, self.style, self.family)
        for c in text:
            if c == "\n":
                had = bool(self.line)
                self.flush()
                if not had:
                    # empty line — still advance by one line height
                    self.cursor_y += font.metrics("linespace") * 1.25
            else:
                w = font.measure(c)
                if self.cursor_x + w > self.width - HSTEP:
                    self.flush()
                self.line.append((self.cursor_x, c, font, False))
                self.cursor_x += w

    # ── flush (phase 2) ──────────────────────────────────────────────────────

    def flush(self):
        """Baseline-align the current line and emit to display_list."""
        if not self.line:
            return

        metrics     = [font.metrics() for _, _, font, _ in self.line]
        max_ascent  = max(m["ascent"]  for m in metrics)
        max_descent = max(m["descent"] for m in metrics)
        baseline    = self.cursor_y + 1.25 * max_ascent

        # Ex 3-1: centering — shift every word so the line is centred
        if self.centered:
            max_x     = max(x + font.measure(w) for x, w, font, _ in self.line)
            center_off = (self.width - HSTEP - max_x) / 2
        else:
            center_off = 0

        for x, word, font, is_sup in self.line:
            # Ex 3-2: superscript top aligns with tallest ascender
            y = (baseline - max_ascent) if is_sup else (baseline - font.metrics("ascent"))
            self.display_list.append((x + center_off, y, word, font))

        self.cursor_y = baseline + 1.25 * max_descent
        self.cursor_x = (self.width - HSTEP) if self.rtl else HSTEP
        self.line = []


# ── emoji helper (Ch 2) ──────────────────────────────────────────────────────

def _is_emoji(c):
    cp = ord(c)
    return (0x1F300 <= cp <= 0x1FAFF or
            0x2600  <= cp <= 0x26FF  or
            0x2700  <= cp <= 0x27BF)


# ── Browser class ────────────────────────────────────────────────────────────

class Browser:
    def __init__(self, rtl=False):
        self.rtl    = rtl
        self.scroll = 0
        self.width  = WIDTH
        self.height = HEIGHT
        self._tokens     = []
        self.display_list = []
        self._emoji_cache = {}

        self.window = tkinter.Tk()
        self.window.title("Mini Browser")

        self.canvas = tkinter.Canvas(
            self.window, width=WIDTH, height=HEIGHT, bg="white"
        )
        self.canvas.pack(fill="both", expand=True)   # Ex 2-3: resizable

        self.window.bind("<Down>",       self.scrolldown)
        self.window.bind("<Up>",         self.scrollup)        # Ex 2-2
        self.window.bind("<MouseWheel>", self.on_mousewheel)   # Ex 2-2
        self.canvas.bind("<Configure>",  self.on_resize)       # Ex 2-3

    # ── loading ──────────────────────────────────────────────────────────────

    def load(self, url):
        try:
            body = url.request()
        except Exception as e:
            print("Load error:", e)
            body = ""

        # Ex 1-5 / view-source: display raw HTML as escaped text
        if url.scheme == "view-source":
            body = (body.replace("&", "&amp;")
                        .replace("<", "&lt;")
                        .replace(">", "&gt;"))

        self._tokens = lex(body)
        self.display_list = Layout(self._tokens, self.width, self.rtl).display_list
        self.draw()

    # ── drawing ──────────────────────────────────────────────────────────────

    def draw(self):
        self.canvas.delete("all")
        for x, y, word, font in self.display_list:
            if y > self.scroll + self.height:
                continue
            if y + VSTEP < self.scroll:
                continue
            screen_y = y - self.scroll

            # Ex 2-5: single-character emoji → image if PNG available
            if len(word) == 1 and _is_emoji(word):
                img = self._emoji_image(word)
                if img:
                    self.canvas.create_image(x, screen_y, image=img, anchor="nw")
                    continue

            self.canvas.create_text(
                x, screen_y, text=word, font=font, anchor="nw", fill="black"
            )

        self._draw_scrollbar()   # Ex 2-4

    def _draw_scrollbar(self):
        """Ex 2-4: blue scrollbar proportional to visible document fraction."""
        if not self.display_list:
            return
        max_y = max(y for _, y, _, _ in self.display_list) + VSTEP
        if max_y <= self.height:
            return
        visible_frac = self.height / max_y
        thumb_h      = max(10, int(self.height * visible_frac))
        thumb_top    = int(self.height * (self.scroll / max_y))
        self.canvas.create_rectangle(
            self.width - 8, thumb_top,
            self.width,     thumb_top + thumb_h,
            fill="blue", outline="",
        )

    # ── scrolling ────────────────────────────────────────────────────────────

    def _max_scroll(self):
        if not self.display_list:
            return 0
        max_y = max(y for _, y, _, _ in self.display_list)
        return max(0, max_y - self.height + VSTEP)

    def scrolldown(self, e):
        self.scroll = min(self.scroll + SCROLL_STEP, self._max_scroll())
        self.draw()

    def scrollup(self, e):
        self.scroll = max(0, self.scroll - SCROLL_STEP)
        self.draw()

    def on_mousewheel(self, e):
        if platform.system() == "Darwin":
            delta = -e.delta * SCROLL_STEP // 3
        else:
            delta = int(-e.delta / 120 * SCROLL_STEP)
        self.scroll = max(0, min(self.scroll + delta, self._max_scroll()))
        self.draw()

    # ── resize (Ex 2-3) ──────────────────────────────────────────────────────

    def on_resize(self, e):
        self.width  = e.width
        self.height = e.height
        self.display_list = Layout(self._tokens, self.width, self.rtl).display_list
        self.draw()

    # ── emoji (Ex 2-5) ───────────────────────────────────────────────────────

    def _emoji_image(self, c):
        if c in self._emoji_cache:
            return self._emoji_cache[c]
        path = os.path.join(EMOJI_DIR, "{:04x}.png".format(ord(c)))
        img  = None
        if os.path.exists(path):
            try:
                img = tkinter.PhotoImage(file=path)
            except Exception:
                pass
        self._emoji_cache[c] = img
        return img


# ── entry point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    rtl  = "--rtl" in sys.argv                          # Ex 2-7
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    raw  = args[0] if args else DEFAULT_URL

    try:
        url = URL(raw)
    except Exception:
        url = URL("about:blank")                        # Ex 2-6

    b = Browser(rtl=rtl)
    b.load(url)
    tkinter.mainloop()
