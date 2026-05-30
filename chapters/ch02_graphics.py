import socket
import ssl
import gzip
import time
import os
import platform
import tkinter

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


# ── Chapter 2: graphics ──────────────────────────────────────────────────────

WIDTH, HEIGHT = 800, 600
HSTEP, VSTEP = 13, 18
SCROLL_STEP = 100

_HERE = os.path.dirname(os.path.abspath(__file__))
EMOJI_DIR = os.path.join(_HERE, "emoji")
DEFAULT_URL = "file://{}/test.html".format(_HERE)


def lex(body):
    """Strip HTML tags and resolve entities, returning plain text."""
    text = ""
    in_tag = False
    i = 0
    while i < len(body):
        c = body[i]
        if c == "<":
            in_tag = True
        elif c == ">":
            in_tag = False
        elif c == "&" and not in_tag:
            end = body.find(";", i)
            if end != -1:
                entity = body[i + 1:end]
                if entity == "lt":
                    text += "<"
                elif entity == "gt":
                    text += ">"
                elif entity == "amp":
                    text += "&"
                else:
                    text += "&"
                i = end
            else:
                text += c
        elif not in_tag:
            text += c
        i += 1
    return text


def layout(text, width=WIDTH, rtl=False):
    """
    Return a display list of (x, y, char) tuples.

    Ex 2-1: newlines advance to the next line with extra vertical spacing.
    Ex 2-7: rtl=True lays text out from right to left.
    """
    display_list = []
    cursor_x = (width - HSTEP) if rtl else HSTEP
    cursor_y = VSTEP

    for c in text:
        # Ex 2-1: treat \n as a paragraph break
        if c == "\n":
            cursor_y += VSTEP * 2
            cursor_x = (width - HSTEP) if rtl else HSTEP
            continue

        display_list.append((cursor_x, cursor_y, c))

        if rtl:
            # Ex 2-7: grow rightward → leftward
            cursor_x -= HSTEP
            if cursor_x < HSTEP:
                cursor_y += VSTEP
                cursor_x = width - HSTEP
        else:
            cursor_x += HSTEP
            if cursor_x >= width - HSTEP:
                cursor_y += VSTEP
                cursor_x = HSTEP

    return display_list


def _is_emoji(c):
    cp = ord(c)
    return (
        0x1F300 <= cp <= 0x1FAFF or
        0x2600  <= cp <= 0x26FF  or
        0x2700  <= cp <= 0x27BF
    )


class Browser:
    def __init__(self, rtl=False):
        self.rtl = rtl
        self.scroll = 0
        self.width = WIDTH
        self.height = HEIGHT
        self._text = ""
        self.display_list = []
        self._emoji_cache = {}  # char -> PhotoImage | None

        self.window = tkinter.Tk()
        self.window.title("Mini Browser")

        # Ex 2-3: fill=both + expand lets the canvas grow with the window
        self.canvas = tkinter.Canvas(
            self.window,
            width=WIDTH,
            height=HEIGHT,
            bg="white",
        )
        self.canvas.pack(fill="both", expand=True)

        self.window.bind("<Down>", self.scrolldown)
        self.window.bind("<Up>",   self.scrollup)       # Ex 2-2: up arrow
        self.window.bind("<MouseWheel>", self.on_mousewheel)  # Ex 2-2: wheel
        self.canvas.bind("<Configure>", self.on_resize)       # Ex 2-3: resize

    # ── loading ──────────────────────────────────────────────────────────────

    def load(self, url):
        # Ex 2-6: invalid URLs land here as about:blank
        try:
            body = url.request()
        except Exception:
            body = ""
        self._text = lex(body)
        self.display_list = layout(self._text, self.width, self.rtl)
        self.draw()

    # ── drawing ──────────────────────────────────────────────────────────────

    def draw(self):
        self.canvas.delete("all")
        for x, y, c in self.display_list:
            if y > self.scroll + self.height:
                continue
            if y + VSTEP < self.scroll:
                continue
            screen_y = y - self.scroll

            # Ex 2-5: emoji rendered as images when PNG files are present
            if _is_emoji(c):
                img = self._emoji_image(c)
                if img:
                    self.canvas.create_image(x, screen_y, image=img, anchor="nw")
                    continue

            self.canvas.create_text(x, screen_y, text=c, anchor="nw", fill="black")

        self._draw_scrollbar()  # Ex 2-4

    def _draw_scrollbar(self):
        """Ex 2-4: blue scrollbar proportional to visible document fraction."""
        if not self.display_list:
            return
        max_y = max(y for _, y, _ in self.display_list) + VSTEP
        if max_y <= self.height:
            return  # whole document fits — no scrollbar needed
        visible_frac = self.height / max_y
        thumb_h = max(10, int(self.height * visible_frac))
        thumb_top = int(self.height * (self.scroll / max_y))
        self.canvas.create_rectangle(
            self.width - 8, thumb_top,
            self.width,     thumb_top + thumb_h,
            fill="blue", outline="",
        )

    # ── scrolling ────────────────────────────────────────────────────────────

    def _max_scroll(self):
        if not self.display_list:
            return 0
        max_y = max(y for _, y, _ in self.display_list)
        return max(0, max_y - self.height + VSTEP)

    def scrolldown(self, e):
        # Ex 2-4: clamp so the last line never scrolls off the top
        self.scroll = min(self.scroll + SCROLL_STEP, self._max_scroll())
        self.draw()

    def scrollup(self, e):
        # Ex 2-2: clamp at zero so we can't scroll above the document
        self.scroll = max(0, self.scroll - SCROLL_STEP)
        self.draw()

    def on_mousewheel(self, e):
        # Ex 2-2: delta sign and scale differ across platforms
        if platform.system() == "Darwin":
            delta = -e.delta * SCROLL_STEP // 3
        else:
            delta = int(-e.delta / 120 * SCROLL_STEP)
        self.scroll = max(0, min(self.scroll + delta, self._max_scroll()))
        self.draw()

    # ── resize ───────────────────────────────────────────────────────────────

    def on_resize(self, e):
        # Ex 2-3: re-layout whenever the canvas changes size
        self.width = e.width
        self.height = e.height
        self.display_list = layout(self._text, self.width, self.rtl)
        self.draw()

    # ── emoji ────────────────────────────────────────────────────────────────

    def _emoji_image(self, c):
        # Ex 2-5: load a 16x16 PNG from emoji/ named by Unicode code point
        if c in self._emoji_cache:
            return self._emoji_cache[c]
        code = "{:04x}".format(ord(c))
        path = os.path.join(EMOJI_DIR, "{}.png".format(code))
        img = None
        if os.path.exists(path):
            try:
                img = tkinter.PhotoImage(file=path)
            except Exception:
                img = None
        self._emoji_cache[c] = img
        return img


# ── entry point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    # Ex 2-7: --rtl flag enables right-to-left layout
    rtl = "--rtl" in sys.argv
    args = [a for a in sys.argv[1:] if not a.startswith("--")]

    raw = args[0] if args else DEFAULT_URL

    # Ex 2-6: fall back to about:blank for malformed URLs
    try:
        url = URL(raw)
    except Exception:
        url = URL("about:blank")

    b = Browser(rtl=rtl)
    b.load(url)
    tkinter.mainloop()
