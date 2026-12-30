"""The web app: a generator page for customers, an admin panel for the print shop.

Two surfaces, deliberately different in what they trust:

* `/` needs no login. A customer picks a material, types sizes, queues them and downloads a template.
  Everything it can do is read materials and draw PDFs.
* `/admin` edits the RULES, so it is gated on a token from the environment. If `PREPRESS_ADMIN_TOKEN`
  is not set the panel refuses to work at all rather than falling back to something guessable — an
  unauthenticated panel that edits print rules is the kind of thing that ships and then bites.

No database: materials live in one JSON file that reloads on change (see materials.py).
"""
import base64
import re
import functools
import hashlib
import io
import json
import logging
import os
import secrets
import threading
import time

from flask import (Flask, Response, jsonify, redirect, render_template, request,
                   send_file)
from urllib.parse import quote
from werkzeug.utils import secure_filename

from . import (demo_artwork, fingerprint, from_template, generate, identify, item, lines, materials, measure,
               messages, named_size, offset, outline, raster, rules, shape, structure)

logger = logging.getLogger(__name__)

app = Flask(__name__)
# A template PDF request carries only JSON; the upload path is the only one that takes bytes.
# 1 GB: flattened flag PDFs routinely pass 64 MB, and the first customer to hit the old cap
# got an HTML 413 the frontend could not parse. The matching errorhandler keeps the answer JSON,
# and takes its number from `_upload_limit_mb` — from 2026-09-02, when the cap was raised to
# 1 GB, until 2026-09-30 it went on saying 512 MB, because the sentence had its own copy.
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024 * 1024
# That gigabyte is for FILES. A JSON body is parsed whole in memory, and the largest real one (a template
# with its outlines, from the admin panel) is a few hundred KB (audit U2, 2026-11-13).
JSON_BODY_MAX_BYTES = 8 * 1024 * 1024


@app.errorhandler(413)
def upload_too_large(_error):
    return jsonify({"error": f"Plik jest za duży — limit to {_upload_limit_mb()} MB. Zmniejsz PDF "
                             "(spłaszczone bitmapy, kompresja) i spróbuj ponownie."}), 413

# ── Mounting under a path, and the optional session gate ─────────────────────
# Both exist for the same situation: this app published behind somebody else's front door rather
# than at the root of its own host. Neither changes anything when unset, which is the standalone
# default the tests and a fresh clone run under.

BASE_PATH_ENV = "PREPRESS_BASE_PATH"
# The shop's session secret. Set it and the endpoints that CHECK a file (`@require_session`) demand
# a signed bearer token; leave it unset and the app is open, as a public tool should be. Templates
# stay public either way — they are what we want every customer to have (customers were bounced to
# a login, 2026-09-02). Pages stay reachable too — the page tells the visitor to log in, which is
# friendlier than a bare 401 from a URL they were given.
SESSION_SECRET_ENV = "PREPRESS_SESSION_SECRET"
# Where an unauthenticated visitor is sent. `{next}` is replaced with the page they wanted.
LOGIN_URL_ENV = "PREPRESS_LOGIN_URL"
# The shops whose pages the design editor may send a customer back to with a saved design
# (`/projekt/<token>?return=<page>`, wordpress/ connector): origins, comma-separated, scheme and
# host exactly. Unset = the editor never leaves this site. An allowlist, not the Referer, because a
# `return` anyone can type is an open redirect wearing the shop's name.
RETURN_ORIGINS_ENV = "PREPRESS_RETURN_ORIGINS"
# Where the issuing app keeps the token in the browser. Its name, not ours — a shop bolting this
# behind an existing login already has a key, and the page has to read the same one.
SESSION_KEY_ENV = "PREPRESS_SESSION_STORAGE_KEY"
# Where a customer sends the checked files. Shop data, like the brand: no address, no button.
ORDER_EMAIL_ENV = "PREPRESS_ORDER_EMAIL"
# The size a PUBLIC upload can be, in MB, when something in front of this app (a CDN, a tunnel) caps
# requests below MAX_CONTENT_LENGTH. Told to the page so a customer hears the limit BEFORE the upload,
# not as a bare 413 after it. Unset: the app's own cap. Requests through an open door (see
# PREPRESS_OPEN_HEADER) are not behind that front, so they get the app's cap too.
PUBLIC_UPLOAD_LIMIT_ENV = "PREPRESS_PUBLIC_UPLOAD_LIMIT_MB"
# Files the customer has ALREADY put on the shop's own file server (an FTP the shop publishes,
# a share) are checked by PATH instead of being uploaded again — the way round a CDN's upload cap.
# `;`-separated roots; the pasted path is resolved FIRST and then tested against a root, so `..`
# cannot walk out, and nothing whose TEXT lies outside the roots is even tested for existence. Unset: no path check.
PATH_ROOTS_ENV = "PREPRESS_PATH_ROOTS"
# What the page tells a customer about where to put the file. Either a whole sentence in
# PREPRESS_PATH_HINT, or just the FTP host and login in ASCII — the sentence is then written here,
# because a Windows .bat hands non-ASCII env values over in the console code page and „hasło"
# arrived as „has┼éo" (2026-09-02).
PATH_HINT_ENV = "PREPRESS_PATH_HINT"
FTP_HOST_ENV = "PREPRESS_FTP_HOST"
FTP_LOGIN_ENV = "PREPRESS_FTP_LOGIN"
# Only artwork is read by path. Anything else on the share — an installer somebody uploaded, a
# spreadsheet — is refused by NAME before a byte of it is read into memory.
PATH_CHECK_EXTENSIONS = {".pdf", ".tif", ".tiff", ".jpg", ".jpeg", ".png"}
# A request header whose PRESENCE means "this came through a door that needs no login" — a LAN
# entry with no login page of its own, say. Name the header here; the proxy must SET it on that
# entry and STRIP it on every public one, because a browser can send any header it likes.
OPEN_HEADER_ENV = "PREPRESS_OPEN_HEADER"
DEFAULT_SESSION_KEY = "session_token"
# The bar at the top of every page. A shop's mark belongs to the shop, so the logo is a URL the
# deployment supplies rather than a file committed here; with none set the bar wears the name.
BRAND_NAME_ENV = "PREPRESS_BRAND_NAME"
BRAND_LOGO_ENV = "PREPRESS_BRAND_LOGO"
BRAND_ICON_ENV = "PREPRESS_BRAND_ICON"
# The shop's own "how to prepare a file" document. A URL for the same reason as the logo: the guide
# is the shop's content — its FTP, its prices, its products — not this project's. Unset = no link.
GUIDE_URL_ENV = "PREPRESS_GUIDE_URL"
# The start page's hero pictures: a directory of the shop's own product cut-outs on a transparent
# ground, configured and never committed, for the same reason as the logo. Any of the three may be
# missing; with none the hero is the column alone.
HERO_DIR_ENV = "PREPRESS_HERO_DIR"
HERO_FILES = {"left": "hero-left.webp", "right": "hero-right.webp", "whole": "hero.webp"}
# Somewhere to say "this person is using the checker", for a shop that wants to know. A URL, so
# the app stays free of anyone's alerting: whatever is listening decides what an alert means.
VISIT_WEBHOOK_ENV = "PREPRESS_VISIT_WEBHOOK"
# One ping per identity per this many minutes. A customer checking eight files is one visit.
VISIT_QUIET_MINUTES = 30
_visit_last = {}
# A file to append what visitors do ON the pages (clicks, script errors, tab hidden/visible), the
# half the access log cannot see. Unset = the pages send nothing and the endpoint writes nothing.
TRACE_LOG_ENV = "PREPRESS_TRACE_LOG"
TRACE_LOG_MAX_BYTES = 20 * 1024 * 1024  # past this the log starts again, the old one kept as .1
# Subjects the issuing app reserves for itself; a token carrying one is not a customer.
RESERVED_SUBJECTS = {"__status_admin__"}


def base_path():
    """The prefix this app is mounted under, without a trailing slash ('' when at the root).

    Read from the proxy's `X-Forwarded-Prefix` first so one process can serve both the LAN root and
    a mounted copy, then from the environment for a fixed deployment.
    """
    forwarded = (request.headers.get("X-Forwarded-Prefix") or "").strip() if request else ""
    if not re.fullmatch(r"(/[\w.-]+)*/?", forwarded):   # it lands in links and unescaped header markup
        forwarded = ""
    return (forwarded or os.environ.get(BASE_PATH_ENV) or "").rstrip("/")


def asset(name):
    """A /static URL stamped with the file's own mtime.

    Flask serves static files with `max-age=14400`, so a browser that opened the page in the last
    four hours keeps its old copy. That is merely stale for CSS; for an ES module it is fatal —
    adding one export to `fabric.js` made every cached visitor's hero throw "does not provide an
    export named 'pointInRing'" and render nothing at all. A changed file gets a new URL here, so
    no cache between here and the customer can serve a version the page was not written for.
    """
    path = os.path.join(os.path.dirname(__file__), "static", name)
    try:
        stamp = int(os.path.getmtime(path))
    except OSError:
        stamp = 0                       # a name we do not ship: let the 404 say so plainly
    return "%s/static/%s?v=%d" % (base_path(), name, stamp)


@app.context_processor
def _inject_base_path():
    """`base` in every template, so a page's own links survive being mounted under a prefix."""
    return {"base": base_path(), "asset": asset,
            "login_url": _login_url(), "gated": _gated(),
            "session_key": _session_key(),
            "order_email": (os.environ.get(ORDER_EMAIL_ENV) or "").strip(),
            "upload_limit_mb": _upload_limit_mb(),
            "path_hint": _path_hint(),
            "brand_name": os.environ.get(BRAND_NAME_ENV) or "prepress-open",
            "brand_logo": os.environ.get(BRAND_LOGO_ENV) or "",
            "brand_icon": os.environ.get(BRAND_ICON_ENV) or "",
            "guide_url": (os.environ.get(GUIDE_URL_ENV) or "").strip(),
            "trace": bool(_trace_log_path())}


def _session_secret():
    return (os.environ.get(SESSION_SECRET_ENV) or "").strip()


def _session_key():
    return os.environ.get(SESSION_KEY_ENV) or DEFAULT_SESSION_KEY


def _login_url():
    return (os.environ.get(LOGIN_URL_ENV) or "").strip()


def _opened_by_proxy():
    header = (os.environ.get(OPEN_HEADER_ENV) or "").strip()
    return bool(header) and bool(request.headers.get(header))


def _gated():
    """Does THIS request have to show a session token?"""
    return bool(_session_secret()) and not _opened_by_proxy()


def _path_hint():
    if not _path_roots():
        return ""
    custom = (os.environ.get(PATH_HINT_ENV) or "").strip()
    if custom:
        return custom
    host = (os.environ.get(FTP_HOST_ENV) or "").strip()
    login = (os.environ.get(FTP_LOGIN_ENV) or "").strip()
    if not host:
        return ""
    who = f", login {login}" if login else ""
    return f"Serwer FTP: {host}{who}, hasło jak w instrukcji „Jak przygotować plik do druku”"


def _path_roots():
    return [root.strip() for root in (os.environ.get(PATH_ROOTS_ENV) or "").split(";")
            if root.strip()]


def _return_url(raw):
    """The shop page the editor may send the customer back to, or '' when `raw` is not on a listed
    origin (RETURN_ORIGINS_ENV). Only http(s), and the origin whole: `https://shop.example` does not
    admit `https://shop.example.evil`."""
    from urllib.parse import urlsplit

    allowed = {origin.strip().rstrip("/").lower()
               for origin in (os.environ.get(RETURN_ORIGINS_ENV) or "").split(",") if origin.strip()}
    parts = urlsplit((raw or "").strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    return raw.strip() if f"{parts.scheme}://{parts.netloc}".lower() in allowed else ""


class PathRefused(ValueError):
    """The pasted path is not a file we may read; the message is for the customer."""


def resolve_shared_path(raw_path):
    """An existing FILE under one of the roots, or raise PathRefused.

    Accepts what a customer is likely to paste: `MERA/baner.pdf`, `MERA\\baner.pdf`, the full
    `ftp://host/MERA/baner.pdf` their client shows, or a full UNC/drive path that already lies under
    a root. The allowlist is applied to the RESOLVED path (symlinks, `..` and drive letters gone).
    """
    text = (raw_path or "").strip().strip('"').strip()
    if not text:
        raise PathRefused("Podaj ścieżkę do pliku.")
    if "://" in text:                                # ftp://host/dir/file → dir/file
        text = text.split("://", 1)[1].split("/", 1)[1] if "/" in text.split("://", 1)[1] else ""
    text = text.replace("/", "\\")
    configured = [os.path.normpath(root) for root in _path_roots()]
    roots = [os.path.realpath(root) for root in configured]
    candidates = [text] + [os.path.join(root, text.lstrip("\\")) for root in roots]
    for candidate in candidates:
        # By its text first: realpath OPENS the path, and a pasted \\host\x would make this server log
        # in to a machine the customer chose (audit U1, 2026-11-13).
        typed = os.path.normcase(os.path.normpath(candidate))
        if not any(typed.startswith(os.path.normcase(root) + os.sep) for root in configured + roots):
            continue
        try:
            real = os.path.realpath(candidate)
        except (OSError, ValueError):
            continue
        inside = any(os.path.normcase(real).startswith(os.path.normcase(root) + os.sep)
                     for root in roots)
        if inside and os.path.isfile(real):
            return real
    raise PathRefused("Nie znajdujemy takiego pliku na naszym serwerze. Sprawdź ścieżkę — "
                      "podaj ją tak, jak widzisz ją w programie FTP, np. MojaFirma/baner.pdf.")


def _upload_limit_mb():
    """The largest upload THIS request's door accepts, in whole megabytes."""
    own = app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024)
    public = (os.environ.get(PUBLIC_UPLOAD_LIMIT_ENV) or "").strip()
    if not public or _opened_by_proxy():
        return own
    try:
        return min(own, int(public))
    except ValueError:
        return own


def session_identity():
    """Who the bearer token says this is, or None. Always None when no secret is configured."""
    secret = _session_secret()
    if not secret:
        return None
    header = request.headers.get("Authorization", "")
    token = header[len("Bearer "):].strip() if header.startswith("Bearer ") else ""
    # A browser NAVIGATION (a template download, the 3D page, the generator) carries no
    # Authorization header and never can; the bar mirrors the session token into a same-origin
    # cookie of the same name so those requests are somebody too — the access log read every
    # download as "anonymous" (Shyeline, 2026-09-03). Same token, same verification.
    if not token:
        token = (request.cookies.get(_session_key()) or "").strip()
    if not token:
        return None
    try:
        import jwt
    except ImportError:                             # pragma: no cover — gate misconfigured
        logger.error("%s is set but PyJWT is not installed; refusing every request",
                     SESSION_SECRET_ENV)
        return None
    try:
        payload = jwt.decode(token, secret, algorithms=["HS256"])
    except Exception as error:                      # noqa: BLE001 — any bad token is just a refusal
        logger.info("session token rejected: %s", error)
        return None
    subject = payload.get("nip") or payload.get("sub")
    if not subject or subject in RESERVED_SUBJECTS:
        return None
    return subject


def require_session(view):
    """Refuse the endpoint unless a valid session token is presented — when a secret is configured.

    Wraps the endpoints that DO something. Deliberately not applied to the pages: a visitor who
    followed a link should meet the page and be told to log in, not a bare JSON 401.
    """
    @functools.wraps(view)
    def guarded(*args, **kwargs):
        if _gated() and not session_identity():
            # A browser NAVIGATION (a pasted or e-mailed link) carries no Authorization header and
            # never can, so handing it raw JSON is a dead end — send it to the login instead.
            # "text/html" spelled out, not `accept_html` — that is also true for the `*/*` this
            # page's own fetch() sends, and a fetch silently following a redirect to the
            # login page reads as success instead of a refusal.
            if _login_url() and "text/html" in request.headers.get("Accept", ""):
                back = quote(base_path() + request.full_path.rstrip("?"), safe="")
                return redirect(_login_url().replace("{next}", back), code=302)
            return jsonify({"error": "Zaloguj się, żeby sprawdzić plik.",
                            "login": _login_url()}), 401
        return view(*args, **kwargs)
    return guarded


def announce_visit(who, page):
    """Tell the configured webhook that someone is using this, at most once per quiet window.

    Fire and forget, on its own thread, wrapped in every guard there is: a shop's alerting being
    down is not a reason a customer cannot check a file.
    """
    url = (os.environ.get(VISIT_WEBHOOK_ENV) or "").strip()
    if not url or not who:
        return
    now = time.time()
    if now - _visit_last.get(who, 0) < VISIT_QUIET_MINUTES * 60:
        return
    _visit_last[who] = now

    def post():
        import urllib.request
        try:
            body = json.dumps({"event": "visit", "who": who, "page": page}).encode()
            request_ = urllib.request.Request(
                url, data=body, headers={"Content-Type": "application/json"})
            urllib.request.urlopen(request_, timeout=5).close()
        except Exception as error:                  # noqa: BLE001 — never the customer's problem
            logger.warning("visit webhook failed: %s", error)

    threading.Thread(target=post, daemon=True).start()


@app.route("/api/session")
def api_session():
    """Whether this caller is logged in — what the pages ask before offering to do anything.

    `?opened=1` means the asker is a page of this app that just loaded, and only then is the answer
    also an arrival worth announcing. Without that distinction a visit could not be told from a
    capability check: another surface may poll this endpoint on every one of its own logins merely
    to decide whether to offer a link here, and announcing that reports customers who never opened
    the checker at all.
    """
    who = session_identity()
    if who and request.args.get("opened"):
        announce_visit(who, request.headers.get("Referer") or "/")
    return jsonify({"gated": _gated(),
                    "authenticated": bool(who) or not _gated(),
                    "login": _login_url()})


def _trace_log_path():
    return (os.environ.get(TRACE_LOG_ENV) or "").strip()


_trace_lock = threading.Lock()


@app.route("/api/trace", methods=["POST"])
def api_trace():
    """Append a page's batch of events to the trace log, one line each: time, who, from where, what.

    Not login-guarded on purpose: a script error before login is exactly the breakage worth seeing.
    Everything is clamped instead of trusted (20 events of 200 characters, whitespace collapsed),
    because this is an open endpoint whose only power is writing lines to one file.
    """
    path = _trace_log_path()
    if not path:                                    # disabled: the body is not even parsed
        return "", 204
    body = request.get_json(silent=True)
    events = body.get("events") if isinstance(body, dict) else None
    if not isinstance(events, list):
        return "", 204
    prefix = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {_caller()} {_client_ip()}"
    lines = "".join(f"{prefix} {' '.join(str(event)[:200].split())}\n" for event in events[:20])
    try:
        with _trace_lock:                           # two threads over the limit would rotate twice
            if os.path.exists(path) and os.path.getsize(path) > TRACE_LOG_MAX_BYTES:
                os.replace(path, path + ".1")
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(lines)
    except OSError as error:
        logger.warning("trace log not written: %s", error)
    return "", 204


# ── Access log ──────────────────────────────────────────────────────────────
# Waitress logs nothing per request, so the console of a public checker stayed blank while
# customers downloaded templates and ran checks. One line per request: who (the session's
# NIP, or the door), from where, what, how it went, how long. Static assets are left out.

def _client_ip():
    """The real client behind the proxies, for the logs only: Cloudflare's CF-Connecting-IP when a Cloudflare
    tunnel is in front (behind it, X-Forwarded-For names only the tunnel's own loopback hop), else the first
    hop of X-Forwarded-For, else the socket. Used for nothing but log lines, so a forged value costs nothing."""
    forwarded = request.headers.get("CF-Connecting-IP") or request.headers.get("X-Forwarded-For", "")
    return forwarded.split(",")[0].strip() or request.remote_addr or "-"


@app.before_request
def _start_clock():
    request._started = time.perf_counter()
    if request.mimetype == "application/json" and (request.content_length or 0) > JSON_BODY_MAX_BYTES:
        return jsonify({"error": "Request body too large."}), 413


@app.after_request
def _access_log(response):
    # The trace posts every 2 s per open tab; its own file says everything, here it is only noise.
    if not request.path.startswith(f"{base_path()}/static/") and request.endpoint != "api_trace":
        elapsed_ms = (time.perf_counter() - getattr(request, "_started", time.perf_counter())) * 1000
        logger.info("%s %s %s %s %d %.0fms", _client_ip(), _caller(), request.method,
                    request.full_path.rstrip("?"), response.status_code, elapsed_ms)
    return response


ADMIN_TOKEN_ENV = "PREPRESS_ADMIN_TOKEN"
MAX_QUEUE_ITEMS = 50


def admin_token():
    return (os.environ.get(ADMIN_TOKEN_ENV) or "").strip()


def require_admin(view):
    """Fail closed: no configured token means the panel is unavailable, not open."""
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        expected = admin_token()
        if not expected:
            return jsonify({"error": f"Admin panel is disabled: set {ADMIN_TOKEN_ENV} and restart."}), 503
        body = request.get_json(silent=True)
        supplied = request.headers.get("X-Admin-Token") or (body.get("token", "") if isinstance(body, dict) else "")
        # Constant-time compare so a wrong token cannot be found a character at a time.
        import hmac
        if not hmac.compare_digest(str(supplied), expected):
            return jsonify({"error": "Wrong admin token."}), 403
        return view(*args, **kwargs)
    return wrapped


# ── Customer surface ────────────────────────────────────────────────────────

@app.route("/szablony")
def generator_page():
    return render_template("generator.html", materials=materials.load())


@app.route("/api/materials")
def api_materials():
    """Public on purpose: a customer choosing a material should see the rules it imposes."""
    return jsonify({"materials": materials.load()})


def _resolve_from_request(payload):
    material = materials.get(str(payload.get("material", "")))
    if not material:
        raise item.ItemError(messages.notice("unknown_material"))
    unit = payload.get("unit", "mm")
    width = item.parse_dimension(payload.get("width"), unit)
    height = item.parse_dimension(payload.get("height"), unit)
    return item.resolve(material, width, height, label=payload.get("label", ""),
                        scale=payload.get("scale") or None,
                        finishing=item.finishing_from_request(payload))


def _refusal(error):
    """An ItemError as JSON: the CODE for the caller to branch on, plus the shop's own wording."""
    return jsonify(_refusal_payload(error)), 400


def _refusal_payload(error):
    overrides = materials.load_messages()
    code = error.notice["code"]
    return {"code": code, "error": messages.render(code, error.notice.get("values"), overrides)}


@app.route("/api/resolve", methods=["POST"])
def api_resolve():
    """What the boxes WILL be, so the page can show them before anything is downloaded."""
    try:
        resolved = _resolve_from_request(request.get_json(silent=True) or {})
    except item.ItemError as error:
        return _refusal(error)
    overrides = materials.load_messages()
    return jsonify({"item": resolved, "page_mm": item.page_size_mm(resolved),
                    "describe": item.describe(resolved),
                    # Rendered here rather than in the browser: the wording is the shop's, and the
                    # page should not need a copy of it.
                    "notices": messages.render_all(resolved["notices"], overrides)})


@app.route("/api/template", methods=["POST"])
def api_template():
    """The queue → one multipage PDF."""
    payload = request.get_json(silent=True) or {}
    queue = payload.get("items") or []
    if not queue:
        return jsonify({"error": "Queue is empty."}), 400
    if len(queue) > MAX_QUEUE_ITEMS:
        return jsonify({"error": f"At most {MAX_QUEUE_ITEMS} items per download."}), 400
    try:
        resolved = [_resolve_from_request(entry) for entry in queue]
        pdf_bytes = generate.build_pdf(resolved)
    except item.ItemError as error:
        return _refusal(error)
    name = "szablon.pdf" if len(resolved) == 1 else f"szablony-{len(resolved)}.pdf"
    return send_file(io.BytesIO(pdf_bytes), mimetype="application/pdf",
                     as_attachment=True, download_name=name)


@app.route("/")
@app.route("/plik")
def check_page():
    """The customer check: drop a file, read the verdict, watch it on the flag.

    The landing page (`/`) and /plik are the same page: /plik is where the login sends a customer
    back to with the file they dropped, and the address older links and e-mails carry. Not
    /sprawdz, because a shop mounts the whole app under a word of its own and a mount called
    /sprawdz would serve this at /sprawdz/sprawdz. The template generator lives at /szablony."""
    return render_template("sprawdz.html", hero=_hero_pictures())


def _hero_file(slot):
    directory = (os.environ.get(HERO_DIR_ENV) or "").strip()
    path = os.path.join(directory, HERO_FILES[slot]) if directory else ""
    return path if path and os.path.isfile(path) else None


def _hero_pictures():
    """{slot: url} for the hero pictures the shop has configured, stamped like `asset()`."""
    return {slot: "%s/hero/%s?v=%d" % (base_path(), slot, int(os.path.getmtime(_hero_file(slot))))
            for slot in HERO_FILES if _hero_file(slot)}


@app.route("/hero/<slot>")
def hero_picture(slot):
    path = _hero_file(slot) if slot in HERO_FILES else None
    if not path:
        return jsonify({"error": "Nie ma takiego obrazu."}), 404
    return send_file(path, mimetype="image/webp", max_age=14400)


@app.route("/model/<token>")
def model_page(token):
    """The 3D preview of one template. Public, like the sheet download beside it."""
    template = materials.get_template(token)
    if not template:
        return jsonify({"error": "Nie znamy takiego szablonu — odśwież stronę."}), 404
    # A template with a 3D model of its own (admin „Modele 3D") is shown as that model wearing the
    # page; everything else is the flag scene built from the outline. Same URL, same `?bare`,
    # `?embed`, `?design`, `?shot` and postMessage contract, so the pages that embed it need not know.
    page = "model3d_glb.html" if _has_model(token) else "model3d.html"
    design = request.args.get("design")
    finished = _finished_mm(template)
    return render_template(page, token=token,
                           name=template.get("name") or token,
                           # `bare` strips ALL chrome for the hero; `embed` keeps the legend
                           # and controls but drops the header — the check page's inspectable frame.
                           bare=request.args.get("bare") == "1",
                           embed=request.args.get("embed") == "1",
                           design_back=bool(design and (_recall_upload(design) or {}).get("back_png")),
                           kind=template.get("kind") or "",
                           size_label=f"{round(finished[0] / 10)} × {round(finished[1] / 10)} cm" if finished else "")


def _has_model(token):
    path = materials.source_path(token, suffix=materials.MODEL_SUFFIX)
    return bool(path and os.path.isfile(path))


def _shows_model(template):
    """Whether /model/<token> is a true picture of this product. A sheet of panels has no 3D flag to
    wear it — unless it has a model of its own; without one the flag-scene fallback put a balloon's
    siatka on a flag on /sprawdz (2026-11-10)."""
    return template.get("kind") != "sheet" or _has_model(template.get("token"))


@app.route("/api/templates/<token>/model.glb")
def api_template_model_file(token):
    """The template's 3D model. Revalidated on every load (ETag) rather than cached for a day: a
    re-imported model replaces the file in place, under the same URL."""
    path = materials.source_path(token, suffix=materials.MODEL_SUFFIX)
    if not path or not os.path.isfile(path):
        return jsonify({"error": "Ten szablon nie ma modelu 3D."}), 404
    return send_file(path, mimetype="model/gltf-binary", max_age=0, conditional=True)


@app.route("/api/templates/<token>/model")
def api_template_model(token):
    """How the model wears the page: the stored map, and the page's boxes the automatic fit lays the
    model's faces on. Per token, like `/shape` — the boxes are the lines the PDF one click away draws."""
    template = materials.get_template(token)
    if not template or not _has_model(token):
        return jsonify({"error": "Ten szablon nie ma modelu 3D."}), 404
    return jsonify({"name": template.get("name") or token,
                    "page_mm": template.get("page_mm"),
                    "map": template.get("model_map") or {"faces": []},
                    "boxes": _page_boxes(template),
                    "glb": f"{base_path()}/api/templates/{token}/model.glb"})


def _page_boxes(template):
    """The page's printed regions as [left, top, right, bottom] in page FRACTIONS, top down (the glTF
    texture frame model-map.js fits in): every cut outline's box and every named face's box, or the
    whole page when the page is its own cut."""
    page_w, page_h = (float(v) for v in template.get("page_mm") or (1, 1))
    boxes = []
    for entry in template.get("outlines") or []:
        if lines.defines_trim(entry.get("type")) and entry.get("origin_mm"):
            x, y = entry["origin_mm"]
            boxes.append((x, y, x + float(entry["width_mm"]), y + float(entry["height_mm"])))
    for face in template.get("faces") or []:
        box = face.get("box_mm") or []
        if len(box) == 4:
            boxes.append(tuple(float(v) for v in box))
    fractions = []
    for x0, y0, x1, y1 in boxes:                 # PDF frame, y up → fractions, v down
        box = [round(x0 / page_w, 5), round(1 - y1 / page_h, 5), round(x1 / page_w, 5), round(1 - y0 / page_h, 5)]
        if box not in fractions:
            fractions.append(box)
    return fractions or [[0.0, 0.0, 1.0, 1.0]]


# A printed banner, mesh or rigid board at the ordered size, on what such a print stands on
# (templates/scene.html, static/print-scene-rules.js). Sizes are clamped here and again in the page:
# the URL comes from a shop's product page, and a 1 km banner is not a scene, it is a hang.
SCENE_KINDS = {"baner": "Baner", "siatka": "Siatka mesh", "plyta": "Płyta"}
SCENE_SIZE_MM = (100, 20000)
SCENE_THICKNESS_MM = (0.3, 30.0)
SCENE_EYELET_MM = (100, 500)


def _scene_number(name, bounds, default):
    try:
        value = float(request.args.get(name, default))
    except (TypeError, ValueError):
        return default
    if value != value:                              # NaN
        return default
    return min(max(value, bounds[0]), bounds[1])


@app.route("/scena/<kind>")
def print_scene(kind):
    """`?w=&h=` mm, `&t=` board thickness mm, `&sides=2` printed both sides, `&oczka=` eyelet pitch mm,
    `&label=` the demo print's wording, `&design=` a saved design to wear (/api/wiz/scena/<kind>);
    `?bare`, `?embed`, `?shot` as on /model/<token>."""
    if kind not in SCENE_KINDS:
        return jsonify({"error": "Nie znamy takiej sceny."}), 404
    board = kind == "plyta"
    cfg = {"kind": kind, "title": SCENE_KINDS[kind],
           "w": _scene_number("w", SCENE_SIZE_MM, 1000 if board else 3000),
           "h": _scene_number("h", SCENE_SIZE_MM, 700 if board else 1000),
           "t": _scene_number("t", SCENE_THICKNESS_MM, 5.0),
           "sides": 2 if request.args.get("sides") == "2" else 1,
           "oczka": _scene_number("oczka", SCENE_EYELET_MM, 500),
           "label": (request.args.get("label") or "")[:40]}
    design = request.args.get("design") or ""
    return render_template("scene.html", cfg=cfg,
                           design_back=bool(design and (_recall_upload(design) or {}).get("back_png")),
                           bare=request.args.get("bare") == "1",
                           embed=request.args.get("embed") == "1")


@app.route("/podglad-hero")
def hero_preview():
    """A LAYOUT preview of the two-layer hero, for settling how it should look before it is one.

    Scaffolding only: the animation on it is the 3D template page in an iframe — exactly the one a
    real hero would embed — so there is no second copy of the animation here to drift out of step
    with the original. What the page exists to answer is the question that cannot be settled in the
    abstract: how far the cut cloth may hang past the hero band and over the copy below it. Hence
    the sliders, and hence the fact that nothing here is wired into the landing page.
    """
    return render_template("hero_preview.html")


# A directory of finished 3D product models (.glb), for products whose shape no flat template can
# describe — a pneumatic tent is a sewn object, not an outline. Configured, never committed: the
# models are a shop's own renders, for the same reason its die library is data this code loads
# rather than content shipped with it.
MODELS_DIR_ENV = "PREPRESS_MODELS_DIR"
_MODEL_SUFFIX = ".glb"


def _models_dir():
    return (os.environ.get(MODELS_DIR_ENV) or "").strip()


def _model_file(name):
    """The .glb this name refers to, or None.

    Refuses anything that is not a plain filename, so a request cannot walk out of the configured
    directory and read the disk.
    """
    directory = _models_dir()
    if not directory or not name.endswith(_MODEL_SUFFIX):
        return None
    if os.path.basename(name) != name:
        return None
    path = os.path.join(directory, name)
    return path if os.path.isfile(path) else None


@app.route("/produkt3d")
def product_models_page():
    """Every configured product model as a list of links; empty when none are configured."""
    directory = _models_dir()
    try:
        names = sorted(entry for entry in os.listdir(directory)
                       if entry.endswith(_MODEL_SUFFIX)) if directory else []
    except OSError as error:                        # noqa: BLE001 — a bad path is not a 500
        logger.warning("models directory %r unreadable: %s", directory, error)
        names = []
    return render_template("product3d.html", models=names, model=None, bare=False)


@app.route("/produkt3d/<name>")
def product_model_page(name):
    if not _model_file(name):
        return jsonify({"error": "Nie znamy takiego modelu."}), 404
    return render_template("product3d.html", models=[], model=name,
                           bare=request.args.get("bare") == "1")


@app.route("/api/models/<name>")
def api_model_file(name):
    """The .glb itself. Cached for a day: a model runs to tens of megabytes, and a designer's new
    export arrives under a new filename rather than replacing one in place."""
    path = _model_file(name)
    if not path:
        return jsonify({"error": "Nie znamy takiego modelu."}), 404
    return send_file(path, mimetype="model/gltf-binary", max_age=86400)


@app.route("/api/templates/<token>/shape")
def api_template_shape(token):
    """The template's geometry as flat polylines, for the 3D scene.

    Disclosure note, because the customer list deliberately does NOT publish outlines: this is not
    a new leak. The PDF one click away literally DRAWS these same lines — brutto, netto and safe —
    so the shape endpoint hands out exactly what the sheet already does, in a form a mesh can eat.
    What stays unpublished is the list-wide dump: geometry is per-token, like the PDF.
    """
    template = materials.get_template(token)
    if not template:
        return jsonify({"error": "Nie znamy takiego szablonu — odśwież stronę."}), 404
    try:
        drawing, _notes = from_template.derive(template)
    except from_template.TemplateError as error:
        return jsonify({"error": str(error)}), 409

    def polylines(entries):
        return [[[round(x, 2), round(y, 2)] for x, y in offset.flatten(entry)]
                for entry in entries or []]

    # The mast, from the shop's 2026 price list (Flagi i akcesoria, pages 3-7) rather than eyeballed: the
    # Standard mast is the finished height + 400 mm for every Vento size (220->260, 270->310,
    # 370->410, 480->520, and the Drops 175->215 ... 430->470) and + 500 mm for the Regulars
    # (220->270, 280->330, 380->430). Finished = page - 200 mm on both axes, the same key the
    # sticker sheets already use.
    page_mm = template.get("page_mm") or [0, 0]
    finished_height_mm = max(float(page_mm[1]) - VENTO_FINISHED_INSET_MM, 0.0)
    is_regular = "regular" in (template.get("name") or "").lower()
    mast_mm = finished_height_mm + (500.0 if is_regular else 400.0)

    # The ground base is a SQUARE, sized per flag size (the shop's price list, 2026-08-27): the number
    # on the sheet is the DIAGONAL, so the side is d/sqrt(2). Keyed on the size letter in the
    # template name; S is the safe floor when no letter is found.
    base_by_size = {"S": (415.0, 4), "M": (485.0, 6), "L": (515.0, 8), "XL": (670.0, 12)}
    size_letter = next((letter for letter in ("XL", "S", "M", "L")
                        if re.search(rf"\b{letter}\b", template.get("name") or "")), "S")
    base_diagonal_mm, base_weight_kg = base_by_size[size_letter]

    # HOW the flag is folded, sewn and hung — read from the template's own sewn sides, not
    # guessed from its name. A side sewn >= 60 mm is a TUNNEL (a 30 mm hem is finishing, not a
    # sleeve): top-only means a hung flag (mast + crossarm), a left tunnel means the Vento winder
    # family, and Regular stays keyed on its name because its hardware differs, not its sewing.
    sewn_sides = template.get("sewn_sides_mm") or {}
    tunnel_sides = {side for side, value in sewn_sides.items() if float(value or 0) >= 60.0}
    if is_regular:
        construction = "rigid"
    elif tunnel_sides == {"top"}:
        construction = "top"
    else:
        construction = "winder"

    return jsonify({
        "name": template.get("name") or token,
        "page_mm": template.get("page_mm"),
        "mast_mm": mast_mm,
        # 1 = one-sided with mirror show-through: the BACK renders the front mirrored (and dimmed).
        # 2 = a true double-sided flag whose back is its own graphic, never a mirror. The 3D scene
        # keys on THIS field — the name says the same thing, but names are for people.
        "sides": template.get("sides") or 1,
        "base": {"side_mm": round(base_diagonal_mm / 2 ** 0.5, 1),
                 "weight_kg": base_weight_kg},
        "construction": construction,
        "sewn_sides_mm": sewn_sides,
        # Regular is different HARDWARE, not just a different shape: rigid aluminium pole and a
        # rigid arm, tunnel sewn as a full sleeve (not folded in half). The 3D scene keys wind
        # behaviour on this — a Regular flag moves only near its free corner.
        "rigid": is_regular,
        "netto": polylines(drawing.get("netto")),
        # The VISIBLE fabric. The tunnel element between the hem cut and the body cut is folded in
        # half and sewn onto the corpus (shop rule, 2026-08-26) — it wraps the mast as the sleeve —
        # so a model that renders the hem ring as flat cloth draws a flap that does not exist.
        # The corpus is the outline flagged as the safe base; absent on single-cut templates,
        # where the one cut line IS the fabric.
        "corpus": polylines([shape.deserialise(o)
                             for o in (template.get("outlines") or [])
                             if o.get("safe_base")][:1]),
        "safe": polylines(drawing.get("safe")),
        "brutto": polylines(drawing.get("brutto")),
        # Optional, and deployment data rather than anything this repo ships: the shape to CUT
        # when this template cannot be cut from another one at its true size. A Drop is not a
        # trimmed feather flag — part of it falls outside — so the animation cuts a shape that
        # does fit and then transforms that into the real outline. Absent for every template that
        # nests as it is, which is nearly all of them.
        "transform": [[round(float(x), 2), round(float(y), 2)]
                      for x, y in (template.get("transform_ring_mm") or [])],
    })


# A demo artwork raster, for the 3D scene to wear on the marketing hero and for testing the
# texture path before an upload page exists. Configured, never hardcoded to one shop's disk: unset
# means the scene simply shows bare cloth.
DEMO_ARTWORK_ENV = "PREPRESS_DEMO_ARTWORK"
_demo_artwork_cache = {}                            # {stamp: png} per template and label, oldest out first
_demo_artwork_lock = threading.Lock()
_DEMO_ARTWORK_CACHE_SLOTS = 32


def _demo_artwork_png(stamp, render):
    """The PNG for `stamp`, rendered at most once per slot. A one-slot cache shared by 8 threads
    handed request A request B's picture under A's ETag when two catalogue shots rendered at once."""
    with _demo_artwork_lock:
        png = _demo_artwork_cache.get(stamp)
    if png is None:
        png = render()
        with _demo_artwork_lock:
            while len(_demo_artwork_cache) >= _DEMO_ARTWORK_CACHE_SLOTS:
                _demo_artwork_cache.pop(next(iter(_demo_artwork_cache)))
            _demo_artwork_cache[stamp] = png
    return png


@app.route("/api/demo-artwork.jpg")
def api_demo_artwork():
    """One rasterised page of the configured demo artwork, as a texture.

    Cached in memory after the first render: it is the same bytes for every visitor, and a 3 m flag
    at texture resolution costs about a second of pypdfium2 that nobody should pay twice.
    """
    # Asked for a TEMPLATE's demo: drawn inside that template's own safe outline, so the hero never
    # wears detail in the keep-out ring of the page that offers to catch exactly that. Cached per
    # template and per store version; falls through to the bundled file when the template is gone.
    token = (request.args.get("token") or "").strip()
    template = materials.get_template(token) if token else None
    # `label`: the variant's name in place of the wordmark, without the credit — a shop's catalogue
    # shot of each template (model3d `?shot=1&label=`). Short, so it fits the run the layout gives it.
    label = (request.args.get("label") or "").strip().upper()[:24]
    if template:
        stamp = f"{token}:{label}:{os.path.getmtime(materials.DEFAULT_STORE) if os.path.exists(materials.DEFAULT_STORE) else 0}"
        etag = f'"demo-{abs(hash(stamp))}"'
        if request.headers.get("If-None-Match") == etag:
            return Response(status=304, headers={"ETag": etag, "Cache-Control": "no-cache"})
        def render():
            pdf = demo_artwork.build_pdf(template, label, "") if label else demo_artwork.build_pdf(template)
            return shape.render_preview(pdf, 0, max_pixels=2800)
        try:
            png = _demo_artwork_png(stamp, render)
        except (demo_artwork.DemoError, from_template.TemplateError) as error:
            logger.info("demo artwork for %s not drawable: %s", token, error)
            template = None                         # bare cloth beats a wrong picture
        except Exception as error:                  # noqa: BLE001 — a demo is decoration
            logger.warning("demo artwork render failed for %s: %s", token, error)
            template = None
        if template:
            return Response(png, mimetype="image/png", headers={"Cache-Control": "no-cache", "ETag": etag})
    bundled = os.path.join(app.static_folder, "demo-artwork.pdf")
    source = os.environ.get(DEMO_ARTWORK_ENV, "").strip() or bundled
    if not os.path.exists(source):
        return jsonify({"error": "Nie skonfigurowano przykładowej grafiki."}), 404
    try:
        stamp = os.path.getmtime(source)
    except OSError:
        stamp = 0
    # no-cache + ETag, not max-age: the browser re-asks on every load and gets a 304 while the
    # file is unchanged — a swapped demo shows up on a PLAIN reload instead of hiding behind an
    # hour of max-age (the owner had to hard-reload to see the new artwork).
    etag = f'"demo-{int(stamp)}"'
    if request.headers.get("If-None-Match") == etag:
        return Response(status=304, headers={"ETag": etag, "Cache-Control": "no-cache"})
    def render_bundled():
        with open(source, "rb") as handle:
            return shape.render_preview(handle.read(), 0, max_pixels=2800)
    try:
        png = _demo_artwork_png(f"{source}:{stamp}", render_bundled)
    except Exception as error:                      # noqa: BLE001 — a bad demo file is not a 500
        logger.warning("demo artwork render failed for %s: %s", source, error)
        return jsonify({"error": "Nie udało się wyrenderować przykładowej grafiki."}), 500
    return Response(png, mimetype="image/png", headers={"Cache-Control": "no-cache", "ETag": etag})


@app.route("/api/templates/<token>/pdf")
def api_template_pdf(token):
    """The customer's sheet for one imported template.

    Public, like the generator: a template is the thing we WANT every customer to have, and the login
    guards the check, not the download (customers were bounced to /status for a sheet, 2026-09-02).
    """
    template = materials.get_template(token)
    if not template:
        return jsonify({"error": "Nie znamy takiego szablonu — odśwież stronę."}), 404
    try:
        pdf_bytes = from_template.build_pdf(template)
    except from_template.TemplateError as error:
        # A template the shop saved but that cannot be drawn is the SHOP's problem to fix, and the
        # customer should be told plainly rather than handed a broken sheet.
        return jsonify({"error": str(error)}), 409
    # "Play A.pdf" told a customer nothing (2026-09-02): the sheet is named in full, with the
    # finished size in centimetres, the unit flags are ordered in.
    name = (template.get("name") or token).replace("/", "-")
    finished = _finished_mm(template) or []
    # A sheet of panels at 1:N has no one finished size: „Balon Flash 47x22 cm" named a 4 m balloon (2026-10-23).
    if len(finished) == 2 and template.get("kind") != "sheet":
        name += f" {round(finished[0] / 10)}x{round(finished[1] / 10)} cm"
    return send_file(io.BytesIO(pdf_bytes), mimetype="application/pdf",
                     as_attachment=True, download_name=f"{name}.pdf")


# ── Uploads held for a re-check ─────────────────────────────────────────────
# A customer who picks a different template or material should not send a 600 MB file again. The
# bytes are held in MEMORY for a while, keyed by a token the check response carries — memory, not
# disk, because the check page promises the file never touches the disk here, and the check already
# holds the whole file in memory anyway. One global cap keeps a busy hour from eating the machine;
# the oldest upload goes first.
UPLOAD_HOLD_SECONDS = 30 * 60
UPLOAD_HOLD_MAX_BYTES = 1536 * 1024 * 1024    # ponytail: one global cap; per-caller caps if abused
_held_uploads = {}                              # token -> {"data", "filename", "expires"}
_held_lock = threading.Lock()


def _caller():
    """Who is asking, for the access log: the session subject, or the door they came through."""
    return session_identity() or ("open-door" if _opened_by_proxy() else "anonymous")


def _remember_upload(data, filename, shared=False, back_png=None):
    """Hold these bytes for a re-check; returns the token the page sends back.

    The owner is the session subject, or the LAN door the bytes came through: a held upload may then
    be recalled only by the same caller, so a leaked token never hands one customer another's file.
    `shared` is a design saved in the editor: its link is made to be sent to someone else and opened
    from another door (saved on the LAN, opened on the public address — Shyeline 2026-11-17), so it
    has no owner and the 16-byte token itself is the key, as for any share link. `back_png` is the
    back side's picture of a design that has one (/api/wiz)."""
    now = time.time()
    owner = None if shared else session_identity() or ("open-door" if _opened_by_proxy() else None)
    with _held_lock:
        for stale in [t for t, held in _held_uploads.items() if held["expires"] < now]:
            del _held_uploads[stale]
        while _held_uploads and (sum(_held_size(h) for h in _held_uploads.values())
                                 + len(data) + len(back_png or b"") > UPLOAD_HOLD_MAX_BYTES):
            oldest = min(_held_uploads, key=lambda t: _held_uploads[t]["expires"])
            del _held_uploads[oldest]
        token = secrets.token_urlsafe(16)
        _held_uploads[token] = {"data": data, "filename": filename, "owner": owner,
                                "back_png": back_png, "expires": now + UPLOAD_HOLD_SECONDS}
    return token


def _held_size(held):
    return len(held["data"]) + len(held.get("back_png") or b"")


def _recall_upload(token):
    """The held upload for this token, its clock restarted — or None when it is gone. A saved design
    that left memory is read back from the designs folder, when the shop configured one."""
    now = time.time()
    with _held_lock:
        held = _held_uploads.get(token)
        if held and held["expires"] < now:
            del _held_uploads[token]
            held = None
        if held:
            held["expires"] = now + UPLOAD_HOLD_SECONDS
    held = held or _kept_design(token)
    if held and held["owner"] and held["owner"] != _caller():
        return None                                  # somebody else's upload: as if it never existed
    return held


# ── Saved designs kept on disk ──────────────────────────────────────────────
# A design link (`/model/<token>?design=<held>`) is something people send to each other, and 30
# minutes of memory killed every one of them (Shyeline 2026-11-17). Opt-in by PREPRESS_DESIGNS_DIR:
# only what the EDITOR saved (a PDF) or the picture /api/wiz drew (PNGs, `<held>.back.png` for a
# back) is written, never a file uploaded for a check — that promise stands.
DESIGNS_DIR_ENV = "PREPRESS_DESIGNS_DIR"
DESIGN_KEEP_SECONDS = 30 * 24 * 3600
DESIGNS_DIR_MAX_BYTES = 2 * 1024 * 1024 * 1024      # the save route is public: the oldest go first
_HELD_TOKEN = re.compile(r"[A-Za-z0-9_-]{16,64}")   # the token becomes a file name


def _designs_dir():
    return (os.environ.get(DESIGNS_DIR_ENV) or "").strip()


BACK_SUFFIX = ".back.png"


def _is_pdf(data):
    return data[:5] == b"%PDF-"


def _keep_design(held, data, filename, back_png=None):
    """Write a saved design (an editor PDF, or a wiz front PNG with its optional back) beside its
    file name, and drop what is too old or over the cap."""
    folder = _designs_dir()
    if not folder:
        return
    try:
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, held)
        with open(path + (".pdf" if _is_pdf(data) else ".png"), "wb") as handle:
            handle.write(data)
        if back_png:
            with open(path + BACK_SUFFIX, "wb") as handle:
                handle.write(back_png)
        with open(path + ".json", "w", encoding="utf-8") as handle:
            json.dump({"filename": filename}, handle)
        # One entry per design: its front file. `<held>.back.png` has a dot in its stem, so it rides along.
        kept = sorted((entry for entry in os.scandir(folder)
                       if os.path.splitext(entry.name)[1] in (".pdf", ".png")
                       and "." not in os.path.splitext(entry.name)[0]),
                      key=lambda entry: entry.stat().st_mtime, reverse=True)
        total, oldest_allowed = 0, time.time() - DESIGN_KEEP_SECONDS
        for entry in kept:
            stem = os.path.splitext(entry.path)[0]
            back = stem + BACK_SUFFIX
            total += entry.stat().st_size + (os.path.getsize(back) if os.path.exists(back) else 0)
            if entry.stat().st_mtime < oldest_allowed or total > DESIGNS_DIR_MAX_BYTES:
                for companion in (entry.path, stem + ".json", back):
                    if os.path.exists(companion):
                        os.remove(companion)
    except OSError as error:                         # the design still lives its 30 minutes in memory
        logger.warning("design %s not kept on disk: %s", held, error)


def _kept_design(token):
    """A design from the designs folder, shaped like a held upload — or None."""
    folder = _designs_dir()
    if not folder or not _HELD_TOKEN.fullmatch(token or ""):
        return None
    path = os.path.join(folder, token)
    front = path + ".pdf" if os.path.exists(path + ".pdf") else path + ".png"
    try:
        if os.path.getmtime(front) < time.time() - DESIGN_KEEP_SECONDS:
            return None
        with open(path + ".json", encoding="utf-8") as handle:
            kept = json.load(handle)
        with open(front, "rb") as handle:
            data = handle.read()
        back_png = None
        if os.path.exists(path + BACK_SUFFIX):
            with open(path + BACK_SUFFIX, "rb") as handle:
                back_png = handle.read()
        return {"data": data, "filename": kept["filename"], "owner": None, "back_png": back_png}
    except (OSError, ValueError, KeyError):
        return None


# ── The design editor: step 3 of the loop, in the browser (ROADMAP „Step 3: the design editor") ────
# The sheet rasterised at this long edge is the editor's canvas; the design comes back as that grid
# painted, and design.compose_pdf makes it the filled template page, held like a re-check upload.
DESIGN_SHEET_LONG_EDGE_PX = 2048
DESIGN_ARTWORK_MAX_BYTES = 24 * 1024 * 1024
DESIGN_TEXTURE_LONG_EDGE_PX = 2800              # as the demo artwork the 3D scene wears (api_demo_artwork)


@app.route("/projekt/<token>")
def design_page(token):
    """The editor on one template's sheet. Public, like the sheet itself: designing on the template
    is what we want every customer to do; the login guards the check, as everywhere."""
    template = materials.get_template(token)
    if not template:
        return jsonify({"error": "Nie znamy takiego szablonu — odśwież stronę."}), 404
    return render_template("design.html", token=token, name=template.get("name") or token,
                           page_mm=template.get("page_mm") or [0, 0],
                           show_model=_shows_model(template),
                           return_url=_return_url(request.args.get("return")))


@app.route("/api/templates/<token>/sheet.png")
def api_template_sheet(token):
    """The customer sheet as a picture: the editor's background and its pixel grid. `?side=2`: a
    two-sided sheet's TYŁ page, which a 3D model's back wears."""
    from . import design

    template = materials.get_template(token)
    if not template:
        return jsonify({"error": "Nie znamy takiego szablonu — odśwież stronę."}), 404
    back = request.args.get("side") == "2" and from_template.sides_of(template) == 2
    try:
        png = design.sheet_png(template, DESIGN_SHEET_LONG_EDGE_PX, page_index=1 if back else 0)
    except from_template.TemplateError as error:
        return jsonify({"error": str(error)}), 409
    return send_file(io.BytesIO(png), mimetype="image/png", max_age=3600)


@app.route("/api/designs/<token>", methods=["POST"])
def api_design_save(token):
    """The design back from the editor, as the filled template page: a stamped PDF held for the check
    (and for download), under a token like a re-check upload's."""
    from . import design

    template = materials.get_template(token)
    if not template:
        return jsonify({"error": "Nie znamy takiego szablonu — odśwież stronę."}), 404
    artwork = request.files.get("artwork")
    if artwork is None:
        return jsonify({"error": "Brak grafiki projektu."}), 400
    data = artwork.read(DESIGN_ARTWORK_MAX_BYTES + 1)
    if len(data) > DESIGN_ARTWORK_MAX_BYTES:
        return jsonify({"error": "Projekt jest za duży — zmniejsz wgrane grafiki."}), 413
    # The elements and their own pixels (designer.js elementRasters), so the page is composed at print
    # resolution rather than from the canvas; a missing or oversized one means the canvas is used whole.
    try:
        elements = json.loads(request.form.get("elements") or "[]")
    except ValueError:
        elements = []
    rasters = {}
    counted = elements if isinstance(elements, list) and len(elements) <= design.MAX_RASTER_ELEMENTS else []
    for element in counted:
        upload = request.files.get(f"element-{element.get('id')}") if isinstance(element, dict) else None
        if upload is not None:
            raster = upload.read(DESIGN_ARTWORK_MAX_BYTES + 1)
            if len(raster) <= DESIGN_ARTWORK_MAX_BYTES:
                rasters[element["id"]] = raster
    try:
        pdf_bytes = design.compose_pdf(template, data, elements=elements, rasters=rasters)
    except design.DesignError as error:
        return jsonify({"error": str(error)}), 400
    except from_template.TemplateError as error:
        return jsonify({"error": str(error)}), 409
    filename = f"projekt-{token}.pdf"
    held = _remember_upload(pdf_bytes, filename, shared=True)
    _keep_design(held, pdf_bytes, filename)
    # Where the design goes next, all by its held token: the PDF to keep, the check page with it
    # already queued (sprawdz.html re-checks the held bytes), the 3D scene wearing it.
    return jsonify({"held": held, "pdf": f"{base_path()}/api/designs/{held}/pdf",
                    "png": f"{base_path()}/api/designs/{held}/png",
                    "check": f"{base_path()}/plik?held={held}&name={filename}",
                    "model": f"{base_path()}/model/{token}?design={held}"})


@app.route("/api/designs/<held>/pdf")
def api_design_pdf(held):
    """The saved design as the PDF the customer can keep, or drop on the check page."""
    upload = _recall_upload(held)
    if not upload or not _is_pdf(upload["data"]):   # a wiz design is a picture, never a PDF
        return jsonify({"error": "Projekt wygasł — zapisz go jeszcze raz."}), 404
    return send_file(io.BytesIO(upload["data"]), mimetype="application/pdf",
                     as_attachment=True, download_name=upload["filename"])


@app.route("/api/designs/<held>/png")
def api_design_png(held):
    """The saved design's page as a picture, for the 3D scene to wear (model3d.html `?design=`):
    the whole page at the demo artwork's resolution, so the scene's page-to-fabric mapping holds.
    `?side=back`: the back's picture of a design that has one (/api/wiz)."""
    upload = _recall_upload(held)
    if not upload:
        return jsonify({"error": "Projekt wygasł — zapisz go jeszcze raz."}), 404
    if request.args.get("side") == "back":
        if not upload.get("back_png"):
            return jsonify({"error": "Ten projekt nie ma tyłu."}), 404
        return send_file(io.BytesIO(upload["back_png"]), mimetype="image/png")
    if not _is_pdf(upload["data"]):                  # a wiz design: already the picture
        return send_file(io.BytesIO(upload["data"]), mimetype="image/png")
    try:
        png = shape.render_preview(upload["data"], 0, max_pixels=DESIGN_TEXTURE_LONG_EDGE_PX)
    except Exception as error:                      # noqa: BLE001 — the scene shows bare cloth instead
        logger.warning("design %s not drawable as a texture: %s", held, error)
        return jsonify({"error": "Nie udało się narysować projektu."}), 500
    return send_file(io.BytesIO(png), mimetype="image/png")


class _Undrawable(Exception):
    """A file sent to /api/wiz that cannot be used; the message is the customer's."""

    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


@app.route("/api/wiz/<token>", methods=["POST"])
@require_session
def api_wiz(token):
    """A customer's print file worn by the template's 3D model, as a design link (the ERP's „3D"
    menu, server to server). The front page is drawn as /api/check draws it; the back is `file_back`
    page 1, or — on a two-sided template — the file's next page. Only the drawn pictures are kept."""
    template = materials.get_template(token)
    if not template:
        return jsonify({"error": "Nie znamy takiego szablonu — odśwież stronę."}), 404
    try:
        held, has_back = _wiz_design(next_page_is_back=from_template.sides_of(template) == 2)
    except _Undrawable as refusal:
        return jsonify({"error": str(refusal)}), refusal.status
    return jsonify({"held": held, "model": f"{base_path()}/model/{token}?design={held}",
                    "has_back": has_back})


@app.route("/api/wiz/scena/<kind>", methods=["POST"])
@require_session
def api_wiz_scene(kind):
    """The same for a banner, mesh or board scene at `?w=&h=` mm (/scena/<kind>). Only a board has
    a back: `file_back` page 1 or the file's next page, and the link then asks for `sides=2`."""
    if kind not in SCENE_KINDS:
        return jsonify({"error": "Nie znamy takiej sceny."}), 404
    board = kind == "plyta"
    try:
        held, has_back = _wiz_design(next_page_is_back=board)
    except _Undrawable as refusal:
        return jsonify({"error": str(refusal)}), refusal.status
    two_sided = board and has_back
    width = _scene_number("w", SCENE_SIZE_MM, 1000 if board else 3000)
    height = _scene_number("h", SCENE_SIZE_MM, 700 if board else 1000)
    model = (f"{base_path()}/scena/{kind}?w={width:g}&h={height:g}"
             f"{'&sides=2' if two_sided else ''}&design={held}")
    return jsonify({"held": held, "model": model, "has_back": two_sided})


def _wiz_design(next_page_is_back):
    """(held, has_back): the posted `file` (and `file_back`, `page`) drawn and kept as a design."""
    upload = request.files.get("file")
    if upload is None:
        raise _Undrawable("No file uploaded.", 400)
    data = upload.read()
    back_upload = request.files.get("file_back")
    page_index = _form_page(request.form)
    kind, page_count = _wiz_pages(data)
    if page_index >= page_count:
        raise _Undrawable(f"Ten plik ma {page_count} stron — strony {page_index + 1} w nim nie ma.", 400)
    front = _wiz_picture(data, kind, page_index)
    back = None
    if back_upload is not None:
        back_data = back_upload.read()
        back = _wiz_picture(back_data, _wiz_pages(back_data)[0], 0)
    elif next_page_is_back and page_count > page_index + 1:
        back = _wiz_picture(data, kind, page_index + 1)
    filename = upload.filename or ""
    held = _remember_upload(front, filename, shared=True, back_png=back)
    _keep_design(held, front, filename, back)
    return held, back is not None


def _wiz_pages(data):
    """(kind, page_count) of a file sent to /api/wiz."""
    kind, page_count, answer = _kind_and_pages(data)
    if answer:
        payload = answer[0]
        raise _Undrawable(payload.get("error") or "Nie udało się otworzyć pliku.")
    return kind, page_count


def _wiz_picture(data, kind, page_index):
    # Raw bytes as the geometry: pdfium draws a page's /Rotate itself, the frame identify.upright flattens to.
    try:
        return _page_picture(data, data, kind, page_index)
    except Exception as error:                      # noqa: BLE001 — any renderer failure is one answer
        logger.warning("wiz page %s not drawable: %s", page_index, error)
        raise _Undrawable("Nie udało się narysować pliku.") from error


@app.route("/api/check", methods=["POST"])
@require_session
def api_check():
    """Identify a returned file, measure it, and judge it against the material's rules.

    The stamp says which template it is, the render says what the ink does, and the objects say what
    the file declares about itself. Anything that genuinely cannot be measured comes back as `info`
    rather than a pass — saying "not measured" beats implying a file is fine.

    The severities and every sentence come from the shop's own settings, so two shops running this
    build can reach different verdicts on the same file, which is the point.
    """
    upload = request.files.get("file")
    if upload is None:
        return jsonify({"error": "No file uploaded."}), 400
    data = upload.read()
    filename = upload.filename or ""
    return _judge(data, filename, request.form, _remember_upload(data, filename))


@app.route("/api/check-path", methods=["POST"])
@require_session
def api_check_path():
    """Judge a file the customer already put on the shop's file server, by its path."""
    if not _path_roots():
        return jsonify({"error": "Sprawdzanie po ścieżce jest wyłączone."}), 404
    try:
        real = resolve_shared_path(request.form.get("path"))
    except PathRefused as refusal:
        return jsonify({"error": str(refusal)}), 404
    if os.path.splitext(real)[1].lower() not in PATH_CHECK_EXTENSIONS:
        return jsonify({"error": "Sprawdzamy pliki PDF, TIFF, JPG i PNG."}), 415
    if os.path.getsize(real) > app.config["MAX_CONTENT_LENGTH"]:
        return jsonify({"error": "Ten plik jest za duży nawet dla sprawdzania po ścieżce."}), 413
    with open(real, "rb") as handle:
        data = handle.read()
    filename = os.path.basename(real)
    return _judge(data, filename, request.form, _remember_upload(data, filename))


@app.route("/api/recheck/<token>", methods=["POST"])
@require_session
def api_recheck(token):
    """The same judgement over a held upload, with a different template, material, side or page."""
    held = _recall_upload(token)
    if not held:
        return jsonify({"error": "Ten plik nie jest już w pamięci — wgraj go ponownie."}), 410
    return _judge(held["data"], held["filename"], request.form, token)


def _judge(data, filename, form, token=None):
    """The check itself, over bytes already in hand. `form` carries the customer's choices."""
    if form.get("pages") == "all":
        return _judge_pages(data, filename, form, token)
    page_index = _form_page(form)
    payload, status = _judgement(data, filename, form, token, page_index)
    records, batch_page_count = _record_verdict(token, page_index, _verdict_record(payload))
    # Only a token that was once batched answers with `combined`: every other single check stays
    # exactly what it was before batches existed.
    if batch_page_count:
        payload["combined"] = _combined(batch_page_count, records, materials.load_messages())
    return jsonify(payload), status


def _form_page(form):
    """Which page of the customer's file is being judged (0-based). The whole pipeline always took
    a page_index; the endpoint simply never passed one, so a 4-page file was silently judged by
    page 1 alone. In a batch it is the page to start from."""
    try:
        return max(int(form.get("page") or 0), 0)
    except ValueError:
        return 0


def _kind_and_pages(data):
    """(kind, page_count, answer): `answer` is the (payload, status) for a file that cannot even be
    opened, else None.

    A flat raster (TIFF, JPEG, PNG) or a PDF. A raster has no stamp and no page to match, so it
    goes straight to the fourth rung: the customer names material and size, and the pixels are
    judged against them (`raster.py`). Its "page" is what its DPI tag implies, when plausible."""
    kind = "raster" if raster.is_raster(data) else "pdf"
    import pikepdf as _pikepdf
    try:
        if kind == "raster":
            page_count = raster.page_count(data)
        else:
            with _pikepdf.open(io.BytesIO(data)) as _pdf:
                page_count = len(_pdf.pages)
    except _pikepdf.PasswordError:
        # Its own answer: the customer can fix this one, "could not be read" tells them nothing.
        return kind, 0, ({"recognised": False, "reason": "password",
                          "error": messages.render("password_protected", {},
                                                   materials.load_messages())}, 200)
    except Exception:                             # noqa: BLE001 — an unreadable file is a verdict
        return kind, 0, ({"recognised": False, "reason": "The file could not be read."}, 200)
    return kind, page_count, None


def _page_picture(data, geometry, kind, page_index):
    """One page of a customer's file as the texture the 3D scene wears (/api/check, /api/wiz).
    2800 px on the longest side: a 3 m flag keeps ~750 px across its width, enough for the small
    print to survive an oblique camera."""
    if kind == "raster":
        return raster.preview_png(data, page_index, max_pixels=DESIGN_TEXTURE_LONG_EDGE_PX)
    return shape.render_preview(geometry, page_index, max_pixels=DESIGN_TEXTURE_LONG_EDGE_PX)


def _judgement(data, filename, form, token, page_index):
    """One page judged: (payload, status). The single judging path — a batch calls it per page."""
    # A batch (`pages=all`) answers for many pages at once: no 2800 px picture per page, and no
    # "send each design as its own file" finding, which contradicts the batch itself.
    batch = form.get("pages") == "all"
    kind, page_count, answer = _kind_and_pages(data)
    if answer:
        return answer
    if page_index >= page_count:
        return {"error": f"Ten plik ma {page_count} stron — strony "
                         f"{page_index + 1} w nim nie ma."}, 400
    page_facts = ({"page_rotate": None, "annotations_found": None} if kind == "raster"
                  else identify.judged_page_facts(data, page_index))
    # Everything GEOMETRIC — size, boxes, die, outlines, image rectangles, ink, preview — is read
    # off `geometry`: a turned page with its `/Rotate` applied, the frame pdfium always rendered in
    # (plan 2.4). Metadata, the stamp and glyph heights still read `data`. A raster turns itself
    # (`raster.py`, EXIF), and an upright page is judged on the very bytes sent.
    geometry = identify.upright(data, page_index) if page_facts["page_rotate"] else data
    try:
        page_mm = (raster.page_mm(data, page_index) if kind == "raster"
                   else identify.page_size_mm(geometry, page_index))
    except Exception:                               # noqa: BLE001 — an unreadable page is a verdict
        return {"recognised": False, "reason": "The page size could not be read."}, 200

    # The identification ladder, in the ROADMAP's order: the stamp, then — for the years of files
    # made on the OLD Illustrator templates — geometry as a HINT the human confirms. `template` is
    # that confirmation coming back: the customer picked one of the candidates we offered, so the
    # stored template supplies the same geometry its stamp would have carried. Never resolved
    # silently: this morning's real files match THREE templates by page size alone, and the wrong
    # pick is the 12 mm-off cut this project's history already paid for once.
    confirmed = (form.get("template") or "").strip()
    material_token = (form.get("material") or "").strip()
    free_size = False
    # The stored template (or {} for a material-and-size) a stamp WE built came from. Such a stamp
    # has no `mirrored` of its own, unlike one read off a back page we generated (plan §2.6).
    server_built = None
    if confirmed:
        template = materials.get_template(confirmed)
        if not template:
            return {"error": "Nie znamy takiego szablonu — odśwież stronę."}, 404
        stamp = from_template.stamp_payload(template)
        server_built = template
        assumed = True
    elif material_token:
        # The fourth rung: no template at all — a banner, a board, a sticker. The customer names the
        # material and the finished size, and the file is judged against the SAME geometry the
        # generator would have stamped into a sheet for that pair (item.resolve → generate.stamp_payload),
        # so the two roads cannot drift. At 1:1 and without the spec strip: what is being judged is
        # the artwork itself, not one of our pages. Rectangles only — a size alone has no outline.
        try:
            resolved = _resolve_from_request({"material": material_token, "scale": 1,
                                              "width": form.get("width"),
                                              "height": form.get("height"),
                                              **{field: form.get(field)
                                                 for field in item.TUNNEL_FIELDS.values()}})
        except item.ItemError as error:
            return _refusal_payload(error), 400
        resolved["spec_strip_mm"] = 0.0
        stamp = generate.stamp_payload(resolved)
        server_built = {}
        assumed = True
        free_size = True
    elif kind == "raster":
        named, stated = named_size.parse_mm(filename)
        return {"recognised": False, "reason": "raster", "kind": kind,
                "candidates": [], "page_mm": page_mm, "page_count": page_count,
                "named_size_mm": list(named_size.reconcile(named, stated, page_mm) or [])
                or None, "token": token}, 200
    else:
        found = identify.read_stamp(data, page_index)
        if not found:
            # Second rung before the candidates: the PRINTED identity in the bleed corner. A
            # design app's export rebuilds the PDF and kills the stamp, but keeps drawn content —
            # so a kept template layer identifies the file exactly, no human pick needed.
            printed = materials.get_template(identify.printed_token(data, page_index) or "")
            if printed:
                stamp = from_template.stamp_payload(printed)
                server_built = printed
                assumed = False
            else:
                # The NAME is the second witness: a file saved off our template at a drifted page
                # size still says `80x240` in its name, and that names the template family.
                named, stated = named_size.parse_mm(filename)
                named = named_size.reconcile(named, stated, page_mm)
                # The file's own die-lines rank the templates on this page size (fingerprint.py):
                # every gate's siatka is a 2300 × 2300 mm page, but only one has these panels.
                try:
                    uploaded = outline.candidates(geometry, page_index)
                except Exception:                   # noqa: BLE001 — unreadable vectors = no fingerprint
                    uploaded = []
                ranked = fingerprint.rank(materials.load_templates(), page_mm, uploaded)
                candidates = [{"token": entry["token"], "name": entry["name"],
                               "matched": entry["matched"], "outlines": entry["outlines"]} for entry in ranked]
                seen = {entry["token"] for entry in ranked}
                for t in materials.load_templates():
                    trim = t.get("trim_mm") or []
                    by_name = bool(named and len(trim) == 2
                                   and named_size.same_size(named, (float(trim[0]), float(trim[1]))))
                    if by_name and t.get("token") not in seen:
                        seen.add(t.get("token"))
                        candidates.append({"token": t.get("token"), "name": t.get("name"), "matched": 0, "outlines": 0})
                decisive = fingerprint.best(ranked)
                # page_mm and the name's size ride along so the page can pre-fill the picker and
                # offer a choice when the two disagree; `best` is the die the file's own lines name.
                return {"recognised": False, "reason": found["reason"],
                        "candidates": candidates, "best": decisive["token"] if decisive else None,
                        "page_mm": page_mm, "page_count": page_count,
                        "named_size_mm": list(named) if named else None,
                        "token": token}, 200
        else:
            stamp = found["stamp"]
            assumed = False
    # The back is printed mirrored, so its tunnel sits on the other side of the file. A stamp read
    # off the file already says so; mirroring it again would swap the sides back.
    if (server_built is not None and form.get("side") == "back"
            and from_template.back_mirrored(server_built)):
        stamp = {**stamp, "mirrored": True}
    expected = identify.stamped_geometry(stamp)
    # Which separation is the knife, when the customer said (the page offers the file's own list).
    cut_spot = (form.get("cut") or "").strip() or None
    # A PDF drawn at 1:N against a 1:1 expectation — the material-and-size road always expects
    # 1:1 — is MEASURED at 1:N, so its resolution, text height and safe ring come out at full size,
    # as the page-size finding tells the customer. The rules still get the stamped geometry, so
    # that finding still says "1:N". A raster needs none of it: its pixels are mapped onto the
    # declared full-size box whatever page its DPI tag implies.
    drawn = rules.drawn_scale(page_mm, expected) if kind == "pdf" else 1
    measured_at = dict(expected, scale=drawn) if drawn > 1 else expected
    template_record = materials.get_template((stamp or {}).get("template") or "")
    # The back of a pair is the front seen through the fabric, so its outlines are reflected too.
    template_lines = from_template.template_lines_mm(
        template_record, mirrored=form.get("side") == "back") if template_record else None
    facts = dict(measure.measure(geometry, measured_at, page_index, cut_spot=cut_spot,
                                 template_lines=template_lines, locate_template_lines=assumed,
                                 text_pdf=data))
    facts["cut_spot"] = cut_spot
    # The scale the page's own millimetres are at, for the rules that weigh page geometry — the
    # die, a declared TrimBox — against the template's full-size numbers (`rules._page_scale`).
    facts["measured_scale"] = measured_at["scale"]
    # A raster without a plausible DPI tag has no size of its own: the declared size IS its page.
    if page_mm is None:
        page_mm = [expected["brutto_mm"][0] / expected["scale"],
                   expected["brutto_mm"][1] / expected["scale"]]
    facts["page_mm"] = page_mm
    # Guides, detected by VECTORS when the template is in hand. The raster detector only ever saw
    # straight guides — a winder's curved cut line never fills a row, so a file consisting of
    # nothing but guides measured as guide-free. The template knows its own outlines; an uploaded
    # outline within a millimetre of one of them IS that guide, whatever its shape.
    if template_record:
        own = [(float(o.get("width_mm") or 0), float(o.get("height_mm") or 0))
               for o in (template_record.get("outlines") or [])]
        try:
            # The page being judged — page 1's outlines used to answer for every page (2026-09-30).
            uploaded = outline.candidates(geometry, page_index)
        except Exception:                           # noqa: BLE001 — unreadable vectors = no guides
            uploaded = []
        facts["guides_present"] = any(
            abs(candidate["width_mm"] - w) <= 1.0 and abs(candidate["height_mm"] - h) <= 1.0
            for candidate in uploaded for (w, h) in own)

    # The bare template, said in its own words: our guides still drawn AND no artwork anywhere
    # near the edges (the blank scan found nothing but page furniture). Judging it like a design
    # meant scolding our own spec panel for sitting in the safe area. The blank edges come back at
    # full size — measured at `measured_at`'s scale — so they divide by the full-size brutto as
    # they stand; in page millimetres a 1:10 template fell ten times short of the 0.3 (2026-09-30).
    blank = facts.get("blank_edges_mm") or ()
    bare_template = bool(
        facts.get("guides_present")
        and blank
        and max(blank[0] / max(expected["brutto_mm"][0], 1),
                blank[1] / max(expected["brutto_mm"][1], 1)) > 0.3)
    # The judged page's own boxes: a check of page 2 read page 1's TrimBox until 2026-09-30.
    box_rects = {} if kind == "raster" else identify.declared_box_rects_mm(geometry, page_index)
    facts["declared_boxes_rect_mm"] = box_rects
    facts["declared_boxes_mm"] = identify.box_sizes_mm(box_rects)
    facts.update(page_facts)
    # What the objects declare: fonts, colour spaces, colorants, overprint, page count, producer.
    # `readable` and `reason` are dropped rather than merged — the render already reported why it
    # could not measure, and two facts under one name is how a verdict quietly loses its reason.
    declared = raster.facts(data, filename) if kind == "raster" else structure.facts(data, filename)
    facts.update({key: value for key, value in declared.items()
                  if key not in ("readable", "reason")})
    # On a sheet of panels the artwork sits INSIDE the panels, never across the page, so the blank
    # edges say nothing: a logo on the gate's arch read as a bare template (Affinity export,
    # 2026-10-18). There, "bare" means our guides and nothing else: no placed picture, no fonts.
    if template_record and template_record.get("kind") == "sheet":
        bare_template = bool(facts.get("guides_present") and not facts.get("image_placements")
                             and not facts.get("fonts"))
    material = materials.get(expected["material_id"] or "")
    wording = materials.load_messages()
    findings = rules.run(facts, expected, material,
                         levels=materials.effective_levels(material), wording=wording)
    if bare_template:
        findings = []
    # The die line travels with the FRONT file of a two-file pair: the tył of a dwustronna flag
    # never carries its own wykrojnik, so asking it for one repeats a warning the przód already
    # made (shop rule, 2026-08-27). The client says which side this file is; sides only exist for
    # pairs, so a single-file check never sends the field.
    if form.get("side") == "back":
        findings = [finding for finding in findings if finding["id"] != "cut_path"]
    if batch:
        findings = [finding for finding in findings if finding["code"] != "check.page_count.many"]
    # The uploaded page as a texture, straight back in the response. Base64 on purpose: the
    # customer's bytes still never touch the disk, so there is nothing to retain or leak — the
    # raster lives exactly as long as the response does.
    try:
        # The admin preview stays at its own size — this raster is a TEXTURE, that one is a
        # picture to recognise a shape in.
        preview_png = None if batch else base64.b64encode(
            _page_picture(data, geometry, kind, page_index)).decode()
    except Exception:                               # noqa: BLE001 — the verdict outranks the picture
        preview_png = None
    return {"recognised": True, "expected": expected, "page_mm": page_mm,
                    "kind": kind,
                    # Send this back to /api/recheck/<token> instead of the file again.
                    "token": token,
                    # The clean template itself — nothing to judge, and the page says so instead
                    # of scolding our own spec panel.
                    "bare_template": bare_template,
                    "page": page_index,
                    "page_count": page_count,
                    # Said out loud when the template was assumed on the customer's word rather
                    # than read from a stamp — the report is only as right as their pick.
                    "assumed_template": assumed,
                    "free_size": free_size,
                    "template_token": (stamp or {}).get("template"),
                    "show_model": bool(template_record) and _shows_model(template_record),
                    # Every named separation the file draws, and which one was read as the knife,
                    # so the page can offer the pick. Sent whatever the material is.
                    "separations": facts.get("spot_names") or [],
                    "cut_spot": cut_spot or ((facts.get("die") or {}).get("colorant") or None),
                    # The knife as drawn (outline_mm, page mm, y down) for the overlay.
                    "die": facts.get("die"),
                    "preview_png": preview_png,
                    "measured": {k: facts.get(k) for k in
                                 ("blank_edges_mm", "safe_intrusion_mm", "min_dpi",
                                  "guides_present", "reason")},
                    "declared": declared,
                    "declared_boxes_mm": facts["declared_boxes_mm"],
                    "material": material, "checks": findings,
                    "summary": (messages.render("summary.bare_template", {}, wording)
                                if bare_template
                                else rules.summarise(findings, wording))}, 200


# ── Batch check: every page of one file, one verdict ────────────────────────
# Opt-in by `pages=all` on the three check routes (docs/plan-batch-check.md). The generator issues
# at most MAX_QUEUE_ITEMS stamped pages in one PDF, so that covers every file this tool made.
MAX_BATCH_PAGES = MAX_QUEUE_ITEMS
# Cloudflare cuts a proxied response at 100 s; 30 s leaves room for two full requests queued ahead
# of this one plus one 7 s page overrun (Stage 0 measurements). The loop never stops a page halfway.
BATCH_TIME_BUDGET_SECONDS = 30


def _judge_pages(data, filename, form, token):
    """Judge pages in order from `page` until the time budget runs out — at least one per request —
    and answer with `next_page` for the caller to continue from (null when the last page is done)."""
    _kind, page_count, answer = _kind_and_pages(data)
    if answer:
        return jsonify(answer[0]), answer[1]
    if page_count > MAX_BATCH_PAGES:
        error = messages.render("batch_too_many_pages", {"pages": page_count, "limit": MAX_BATCH_PAGES},
                                materials.load_messages())
        # The upload stays held: its token keeps the single-page path open.
        return jsonify({"code": "batch_too_many_pages", "error": error, "token": token,
                        "page_count": page_count}), 400
    _mark_batched(token, page_count)
    started = time.monotonic()
    page = _form_page(form)
    entries, judged_now, records = [], {}, {}
    while page < page_count and (not entries
                                 or time.monotonic() - started < BATCH_TIME_BUDGET_SECONDS):
        payload, status = _judgement(data, filename, form, token, page)
        judged_now[page] = _verdict_record(payload)
        records, _ = _record_verdict(token, page, judged_now[page])
        entries.append(dict(payload, page=page, status=status))
        page += 1
    # This request's own pages answer even when the held upload was evicted meanwhile.
    combined = _combined(page_count, {**records, **judged_now}, materials.load_messages())
    return jsonify({"token": token, "page_count": page_count,
                    "next_page": page if page < page_count else None,
                    "pages": entries, "combined": combined}), 200


def _verdict_record(payload):
    """What one judged page leaves behind for the combined verdict: its state, its level, and its
    red and amber findings by code and title."""
    if not payload.get("recognised"):
        return {"state": "unjudged", "level": None, "problems": [], "template_token": None}
    problems = [{"level": finding["level"], "code": finding["code"], "title": finding["title"]}
                for finding in payload["checks"] if finding["level"] in ("red", "amber")]
    levels = {problem["level"] for problem in problems}
    return {"state": "bare" if payload["bare_template"] else "judged",
            "level": "red" if "red" in levels else "amber" if levels else "green",
            "problems": problems, "template_token": payload["template_token"]}


def _mark_batched(token, page_count):
    with _held_lock:
        held = _held_uploads.get(token)
        if held is not None:
            held["batch_page_count"] = page_count


def _record_verdict(token, page, record):
    """File one page's record on its held upload. Returns (every page's record so far, the batch's
    page count — None until the token was batched).

    shortcut: a saved design read back from disk (`_kept_design`) is a fresh dict each time, so its
    records do not survive between requests and its `combined` covers only the current request's
    pages; fine while editor designs are generator output finished in one or two requests — move
    the records to their own `_batch_verdicts[token]` under `_held_lock` if shops batch saved designs."""
    with _held_lock:
        held = _held_uploads.get(token)
        if held is None:
            return {page: record}, None
        held.setdefault("verdicts", {})[page] = record
        return dict(held["verdicts"]), held.get("batch_page_count")


def _combined(page_count, records, wording):
    """One verdict for the whole file. Red if any page is red; else incomplete while any page is
    unjudged, a bare template or not reached; else amber if any page is amber; else green."""
    pages = [records.get(page) for page in range(page_count)]
    without_verdict = [page for page, record in enumerate(pages)
                       if record is None or record["state"] != "judged"]
    levels = {record["level"] for record in pages if record}
    # By code, so "Spad" on forty pages is one item: the per-page detail is in the page rows.
    problems = list({problem["code"]: problem
                     for record in pages if record for problem in record["problems"]}.values())
    if "red" in levels:
        level = "red"
    elif without_verdict:
        level = "incomplete"
    else:
        level = "amber" if "amber" in levels else "green"
    parts = [rules.summarise(problems, wording)] if problems else []
    if without_verdict:
        parts.append(messages.render("summary.incomplete", {
            "count": len(without_verdict),
            "pages": ", ".join(str(page + 1) for page in without_verdict)}, wording))
    return {"level": level,
            "summary": " · ".join(parts) or messages.render("summary.ok", {}, wording),
            "complete": all(record is not None for record in pages), "page_count": page_count,
            "judged": [page for page, record in enumerate(pages) if record and record["state"] == "judged"],
            "unjudged": [page for page, record in enumerate(pages) if record and record["state"] != "judged"]}


# The report is built from what the page already holds, so a huge body is abuse, not a big job.
MAX_REPORT_BODY_BYTES = 12 * 1024 * 1024
# A batch report: 50 pages at about ten rows each.
MAX_REPORT_ROWS = 500


@app.route("/api/report", methods=["POST"])
@require_session
def api_report():
    """The verdict the customer is reading, as a PDF to attach to their order.

    Built from the check the page already received — the file itself is not sent again, and the
    picture is the overlay the page drew (so the report shows exactly what the customer saw).
    """
    if (request.content_length or 0) > MAX_REPORT_BODY_BYTES:
        return jsonify({"error": "Raport jest za duży."}), 413
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload.get("checks"), list):
        return jsonify({"error": "Brak wyniku kontroli do zapisania."}), 400
    if len(payload["checks"]) > MAX_REPORT_ROWS:
        return jsonify({"error": "Raport ma za dużo wierszy."}), 400
    # The report is laid out from whatever the client sent: only strings of a sane length, only
    # dict rows, a bounded number of them — a payload is not a document.
    text = lambda value, cap: str(value if isinstance(value, (str, int, float)) else "")[:cap]  # noqa: E731
    payload = {
        "filename": text(payload.get("filename"), 200),
        "subject": text(payload.get("subject"), 300),
        "checked_at": text(payload.get("checked_at"), 60),
        "summary": text(payload.get("summary"), 2000),
        "legend": text(payload.get("legend"), 600),
        "overlay_png": payload.get("overlay_png") if isinstance(payload.get("overlay_png"), str) else None,
        "checks": [{"level": text(row.get("level"), 8), "title": text(row.get("title"), 500),
                    "detail": text(row.get("detail"), 2000), "fix": text(row.get("fix"), 600)}
                   for row in payload["checks"] if isinstance(row, dict)],
    }
    from . import report
    pdf_bytes = report.build_pdf(payload, brand=os.environ.get(BRAND_NAME_ENV) or "prepress-open")
    stem = re.sub(r"\.[^.]+$", "",
                  secure_filename(report.fold_ascii(payload.get("filename") or "plik")))
    return send_file(io.BytesIO(pdf_bytes), mimetype="application/pdf",
                     as_attachment=True, download_name=f"raport-{stem or 'plik'}.pdf")


# ── Admin surface ───────────────────────────────────────────────────────────

@app.route("/admin")
def admin_page():
    """The page loads without a token; every ACTION on it needs one.

    `proxied`: a proxy in front already holds the token and stamps it on every request (the ERP
    dev console mounts this panel under its own login), so the page hides its token field and
    sends a placeholder the proxy overwrites.
    """
    return render_template("admin.html", configured=bool(admin_token()),
                           token_env=ADMIN_TOKEN_ENV,
                           proxied=bool(request.headers.get("X-Admin-Token")))


@app.route("/api/admin/materials", methods=["POST"])
@require_admin
def api_admin_upsert():
    payload = request.get_json(silent=True) or {}
    try:
        stored = materials.upsert(payload.get("material") or {})
    except materials.MaterialError as error:
        return jsonify({"error": str(error)}), 400
    return jsonify({"material": stored, "materials": materials.load()})


@app.route("/api/admin/materials/<material_id>", methods=["DELETE"])
@require_admin
def api_admin_remove(material_id):
    if not materials.remove(material_id):
        return jsonify({"error": f"No material with id {material_id!r}."}), 404
    return jsonify({"materials": materials.load()})


@app.route("/api/admin/messages", methods=["GET"])
@require_admin
def api_admin_messages():
    """Defaults and overrides together, so the editor can show what it is replacing."""
    return jsonify({"defaults": messages.DEFAULT_MESSAGES,
                    "overrides": materials.load_messages(),
                    "info_codes": sorted(messages.INFO_CODES)})


@app.route("/api/admin/messages", methods=["POST"])
@require_admin
def api_admin_save_messages():
    payload = request.get_json(silent=True) or {}
    saved = materials.save_messages(payload.get("messages") or {})
    return jsonify({"overrides": saved})


@app.route("/api/admin/inspect", methods=["POST"])
@require_admin
def api_admin_inspect():
    """A production template goes in; every outline it contains comes back, with a picture.

    Nothing is decided here and nothing is stored. The panel shows the shape and the sizes, and a
    human says which outline is the cut — because measured on this shop's own templates there is no
    signal to decide it from: one unnamed layer, one stroke colour, no separations, and a page frame
    that reads as the outermost outline. Detail in `prepress/outline.py`.
    """
    upload = request.files.get("file")
    if upload is None:
        return jsonify({"error": "Nie wybrano pliku."}), 400
    data = upload.read()
    page_index = _page_index()
    try:
        page_mm = outline.page_size_mm(data, page_index)
    except Exception:                               # noqa: BLE001 — a bad upload is an answer
        return jsonify({"error": "Nie udało się otworzyć tego pliku jako PDF."}), 400
    # `min_area_mm2` lowers the "big enough to be a cut" floor for a sheet drawn at 1:N, whose
    # panels are small on the page; absent, the natural-size default applies.
    try:
        min_area = float(request.form.get("min_area_mm2") or outline.MIN_CANDIDATE_AREA_MM2)
    except ValueError:
        return jsonify({"error": "min_area_mm2 musi być liczbą."}), 400
    found = outline.mark_page_sized(outline.candidates(data, page_index, min_area_mm2=max(1.0, min_area)), page_mm)
    if not found:
        return jsonify({"error": "Nie znaleźliśmy w tym pliku żadnego obrysu tej wielkości."}), 400
    try:
        preview = base64.b64encode(shape.render_preview(data, page_index)).decode("ascii")
    except Exception:                               # noqa: BLE001 — the numbers matter, the picture helps
        preview = ""
    return jsonify({
        "line_types": lines.for_browser(),
        "page_mm": page_mm,
        "pages": _page_count(data),
        "page_index": page_index,
        "preview_png": preview,
        "source_name": upload.filename or "",
        "candidates": [{
            "index": order,
            "width_mm": entry["width_mm"],
            "height_mm": entry["height_mm"],
            "area_mm2": entry["area_mm2"],
            "painted": entry["painted"],
            "page_sized": entry["page_sized"],
            "group": entry["group"],
            "svg_path": shape.to_svg_path(entry, page_mm[1]),
            "outline": shape.serialise(entry),
        } for order, entry in enumerate(found)],
    })


def _page_index():
    try:
        return max(0, int(request.form.get("page", request.args.get("page", 0))))
    except (TypeError, ValueError):
        return 0


def _page_count(data):
    import pikepdf

    try:
        with pikepdf.open(io.BytesIO(data)) as pdf:
            return len(pdf.pages)
    except Exception:                               # noqa: BLE001
        return 1


@app.route("/api/admin/templates", methods=["POST"])
@require_admin
def api_admin_save_template():
    """Store the outline the admin pointed at, with the numbers they typed, under a fresh token."""
    template, problem = _template_from_payload(request.get_json(silent=True) or {})
    if problem:
        return jsonify({"error": problem}), 400
    try:
        stored = materials.upsert_template(template)
    except materials.MaterialError as error:
        return jsonify({"error": str(error)}), 400
    return jsonify({"template": stored, "templates": materials.load_templates()})


def _template_from_payload(payload):
    """The template record a save request describes, validated: (template, None) or (None, problem).
    Shared by the outline import and the 3D model import, so a model's page is a template like any other."""
    page = payload.get("page_mm")
    if not (isinstance(page, list) and len(page) == 2):
        return None, "Brak rozmiaru strony szablonu."
    # Two kinds of template. "flat": one printed shape, its cut outline marked by the admin — a flag,
    # a banner. "sheet": a page of PANELS with no single cut (an inflatable's siatka, drawn at 1:N),
    # whose finished size IS the page: the page's rectangle stands in as the cut, so the generator,
    # the stamp and the check need no second model, and `scale` says what 1 mm of the sheet is.
    kind = "sheet" if payload.get("kind") == "sheet" else "flat"
    try:
        scale = 1 if payload.get("scale") in (None, "") else int(payload.get("scale"))
    except (TypeError, ValueError):
        return None, "Skala musi być liczbą całkowitą (1 = naturalna, 10 = 1:10)."
    if scale < 1:
        return None, "Skala musi być co najmniej 1."
    # A sheet with its panels marked as cuts gets brutto and safe lines derived round each panel
    # (Shyeline 2026-10-18); a sheet with nothing marked keeps the page as its one cut.
    if kind == "sheet" and not payload.get("outlines"):
        chosen = [_page_outline(page)]
    else:
        chosen, problem = _typed_outlines(payload.get("outlines"))
        if problem:
            return None, problem
    name = str(payload.get("name") or "").strip()
    if not name:
        return None, "Podaj nazwę szablonu — klient wybiera po niej."
    try:
        bleed_mm = float(payload.get("bleed_mm"))
        safe_mm = float(payload.get("safe_mm"))
    except (TypeError, ValueError):
        return None, "Spad i obszar bezpieczny muszą być liczbami."
    if bleed_mm < 0 or safe_mm < 0:
        return None, "Spad i obszar bezpieczny nie mogą być ujemne."

    trim = lines.trim_box_mm(chosen)
    try:
        sides = 2 if int(payload.get("sides") or 1) == 2 else 1
    except (TypeError, ValueError):
        sides = 1
    sewn_mm, problem = _sewn_sides(payload.get("sewn_sides_mm"))
    if problem:
        return None, problem
    faces, problem = _faces(payload.get("faces"))
    if problem:
        return None, problem
    template = {
        # Short and URL-safe: the customer picks a template by it, and it goes into the stamp. It is
        # an identifier, not a secret — the customer surface is open by design.
        "token": payload.get("token") or secrets.token_urlsafe(6),
        "name": name,
        "kind": kind,
        "scale": scale,
        # Where the product's faces lie on a sheet of panels (from_template._face_boxes_mm): a panel
        # wraps round the product, so its halves face different ways.
        "faces": faces,
        "page_mm": [float(page[0]), float(page[1])],
        "outlines": chosen,
        # The finished size, as the UNION of everything marked as a cut — on a flag the hem reaches
        # further than the body, and the flag that leaves the shop is as wide as the hem.
        "trim_mm": [round(trim[2] - trim[0], 2), round(trim[3] - trim[1], 2)] if trim else None,
        "bleed_mm": bleed_mm,
        "safe_mm": safe_mm,
        "sewn_sides_mm": sewn_mm,
        "sides": sides,
        # The back as a print of its own (a tension-fabric wall) rather than the front mirrored (a flag).
        "back_mirrored": payload.get("back_mirrored") is not False,
        "material": str(payload.get("material") or "").strip() or None,
        "source_name": str(payload.get("source_name") or "").strip(),
        "note": str(payload.get("note") or "").strip(),
        # Lines the customer fills in on the sheet besides the file name (a tent's „kolor nóg w środku namiotu").
        "fill_in": [str(prompt).strip()[:60] for prompt in (payload.get("fill_in") or []) if str(prompt).strip()],
    }
    return template, None


def _faces(raw):
    """The face regions of a sheet template: [{label, box_mm: [left, bottom, right, top], polygon_mm?,
    rotation?, graphic_mm?, safe_mm?}, …] in page millimetres, or []. `polygon_mm` is the face's
    outline when it is no rectangle (a knee's diagonal strip), `rotation` the degrees the face's
    text is turned counter-clockwise (180 on the back of an arch band, 45 along a knee), and
    `graphic_mm` / `safe_mm` state the face's true full-size areas when its box does not. Returns
    (faces, problem-or-None)."""
    if raw in (None, ""):
        return [], None
    if not isinstance(raw, list):
        return None, "Strony arkusza (faces) muszą być listą."
    faces = []
    for entry in raw:
        label = str(entry.get("label") or "").strip() if isinstance(entry, dict) else ""
        polygon = entry.get("polygon_mm") if isinstance(entry, dict) else None
        box = entry.get("box_mm") if isinstance(entry, dict) else None
        if polygon not in (None, ""):
            # A face that is no rectangle on the sheet (a łamana gate's knee: a diagonal tube, its
            # front and back strips run at 45°) is a polygon; its box is derived for the readers
            # that only know boxes.
            try:
                polygon = [[float(x), float(y)] for x, y in polygon]
            except (TypeError, ValueError):
                polygon = None
            if not polygon or len(polygon) < 3:
                return None, f"Wielokąt strony „{label}” potrzebuje co najmniej trzech punktów [x, y] w mm."
            box = [min(p[0] for p in polygon), min(p[1] for p in polygon), max(p[0] for p in polygon), max(p[1] for p in polygon)]
        if not label or not isinstance(box, list) or len(box) != 4:
            return None, "Każda strona arkusza potrzebuje nazwy i prostokąta [lewo, dół, prawo, góra] w mm."
        try:
            box = [float(v) for v in box]
        except (TypeError, ValueError):
            return None, "Prostokąt strony arkusza musi składać się z liczb."
        if box[2] <= box[0] or box[3] <= box[1]:
            return None, f"Prostokąt strony „{label}” ma zerowy lub ujemny rozmiar."
        face = {"label": label[:60], "box_mm": [round(v, 2) for v in box]}
        if polygon:
            face["polygon_mm"] = [[round(x, 2), round(y, 2)] for x, y in polygon]
        # The region the face's text must stay inside when its box holds more than the face (a tent
        # wall's outline: the box's corners lie outside the wall).
        within = entry.get("within_mm")
        if within not in (None, ""):
            try:
                within = [[round(float(x), 2), round(float(y), 2)] for x, y in within]
            except (TypeError, ValueError):
                within = None
            if not within or len(within) < 3:
                return None, f"Obrys strony „{label}” (within_mm) potrzebuje co najmniej trzech punktów [x, y] w mm."
            face["within_mm"] = within
        rotation = entry.get("rotation")
        if rotation not in (None, "", 0):
            try:
                rotation = float(rotation) % 360
            except (TypeError, ValueError):
                return None, f"Obrót strony „{label}” musi być liczbą stopni."
            if rotation:
                face["rotation"] = round(rotation, 2)
        if entry.get("frame") is False:
            # A face whose region is already drawn by its own cut lines (a tent leg's chain of
            # squares) names and measures itself without a dashed frame round the lot.
            face["frame"] = False
        for key in ("graphic_mm", "safe_mm"):
            pair = entry.get(key)
            if pair in (None, ""):
                continue
            try:
                pair = [float(v) for v in pair]
            except (TypeError, ValueError):
                pair = None
            if not pair or len(pair) != 2 or min(pair) <= 0:
                return None, f"Wymiary „{key}” strony „{label}” muszą być dwiema dodatnimi liczbami."
            face[key] = [round(v, 2) for v in pair]
        faces.append(face)
    return faces, None


def _page_outline(page_mm):
    """The page's own rectangle as a stored cut outline: a sheet template's finished size is its page."""
    width, height = float(page_mm[0]), float(page_mm[1])
    return {"type": "cut", "safe_base": False, "start": [0.0, 0.0],
            "segments": [["l", width, 0.0], ["l", width, height], ["l", 0.0, height]], "closed": True,
            "width_mm": round(width, 2), "height_mm": round(height, 2), "origin_mm": [0.0, 0.0]}


def _sewn_sides(raw):
    """How much material finishing eats on each side, or None when it eats none.

    Returns (value-or-None, problem-or-None). This is NOT the safe margin — it is the sleeve, hem or
    weld that gets folded and sewn, after which that material is gone. The margin is added on top of
    it, so all zeroes mean "nothing is sewn" and are stored as absent rather than as four noisy
    zeroes every later read has to interpret.
    """
    if raw in (None, "", {}):
        return None, None
    if not isinstance(raw, dict):
        return None, "Zakładki muszą być podane dla czterech boków."
    sides = {}
    for side in from_template.SAFE_SIDES:
        try:
            value = float(raw.get(side) or 0.0)
        except (TypeError, ValueError):
            return None, f"Zakładka „{side}” musi być liczbą."
        if value < 0:
            return None, "Zakładki nie mogą być ujemne."
        sides[side] = value
    if not any(sides.values()):
        return None, None
    return sides, None


def _typed_outlines(raw):
    """Validate the outlines the admin marked. Returns (outlines, problem-or-None).

    Refusals are specific on purpose: "nothing selected" and "selected but nothing is a cut" are
    different mistakes, and an admin who marked three folds and no cut needs to be told which.
    """
    if not isinstance(raw, list) or not raw:
        return None, "Nie wskazano żadnej linii — kliknij obrysy i nadaj im typ."
    typed = []
    for entry in raw:
        if not isinstance(entry, dict) or not (entry.get("segments") or {}):
            return None, "Jedna z wskazanych linii nie ma geometrii."
        kind = str(entry.get("type") or "").strip().lower()
        if not lines.is_known(kind):
            return None, f"Nieznany typ linii: {kind or '(brak)'}."
        # `safe_base` is a FLAG, not a type: a 633 mm outline is a cut line that ALSO happens to be
        # the edge the margin is measured from, and an earlier model made the operator choose between the two.
        typed.append({**entry, "type": kind, "safe_base": bool(entry.get("safe_base"))})
    if not any(lines.defines_trim(entry["type"]) for entry in typed):
        names = ", ".join(f"„{t['label']}”" for t in lines.LINE_TYPES if t["defines_trim"])
        return None, f"Żadna linia nie wyznacza rozmiaru gotowego — oznacz co najmniej jedną jako {names}."
    outside = _safe_outside_trim(typed)
    if outside:
        return None, (f"Linia oznaczona jako obszar bezpieczny ({outside['width_mm']:.1f} × "
                      f"{outside['height_mm']:.1f} mm) leży POZA linią cięcia, a obszar bezpieczny "
                      "z definicji jest w środku. To prawie na pewno linia spadu.")
    return typed, None


# Half a millimetre: template outlines are drawn to a tenth, so anything bigger is a real mistake
# rather than rounding.
SAFE_CONTAINMENT_TOLERANCE_MM = 0.5


def _safe_outside_trim(typed):
    """A drawn safe area that is bigger than the cut, which is impossible and used to be accepted.

    It happened on a real import: the bleed line was marked „obszar bezpieczny", so the generator
    took a 732 mm box as the safe area of a 720 mm flag, then had to INVENT a bleed because the real
    one was now spoken for. Nothing complained. The shapes say this cannot be true, so they say so.
    """
    trim = lines.trim_box_mm(typed)
    if not trim:
        return None
    slack = SAFE_CONTAINMENT_TOLERANCE_MM
    for entry in typed:
        if entry["type"] != "safe" or not entry.get("origin_mm"):
            continue
        x0, y0 = entry["origin_mm"]
        if (x0 < trim[0] - slack or y0 < trim[1] - slack
                or x0 + entry["width_mm"] > trim[2] + slack
                or y0 + entry["height_mm"] > trim[3] + slack):
            return entry
    return None


@app.route("/api/admin/line-types")
@require_admin
def api_admin_line_types():
    """The line-type table on its own, for a panel that has not inspected anything yet."""
    return jsonify({"line_types": lines.for_browser()})


@app.route("/api/admin/templates/order", methods=["PUT"])
@require_admin
def api_admin_reorder_templates():
    """Put the saved templates in the order the panel dragged them into.

    The order is not decoration: this list IS the customer's picker, so a shop that sells mostly
    Vento M should be able to put Vento M first. Registered before the `<token>` rule reads oddly but
    matters not at all — Werkzeug prefers a static segment over a converter — and no token can
    collide with it anyway, since they are eight random URL-safe characters.
    """
    payload = request.get_json(silent=True) or {}
    tokens = payload.get("order")
    if not isinstance(tokens, list):
        return jsonify({"error": "Brak kolejności do zapisania."}), 400
    return jsonify({"templates": materials.reorder_templates([str(t) for t in tokens])})


@app.route("/api/admin/materials/order", methods=["PUT"])
@require_admin
def api_admin_reorder_materials():
    """Same for the material list, which drives the picker on the customer's own page."""
    payload = request.get_json(silent=True) or {}
    ids = payload.get("order")
    if not isinstance(ids, list):
        return jsonify({"error": "Brak kolejności do zapisania."}), 400
    return jsonify({"materials": materials.reorder_materials([str(i) for i in ids])})


@app.route("/api/admin/templates/<token>", methods=["PATCH"])
@require_admin
def api_admin_edit_template(token):
    """Rename a template, or correct its numbers, without re-importing the file.

    The outlines are deliberately out of reach here. Their roles were decided against a rendered
    page, and this request has no page — so a form that let them be changed blind would be exactly
    the guessing the import flow exists to remove. The TOKEN never changes either: it is already in
    every template PDF handed out, and re-minting it would orphan them.
    """
    payload = request.get_json(silent=True) or {}
    changes = {}
    if "name" in payload:
        name = str(payload.get("name") or "").strip()
        if not name:
            return jsonify({"error": "Podaj nazwę szablonu — klient wybiera po niej."}), 400
        changes["name"] = name
    for key in ("bleed_mm", "safe_mm"):
        if key in payload:
            try:
                value = float(payload[key])
            except (TypeError, ValueError):
                return jsonify({"error": "Spad i obszar bezpieczny muszą być liczbami."}), 400
            if value < 0:
                return jsonify({"error": "Spad i obszar bezpieczny nie mogą być ujemne."}), 400
            changes[key] = value
    if "sewn_sides_mm" in payload:
        sewn_mm, problem = _sewn_sides(payload.get("sewn_sides_mm"))
        if problem:
            return jsonify({"error": problem}), 400
        changes["sewn_sides_mm"] = sewn_mm
    if "sides" in payload:
        changes["sides"] = 2 if str(payload.get("sides")) == "2" else 1
    if "material" in payload:
        changes["material"] = str(payload.get("material") or "").strip() or None
    if "note" in payload:
        changes["note"] = str(payload.get("note") or "").strip()
    if not changes:
        return jsonify({"error": "Nie ma czego zmienić."}), 400
    try:
        updated = materials.update_template(token, changes)
    except materials.MaterialError as error:
        return jsonify({"error": str(error)}), 400
    if not updated:
        return jsonify({"error": f"Nie ma szablonu o tokenie {token!r}."}), 404
    return jsonify({"template": updated, "templates": materials.load_templates()})


@app.route("/api/admin/templates/<token>", methods=["DELETE"])
@require_admin
def api_admin_remove_template(token):
    if not materials.remove_template(token):
        return jsonify({"error": f"Nie ma szablonu o tokenie {token!r}."}), 404
    materials.remove_template_source(token)
    return jsonify({"templates": materials.load_templates()})


TEMPLATE_SOURCE_MAX_BYTES = 64 * 1024 * 1024


@app.route("/api/admin/templates/<token>/source", methods=["POST"])
@require_admin
def api_admin_template_source(token):
    """The production PDF of a sheet template, kept beside the store: from then on the customer sheet
    IS that page (from_template.build_pdf), with the spec panel and the stamp laid over."""
    template = materials.get_template(token)
    if not template:
        return jsonify({"error": f"Nie ma szablonu o tokenie {token!r}."}), 404
    if template.get("kind") != "sheet":
        return jsonify({"error": "Plik produkcyjny trzyma się tylko dla szablonu typu „sheet” — płaski szablon jest rysowany z obrysu."}), 400
    upload = request.files.get("file")
    if upload is None:
        return jsonify({"error": "Nie wybrano pliku."}), 400
    data = upload.read(TEMPLATE_SOURCE_MAX_BYTES + 1)
    if len(data) > TEMPLATE_SOURCE_MAX_BYTES:
        return jsonify({"error": "Plik produkcyjny jest za duży."}), 413
    try:
        import pikepdf as _pikepdf
        with _pikepdf.open(io.BytesIO(data)) as pdf:
            pages = len(pdf.pages)
    except Exception:                               # noqa: BLE001 — not a PDF is the answer
        return jsonify({"error": "To nie jest czytelny plik PDF."}), 400
    if not materials.save_template_source(token, data):
        return jsonify({"error": "Zły token."}), 400
    return jsonify({"template": token, "bytes": len(data), "pages": pages})


# ── 3D products: a model and the page it wears (admin „Modele 3D") ──────────
# The model is a glTF binary beside the template's page (templates/<token>.glb); how its faces wear
# the page is `model_map` on the record, fitted in the browser (static/model-map.js) — automatically
# from the model's UV islands and the page's boxes, corrected by clicked point pairs where needed.
MODEL_MAX_BYTES = 64 * 1024 * 1024
GLB_MAGIC = b"glTF"
MODEL_PAGE_SAFE_MM = 30.0


@app.route("/api/admin/models", methods=["POST"])
@require_admin
def api_admin_import_model():
    """A 3D product in one upload: its `.glb` and, for a new template, the page it wears (`page`: a
    PDF, whose `page` index is kept alone, or a PNG/JPG with `width_mm` × `height_mm`), stored as a
    sheet template whose whole page is the print. With `token`, the model joins an existing template.

    Only glTF 2.0 binaries: a `.blend` or `.obj` needs a converter this app does not ship — export
    glTF from Blender (File → Export → glTF 2.0) instead.
    """
    upload = request.files.get("model")
    if upload is None:
        return jsonify({"error": "Wybierz plik .glb z modelem."}), 400
    glb = upload.read(MODEL_MAX_BYTES + 1)
    if len(glb) > MODEL_MAX_BYTES:
        return jsonify({"error": f"Model jest za duży — limit to {MODEL_MAX_BYTES // (1024 * 1024)} MB."}), 413
    if glb[:4] != GLB_MAGIC or int.from_bytes(glb[4:8], "little") != 2:
        return jsonify({"error": "To nie jest plik glTF 2.0 (.glb). Z Blendera: File → Export → glTF 2.0, "
                                 "format „glTF Binary”. Plików .blend i .obj nie czytamy."}), 400
    token = (request.form.get("token") or "").strip()
    if token:
        if not materials.get_template(token):
            return jsonify({"error": f"Nie ma szablonu o tokenie {token!r}."}), 404
        # The map names the OLD file's meshes and islands; dressing the new mesh with it put the
        # print on the wrong faces. Cleared, so the next admin pairing view fits the new file.
        materials.update_template(token, {"model_map": None})
    else:
        page = request.files.get("page")
        if page is None:
            return jsonify({"error": "Wgraj stronę szablonu — PDF z wykrojnikiem albo PNG."}), 400
        page_bytes = page.read(TEMPLATE_SOURCE_MAX_BYTES + 1)
        if len(page_bytes) > TEMPLATE_SOURCE_MAX_BYTES:
            return jsonify({"error": "Strona szablonu jest za duża."}), 413
        source_pdf, page_mm, problem = _page_as_pdf(page_bytes, request.form)
        if problem:
            return jsonify({"error": problem}), 400
        # No bleed: the page is the supplier's own print area. A safe margin, because the demo print
        # and the check both need one (a template without a safe area has no demo); the panel's
        # own default, editable on the template's row afterwards.
        template, problem = _template_from_payload({
            "name": request.form.get("name"), "kind": "sheet", "scale": 1, "bleed_mm": 0,
            "safe_mm": MODEL_PAGE_SAFE_MM,
            "page_mm": page_mm, "outlines": [], "material": request.form.get("material"),
            "source_name": page.filename or "", "note": request.form.get("note")})
        if problem:
            return jsonify({"error": problem}), 400
        try:
            stored = materials.upsert_template(template)
        except materials.MaterialError as error:
            return jsonify({"error": str(error)}), 400
        token = stored["token"]
        materials.save_template_source(token, source_pdf)
    materials.save_template_source(token, glb, suffix=materials.MODEL_SUFFIX)
    return jsonify({"template": materials.get_template(token), "templates": materials.load_templates()})


def _page_as_pdf(data, form):
    """The uploaded page as a one-page PDF the sheet machinery reads: (pdf_bytes, [w, h] mm, None) or
    (None, None, problem). A PDF keeps the chosen page alone (`from_template` always draws page 1 of
    the source); a picture is laid on a page of the typed size."""
    if data[:5] == b"%PDF-":
        import pikepdf as _pikepdf
        try:
            page_index = max(0, int(form.get("page_number") or 1) - 1)
        except ValueError:
            return None, None, "Numer strony musi być liczbą."
        try:
            with _pikepdf.open(io.BytesIO(data)) as source:
                if page_index >= len(source.pages):
                    return None, None, f"Ten PDF ma {len(source.pages)} stron."
                single = _pikepdf.new()
                single.pages.append(source.pages[page_index])
                out = io.BytesIO()
                single.save(out)
            width_mm, height_mm = outline.page_size_mm(out.getvalue(), 0)
        except Exception:                           # noqa: BLE001 — not a readable PDF is the answer
            return None, None, "To nie jest czytelny plik PDF."
        return out.getvalue(), [round(width_mm, 2), round(height_mm, 2)], None
    try:
        width_mm, height_mm = float(form.get("width_mm")), float(form.get("height_mm"))
    except (TypeError, ValueError):
        return None, None, "Dla obrazka podaj szerokość i wysokość strony w mm."
    if width_mm <= 0 or height_mm <= 0:
        return None, None, "Szerokość i wysokość strony muszą być dodatnie."
    from PIL import Image
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas
    try:
        picture = Image.open(io.BytesIO(data))
        picture.load()
    except Exception:                               # noqa: BLE001 — not a picture is the answer
        return None, None, "Strona szablonu musi być plikiem PDF, PNG albo JPG."
    out = io.BytesIO()
    pdf = canvas.Canvas(out, pagesize=(width_mm * mm, height_mm * mm))
    pdf.drawImage(ImageReader(picture.convert("RGB")), 0, 0, width_mm * mm, height_mm * mm)
    pdf.showPage()
    pdf.save()
    return out.getvalue(), [width_mm, height_mm], None


@app.route("/api/admin/templates/<token>/model-map", methods=["PUT"])
@require_admin
def api_admin_model_map(token):
    """How the model's faces wear the page, from the pairing view: {faces: [{mesh, island, affine, …}]}."""
    if not _has_model(token):
        return jsonify({"error": "Ten szablon nie ma modelu 3D."}), 404
    cleaned, problem = _model_map(request.get_json(silent=True) or {})
    if problem:
        return jsonify({"error": problem}), 400
    try:
        updated = materials.update_template(token, {"model_map": cleaned})
    except materials.MaterialError as error:
        return jsonify({"error": str(error)}), 400
    if not updated:
        return jsonify({"error": f"Nie ma szablonu o tokenie {token!r}."}), 404
    return jsonify({"template": updated})


def _model_map(raw):
    """(map, None) or (None, problem). Only what the viewer needs is checked — which island of which
    mesh, and two affine rows of 3 (UV) or 4 (XYZ) finite numbers; the pairs and the fit's own notes
    (source, residual, turn, mirror) ride along for the pairing view to reopen."""
    import math

    faces = raw.get("faces")
    if not isinstance(faces, list):
        return None, "Mapowanie musi mieć listę „faces”."
    cleaned = []
    for entry in faces:
        if not isinstance(entry, dict):
            return None, "Każda strona mapowania musi być obiektem."
        try:
            mesh, island = int(entry.get("mesh")), int(entry.get("island"))
        except (TypeError, ValueError):
            return None, "Strona mapowania potrzebuje numeru siatki i wyspy."
        affine = entry.get("affine")
        rows_ok = (isinstance(affine, list) and len(affine) == 2
                   and all(isinstance(row, list) and len(row) in (3, 4) for row in affine)
                   and len(affine[0]) == len(affine[1])
                   and all(isinstance(v, (int, float)) and math.isfinite(v) for row in affine for v in row))
        if not rows_ok or mesh < 0 or island < 0:
            return None, f"Strona {mesh}:{island} ma niepoprawne mapowanie."
        kept = {"mesh": mesh, "island": island, "affine": [[float(v) for v in row] for row in affine]}
        for key in ("name", "source", "residual", "turn", "mirror", "pairs", "space"):
            if key in entry:
                kept[key] = entry[key]
        if entry.get("side") == "back":  # wears the sheet's second page (a two-sided wall's back)
            kept["side"] = "back"
        cleaned.append(kept)
    return {"faces": cleaned}, None


IDENTIFY_MAX_BYTES = 64 * 1024 * 1024


def _cors_origin():
    """The requesting shop's origin when it is one the editor may return to (RETURN_ORIGINS_ENV),
    else None: the same allowlist decides who may read `/api/identify` from a browser."""
    origin = (request.headers.get("Origin") or "").strip()
    return origin if origin and _return_url(origin + "/") else None


def _with_cors(response):
    origin = _cors_origin()
    if origin:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
    return response


@app.route("/api/identify", methods=["POST", "OPTIONS"])
def api_identify():
    """Which template a PDF belongs to, by its die-lines (fingerprint.py) — no login, no verdict.

    A shop's product page asks this when a visitor uploads a filled template: "is this the siatka of
    the product on screen, or another one's?" Public like the templates themselves; readable from a
    browser only on the origins the editor may return to."""
    if request.method == "OPTIONS":
        response = Response(status=204)
        response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        return _with_cors(response)
    upload = request.files.get("file")
    if upload is None:
        return _with_cors(jsonify({"error": "Nie wybrano pliku."})), 400
    data = upload.read(IDENTIFY_MAX_BYTES + 1)
    if len(data) > IDENTIFY_MAX_BYTES:
        return _with_cors(jsonify({"error": "Plik jest za duży do rozpoznania."})), 413
    try:
        page_index = max(int(request.form.get("page") or 0), 0)
    except ValueError:
        page_index = 0
    try:
        page_mm = identify.page_size_mm(data, page_index)
        uploaded = outline.candidates(data, page_index)
    except Exception:                               # noqa: BLE001 — not a readable PDF is the answer
        return _with_cors(jsonify({"error": "To nie jest czytelny plik PDF.", "matches": [], "best": None})), 400
    stamped = identify.read_stamp(data, page_index)
    ranked = fingerprint.rank(materials.load_templates(), page_mm, uploaded)
    decisive = fingerprint.best(ranked)
    stamp_token = stamped["stamp"].get("template") if stamped else None
    if stamp_token and materials.get_template(stamp_token):
        decisive = {"token": stamp_token, "name": materials.get_template(stamp_token).get("name"), "matched": None, "outlines": None}
    return _with_cors(jsonify({"page_mm": [round(v, 1) for v in page_mm], "matches": ranked, "best": decisive}))


@app.route("/api/templates")
def api_templates():
    """What a customer may see: the name, the finished size and the token to order against.

    The outline itself is not published — a customer picks a template, they do not need its geometry,
    and the shape of somebody's die is not a thing to hand out for free.
    """
    listed = [{
        "token": t.get("token"),
        "name": t.get("name"),
        "page_mm": t.get("page_mm"),
        "trim_mm": t.get("trim_mm"),
        # The size the price list sells the flag as — what the caption under a template reads; a sheet of
        # panels at 1:N has none, and says its scale instead.
        "finished_mm": _finished_mm(t),
        "kind": t.get("kind"),
        "scale": t.get("scale"),
        "sides": t.get("sides") or 1,
        # How many lines of each kind, so a customer sees "this one creases" without getting the
        # geometry of somebody's die.
        "lines": sorted({o.get("type") for o in t.get("outlines") or []}),
        "bleed_mm": t.get("bleed_mm"),
        "safe_mm": t.get("safe_mm"),
        # The safe area's own size — the advertising surface a customer actually gets.
        "safe_size_mm": _safe_size_mm(t),
        "sewn_sides_mm": t.get("sewn_sides_mm"),
        "material": t.get("material"),
        "note": t.get("note"),
        # A product with a model of its own (admin „Modele 3D"): /model/<token> shows that, not a flag.
        "has_model": _has_model(t.get("token")),
    } for t in materials.load_templates()]
    _save_safe_sizes()
    return jsonify({"templates": listed})


# A Vento template's page is the finished flag plus 100 mm on every side — hem, tunnel and bleed
# together — so the size the price list sells (60×220, 75×220 …) is page − 200 mm on both axes,
# the same key the mast and the sticker sheets already use. The cut outline (`trim_mm`) is the
# hem, ~13 cm wider than the flag, and it misled the captions until 2026-09-10.
VENTO_FINISHED_INSET_MM = 200.0
_VENTO_NAME = re.compile(r"\b(vento|play)\b", re.IGNORECASE)


def _finished_mm(template):
    """(w, h) the customer orders the product as: page − 200 mm for a Vento flag, the cut outline
    for anything else, or None when neither is known."""
    page = template.get("page_mm") or []
    if _VENTO_NAME.search(template.get("name") or "") and len(page) == 2:
        return [round(float(page[0]) - VENTO_FINISHED_INSET_MM, 1),
                round(float(page[1]) - VENTO_FINISHED_INSET_MM, 1)]
    trim = template.get("trim_mm") or []
    # A sheet of panels at 1:N has no one finished size („Balon Flash 47x22 cm" named a 4 m balloon, 2026-10-23).
    if len(trim) != 2 or template.get("kind") == "sheet":
        return None
    # A flat template drawn at 1:N (Ultima's Formulate walls at 1:4) is ordered at full size.
    scale = from_template.scale_of(template)
    return [float(trim[0]) * scale, float(trim[1]) * scale]


# Deriving a template's safe outline costs about a second, and the landing page asks for the whole
# list twice — uncached that was 26 s of spinner (Shyeline, 2026-09-03). Keyed on the store's
# modification time, so an admin's edit invalidates every entry at once.
#
# That cache dies with the process, and the first list after a start then derived every template again
# while the ERP's „3D" product field waited on it. So the sizes are also kept in a file beside the
# store, one entry per template, keyed on the template's own content and on the modules derive() runs:
# an admin's edit costs one derive, not the whole list (2026-12-23).
_safe_size_cache = {"stamp": None, "sizes": {}, "stored": {}, "kept": {}, "dirty": False}
_DERIVE_MODULES = (from_template, offset, shape, lines)
_DERIVE_CODE = "-".join(str(int(os.path.getmtime(module.__file__))) for module in _DERIVE_MODULES)


def _safe_sizes_path():
    return os.path.join(os.path.dirname(materials.DEFAULT_STORE), "state", "safe-sizes.json")


def _read_safe_sizes():
    """The sizes kept on disk as {key: [w, h]}; nothing when the file is missing or unreadable."""
    try:
        with open(_safe_sizes_path(), encoding="utf-8") as handle:
            stored = json.load(handle)
    except (OSError, ValueError):
        return {}
    return stored if isinstance(stored, dict) else {}


def _save_safe_sizes():
    """Write the sizes this list used, once per list that derived something new."""
    if not _safe_size_cache["dirty"]:
        return
    _safe_size_cache["dirty"] = False
    path = _safe_sizes_path()
    temporary = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(_safe_size_cache["kept"], handle)
        os.replace(temporary, path)
    except OSError as error:
        logger.warning("safe sizes not saved: %s", error)


def _safe_size_key(template):
    content = json.dumps(template, sort_keys=True, default=str) + _DERIVE_CODE
    return hashlib.sha1(content.encode("utf-8")).hexdigest()


def _safe_size_mm(template):
    """(w, h) of the safe outline's bounding box, or None when the template cannot be drawn."""
    try:
        stamp = os.path.getmtime(materials.DEFAULT_STORE)
    except OSError:
        stamp = None
    if _safe_size_cache["stamp"] != stamp:
        _safe_size_cache.update(stamp=stamp, sizes={}, stored=_read_safe_sizes(), kept={}, dirty=False)
    token = template.get("token")
    if token in _safe_size_cache["sizes"]:
        return _safe_size_cache["sizes"][token]
    key = _safe_size_key(template)
    size = _safe_size_cache["stored"].get(key)
    if size is None:
        size = _derive_safe_size(template)
        _safe_size_cache["dirty"] = _safe_size_cache["dirty"] or size is not None
    if size is not None:                             # a failed derive is tried again after a restart
        _safe_size_cache["kept"][key] = size
    _safe_size_cache["sizes"][token] = size
    return size


def _derive_safe_size(template):
    try:
        drawing, _notes = from_template.derive(template)
        points = [p for entry in drawing.get("safe") or [] for p in offset.flatten(entry)]
        if len(points) >= 3:
            xs, ys = [p[0] for p in points], [p[1] for p in points]
            return [round(max(xs) - min(xs), 1), round(max(ys) - min(ys), 1)]
    except Exception:                                # noqa: BLE001 — a list entry, not a verdict
        pass
    return None


@app.route("/api/admin/rules", methods=["GET"])
@require_admin
def api_admin_rules():
    """Every rule a shop can re-grade, with what it is currently set to.

    The rule IDS are the contract, not the function names: a shop's saved severities are keyed on
    them, and they are also the prefix of the message codes that word each rule.
    """
    return jsonify({"rule_ids": list(rules.RULE_IDS),
                    "levels": list(materials.RULE_LEVELS),
                    "labels": {rule_id: _rule_label(rule_id) for rule_id in rules.RULE_IDS},
                    "groups": dict(rules.RULE_GROUPS),
                    "overrides": materials.load_rule_levels()})


def _rule_label(rule_id):
    """What this rule SAYS when it finds something, as the label for its severity control.

    Reusing the rule's own wording beats maintaining a second list of human names: an admin deciding
    how serious a rule is wants to read the sentence a customer would get, and a shop that reworded
    that sentence sees its own words here.
    """
    return messages.render_label(rules.RULE_LABELS[rule_id], materials.load_messages())


@app.route("/api/admin/rules", methods=["POST"])
@require_admin
def api_admin_save_rules():
    payload = request.get_json(silent=True) or {}
    saved = materials.save_rule_levels(payload.get("rules") or {})
    return jsonify({"overrides": saved})


@app.route("/health")
def health():
    return jsonify({"ok": True, "materials": len(materials.load()),
                    "admin_configured": bool(admin_token())})


if __name__ == "__main__":       # pragma: no cover — development convenience only
    # threaded=True: Werkzeug serves single-threaded by default, so one slow request (the
    # demo artwork lives on a network share) queued EVERY navigation behind it — the shop
    # measured 30-60 s page changes.
    app.run(host="127.0.0.1", port=5099, debug=False, threaded=True)
