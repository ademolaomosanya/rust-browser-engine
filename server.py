"""
A tiny web server for the browser.engineering guest book (Chapters 8 & 10).

Run:  python3 server.py        # listens on http://localhost:8000/
Then in the browser:  python3 browser.py http://localhost:8000/

Demonstrates: forms (Ch 8), cookies + sessions + login, CSRF nonce tokens,
XSS escaping, SameSite cookies, and Content-Security-Policy (Ch 10).
"""

import socket
import urllib.parse
import random
import html

ENTRIES = [("Pavel was here", "crashoverride")]

LOGINS = {
    "crashoverride": "0cool",
    "cerealkiller":  "emmanuel",
}

SESSIONS = {}   # token -> session dict


# ── request handling ──────────────────────────────────────────────────────────

def handle_connection(conx):
    req = conx.makefile("b")
    reqline = req.readline().decode("utf8")
    method, url, version = reqline.split(" ", 2)
    assert method in ("GET", "POST")

    headers = {}
    while True:
        line = req.readline().decode("utf8")
        if line == "\r\n" or line == "":
            break
        header, value = line.split(":", 1)
        headers[header.casefold()] = value.strip()

    if "content-length" in headers:
        length = int(headers["content-length"])
        body = req.read(length).decode("utf8")
    else:
        body = None

    # ── Ch 10: per-visitor session token via cookie ──────────────────────────
    if "cookie" in headers:
        token = headers["cookie"][len("token="):]
    else:
        token = str(random.random())[2:]
    session = SESSIONS.setdefault(token, {})

    status, body_out = do_request(session, method, url, headers, body)

    response = "HTTP/1.0 {}\r\n".format(status)
    if "cookie" not in headers:
        response += "Set-Cookie: token={}; SameSite=Lax\r\n".format(token)
    # Ch 10: restrict resource loading to this origin
    csp = "default-src http://localhost:8000"
    response += "Content-Security-Policy: {}\r\n".format(csp)
    response += "Content-Length: {}\r\n".format(
        len(body_out.encode("utf8")))
    response += "\r\n" + body_out
    conx.send(response.encode("utf8"))
    conx.close()


def do_request(session, method, url, headers, body):
    if method == "GET" and url == "/":
        return "200 OK", show_comments(session)
    elif method == "GET" and url == "/login":
        return "200 OK", login_form(session)
    elif method == "POST" and url == "/":
        params = form_decode(body)
        return do_login(session, params)
    elif method == "POST" and url == "/add":
        params = form_decode(body)
        return add_entry(session, params)
    else:
        return "404 Not Found", not_found(url, method)


def form_decode(body):
    params = {}
    for field in (body or "").split("&"):
        if "=" not in field:
            continue
        name, value = field.split("=", 1)
        params[urllib.parse.unquote_plus(name)] = urllib.parse.unquote_plus(value)
    return params


# ── pages ──────────────────────────────────────────────────────────────────────

def show_comments(session):
    out = "<!doctype html>"
    out += "<link rel=stylesheet href=/comment.css>"

    if "user" in session:
        nonce = str(random.random())[2:]   # Ch 10: fresh CSRF nonce per render
        session["nonce"] = nonce
        out += "<h1>Hello, " + html.escape(session["user"]) + "</h1>"
        out += "<form action=add method=post>"
        out += "<p><input name=guest></p>"
        out += "<input name=nonce type=hidden value=" + nonce + ">"
        out += "<p><button>Sign the book!</button></p>"
        out += "</form>"
    else:
        out += "<a href=/login>Sign in to write in the guest book</a>"

    for entry, who in ENTRIES:
        # Ch 10: escape user content to prevent XSS
        out += "<p>" + html.escape(entry)
        out += " <i>by " + html.escape(who) + "</i></p>"

    return out


def login_form(session):
    out = "<!doctype html>"
    out += "<form action=/ method=post>"
    out += "<p>Username: <input name=username></p>"
    out += "<p>Password: <input name=password type=password></p>"
    out += "<p><button>Log in</button></p>"
    out += "</form>"
    return out


def do_login(session, params):
    username = params.get("username", "")
    password = params.get("password", "")
    if username in LOGINS and LOGINS[username] == password:
        session["user"] = username
        return "200 OK", show_comments(session)
    return "401 Unauthorized", \
           "<!doctype html><h1>Invalid password for {}</h1>".format(
               html.escape(username))


def add_entry(session, params):
    # Ch 10: CSRF nonce + auth checks before mutating state
    if "nonce" not in session or params.get("nonce") != session["nonce"]:
        return "401 Unauthorized", "<!doctype html><h1>Bad nonce</h1>"
    if "user" not in session:
        return "401 Unauthorized", "<!doctype html><h1>Not logged in</h1>"
    if "guest" in params and 0 < len(params["guest"]) <= 100:
        ENTRIES.append((params["guest"], session["user"]))
    return "200 OK", show_comments(session)


def not_found(url, method):
    return "<!doctype html><h1>{} {} not found!</h1>".format(
        method, html.escape(url))


# ── entry point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    s = socket.socket(family=socket.AF_INET, type=socket.SOCK_STREAM,
                      proto=socket.IPPROTO_TCP)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("", 8000))
    s.listen()
    print("Serving guest book on http://localhost:8000/")
    while True:
        conx, addr = s.accept()
        handle_connection(conx)
