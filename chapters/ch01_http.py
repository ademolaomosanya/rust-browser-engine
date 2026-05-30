import socket
import ssl
import gzip
import time
import os

# Ex 1-6 & 1-8: module-level connection and response caches
SOCKET_CACHE = {}  # (scheme, host, port) -> (socket, file_obj)
HTTP_CACHE = {}    # url_string -> (expire_time, content)


class URL:
    def __init__(self, url):
        # Ex 1-3: data: URLs embed content directly — no // separator
        if url.startswith("data:"):
            self.scheme = "data"
            self.path = url[5:]
            return

        # Ex 1-5: view-source: wraps any other URL
        if url.startswith("view-source:"):
            self.scheme = "view-source"
            self.inner = URL(url[len("view-source:"):])
            return

        self.scheme, url = url.split("://", 1)
        assert self.scheme in ["http", "https", "file"], \
            "Unknown scheme: {}".format(self.scheme)

        # Ex 1-2: file:// reads from the local filesystem
        if self.scheme == "file":
            self.path = url  # everything after file:// is the path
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
        if self.scheme == "data":
            return "data:" + self.path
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
        # Ex 1-1: HTTP/1.1 + Connection + User-Agent headers
        # Ex 1-9: advertise gzip support
        req = "GET {} HTTP/1.1\r\n".format(self.path)
        req += "Host: {}\r\n".format(self.host)
        req += "Connection: keep-alive\r\n"
        req += "User-Agent: mini-browser/1.0\r\n"
        req += "Accept-Encoding: gzip\r\n"
        req += "\r\n"
        s.send(req.encode("utf8"))

    @staticmethod
    def _read_body(f, headers):
        # Ex 1-9: handle chunked transfer encoding (common with HTTP/1.1)
        if "chunked" in headers.get("transfer-encoding", ""):
            chunks = []
            while True:
                size_line = f.readline().decode("utf8", errors="replace").strip()
                chunk_size = int(size_line, 16)
                if chunk_size == 0:
                    f.readline()  # trailing \r\n after last chunk
                    break
                chunks.append(f.read(chunk_size))
                f.readline()  # \r\n after each chunk
            return b"".join(chunks), True

        # Ex 1-6: read exactly Content-Length bytes so the socket stays usable
        content_length = headers.get("content-length")
        if content_length is not None:
            return f.read(int(content_length)), True

        # No length info — must read until the server closes the connection
        return f.read(), False

    def request(self, redirect_count=0):
        # Ex 1-7: guard against infinite redirect loops
        if redirect_count > 5:
            raise Exception("Too many redirects")

        # Ex 1-3: data: scheme — content is right in the URL
        if self.scheme == "data":
            if "," in self.path:
                _, content = self.path.split(",", 1)
            else:
                content = self.path
            return content

        # Ex 1-2: file: scheme — read from disk
        if self.scheme == "file":
            with open(self.path, "r", encoding="utf8") as fh:
                return fh.read()

        # Ex 1-5: view-source: — delegate to the inner URL
        if self.scheme == "view-source":
            return self.inner.request()

        # Ex 1-8: return cached response if still fresh
        url_str = str(self)
        if url_str in HTTP_CACHE:
            expire_time, cached = HTTP_CACHE[url_str]
            if time.time() < expire_time:
                return cached

        # Ex 1-6: reuse an existing keep-alive socket when available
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
            # Stale cached socket — open a fresh one and retry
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

        # Ex 1-7: follow 3xx redirects, draining any body first
        if 300 <= status < 400:
            self._read_body(f, headers)
            location = headers.get("location", "")
            if location.startswith("/"):
                location = "{}://{}{}".format(self.scheme, self.host, location)
            return URL(location).request(redirect_count + 1)

        body_bytes, reusable = self._read_body(f, headers)

        # Ex 1-6: keep the socket alive only when we know we read all bytes
        if reusable:
            SOCKET_CACHE[cache_key] = (s, f)
        else:
            s.close()
            SOCKET_CACHE.pop(cache_key, None)

        # Ex 1-9: decompress gzip-encoded responses
        if headers.get("content-encoding") == "gzip":
            body_bytes = gzip.decompress(body_bytes)

        content = body_bytes.decode("utf8", errors="replace")

        # Ex 1-8: cache GET 200 responses that carry a max-age directive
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


def show(body):
    in_tag = False
    i = 0
    while i < len(body):
        c = body[i]
        if c == "<":
            in_tag = True
        elif c == ">":
            in_tag = False
        elif c == "&" and not in_tag:
            # Ex 1-4: resolve HTML character entities
            end = body.find(";", i)
            if end != -1:
                entity = body[i + 1:end]
                if entity == "lt":
                    print("<", end="")
                elif entity == "gt":
                    print(">", end="")
                elif entity == "amp":
                    print("&", end="")
                else:
                    print("&", end="")
                i = end  # skip past the closing ;
            else:
                print(c, end="")
        elif not in_tag:
            print(c, end="")
        i += 1


def load(url):
    body = url.request()
    # Ex 1-5: view-source shows raw HTML instead of rendering it
    if url.scheme == "view-source":
        print(body)
    else:
        show(body)


# Ex 1-2: default URL when no argument is given
_HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_URL = "file://{}/test.html".format(_HERE)

if __name__ == "__main__":
    import sys
    target = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_URL
    load(URL(target))
