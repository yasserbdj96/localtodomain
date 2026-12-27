"""LocalToDomain server. Port 8766: public traffic (via Caddy). Port 8767: LAN dashboard and clients."""
import asyncio, base64, hashlib, ipaddress, itertools, json, os, re, secrets, time, uuid
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

import httpx, uvicorn, websockets
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

INGRESS_PORT = int(os.getenv("LTD_INGRESS_PORT", "8766"))
LAN_PORT = int(os.getenv("LTD_LAN_PORT", "8767"))
BASE = Path(__file__).parent
DATA = Path(os.getenv("LTD_DATA", BASE / "data" / "routes.json"))
SETTINGS = DATA.with_name("settings.json")
STATS = DATA.with_name("stats.json")


def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + "$" + hashlib.scrypt(pw.encode(), salt=salt.encode(), n=2**14, r=8, p=1).hex()


def check_pw(pw, stored):
    return bool(stored) and secrets.compare_digest(hash_pw(pw, stored.split("$")[0]), stored)


if SETTINGS.exists():
    cfg = json.loads(SETTINGS.read_text())
else:  # first run: seed from the environment
    _pw = os.getenv("LTD_ADMIN_PASSWORD", "")
    cfg = {"token": os.getenv("LTD_TOKEN", ""), "domain": os.getenv("LTD_DOMAIN", "").lower(),
           "password": hash_pw(_pw) if _pw else ""}
TOKEN, DOMAIN = cfg["token"], cfg["domain"]


def save_cfg():
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS.with_suffix(".tmp")
    tmp.touch(mode=0o600)
    tmp.write_text(json.dumps(cfg, indent=2))
    tmp.replace(SETTINGS)


def apply_settings(data):
    """Validate and apply dashboard settings. Returns True if the token changed."""
    global TOKEN, DOMAIN
    domain = str(data.get("domain", DOMAIN)).strip().lower()
    if domain and not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", domain):
        raise ValueError("Enter a domain like example.com")
    token = secrets.token_hex(32) if data.get("regenerate_token") else str(data.get("token") or TOKEN)
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", token):
        raise ValueError("Token: 16+ letters, numbers, - or _")
    password = str(data.get("password") or "")
    if password and len(password) < 10:
        raise ValueError("Password needs 10+ characters")
    if password:
        cfg["password"] = hash_pw(password)
        sessions.clear()  # everyone signs in again
    if "geo" in data:
        cfg["geo"] = bool(data["geo"])
    changed = token != TOKEN
    cfg.update(domain=domain, token=token)
    TOKEN, DOMAIN = token, domain
    save_cfg()
    return changed


MAX_BODY = 10 * 1024 * 1024  # tunnel routes only; direct routes stream
RESERVED = {"cloud", "tunnel", "www", "mail", "ftp", "admin", "api", "proxmox"}
HOP = {"connection", "keep-alive", "transfer-encoding", "upgrade", "te", "trailer",
       "proxy-authorization", "proxy-authenticate"}

saved = json.loads(DATA.read_text()) if DATA.exists() else {}  # dashboard routes
live = {}     # routes registered by clients (memory only)
clients = {}
pending = {}
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
http = httpx.AsyncClient(timeout=httpx.Timeout(300, connect=10), verify=True)


def read_file(name):
    try:
        return (BASE.parent / name).read_text().strip()
    except OSError:
        return ""


VERSION = read_file("VERSION") or "0.0.0"
vt = lambda v: tuple(int(x) for x in v.split("."))


async def latest_version():
    repo = read_file("REPO")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or repo == "OWNER/REPO":
        raise ValueError("Update source is not configured")
    try:
        r = await http.get(f"https://github.com/{repo}/releases/latest", timeout=20)
    except httpx.HTTPError:
        raise ValueError("Cannot reach GitHub")
    m = re.search(r"/tag/v?(\d+\.\d+\.\d+)$", r.headers.get("location", ""))
    if not m:
        raise ValueError("No release found")
    return repo, m.group(1)


async def fetch(url):
    try:
        r = await http.get(url, follow_redirects=True)
        r.raise_for_status()
        return r
    except httpx.HTTPError:
        raise ValueError("Download failed")


async def install_update():
    repo, ver = await latest_version()
    if vt(ver) <= vt(VERSION):
        raise ValueError("Already up to date")
    name = f"{repo.split('/')[1]}-deb-{ver}.deb"
    base = f"https://github.com/{repo}/releases/download/v{ver}/"
    deb = (await fetch(base + name)).content
    sums = (await fetch(base + "SHA256SUMS")).text
    want = next((l.split()[0] for l in sums.splitlines() if l.endswith(name)), "")
    if hashlib.sha256(deb).hexdigest() != want:
        raise ValueError("Checksum mismatch, update cancelled")
    path = Path("/var/tmp") / name
    path.write_bytes(deb)
    try:  # a separate systemd unit, so it survives the restart done by the package
        proc = await asyncio.create_subprocess_exec(
            "systemd-run", "--no-block", "--unit=ltd-update", "--setenv=DEBIAN_FRONTEND=noninteractive",
            "apt-get", "install", "-y", str(path))
        failed = await proc.wait()
    except OSError:
        failed = 1
    if failed:
        raise ValueError("Could not start the updater")


ddns = {"ip": "", "ok": None, "message": "Not configured", "time": 0}
ddns_http = httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(local_address="0.0.0.0"), timeout=30)  # IPv4 only
PROVIDERS = ("relay", "cloudflare", "webhook")


def ddns_provider():
    return cfg.get("ddns_provider") or ("relay" if cfg.get("ddns_url") else "")


async def public_ip():
    for url in ("https://api.ipify.org", "https://ipv4.icanhazip.com", "https://checkip.amazonaws.com"):
        try:
            ip = (await ddns_http.get(url)).text.strip()
            if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip):
                return ip
        except httpx.HTTPError:
            pass
    raise ValueError("Could not detect your public IP")


async def ddns_relay():
    data = (await ddns_http.post(cfg["ddns_url"], headers={"X-LTD-Key": cfg["ddns_key"]})).json()
    if not data.get("ok"):
        raise ValueError(str(data.get("message") or "The relay refused the request"))
    return data.get("ip", ""), [str(x) for x in data.get("changed", [])]


async def ddns_cloudflare(ip):
    api, h = "https://api.cloudflare.com/client/v4", {"Authorization": "Bearer " + cfg["ddns_cf_token"]}
    r = (await ddns_http.get(f"{api}/zones", params={"name": DOMAIN}, headers=h)).json()
    if not r.get("success") or not r.get("result"):
        raise ValueError("Cloudflare: zone not found, or the token is not allowed to use it")
    zone, done = r["result"][0]["id"], []
    for name in [n.strip() for n in cfg.get("ddns_names", "*").split(",") if n.strip()]:
        fqdn = DOMAIN if name == "@" else f"{name}.{DOMAIN}"
        found = (await ddns_http.get(f"{api}/zones/{zone}/dns_records", params={"type": "A", "name": fqdn}, headers=h)).json().get("result") or []
        body = {"type": "A", "name": fqdn, "content": ip, "ttl": 300, "proxied": False}
        if not found:
            resp = await ddns_http.post(f"{api}/zones/{zone}/dns_records", json=body, headers=h)
        elif found[0]["content"] != ip:
            resp = await ddns_http.put(f"{api}/zones/{zone}/dns_records/{found[0]['id']}", json=body, headers=h)
        else:
            continue
        if not resp.json().get("success"):
            raise ValueError("Cloudflare refused the update for " + fqdn)
        done.append(name)
    return done


async def ddns_webhook(ip):
    auth = (cfg["ddns_user"], cfg.get("ddns_pass", "")) if cfg.get("ddns_user") else None
    r = await ddns_http.get(cfg["ddns_hook"].replace("{ip}", ip), auth=auth)
    text = r.text.strip()
    if r.status_code >= 400 or text.lower().startswith(("ko", "badauth", "abuse", "nohost", "911", "notfqdn", "badagent")):
        raise ValueError("Provider answered: " + (text[:60] or f"HTTP {r.status_code}"))
    return [text[:60] or "OK"]


async def ddns_ping(force=False):
    p = ddns_provider()
    if p not in PROVIDERS:
        ddns.update(ok=None, message="Not configured")
        return
    try:
        if p == "relay":
            ip, changed = await ddns_relay()
        else:
            ip = await public_ip()
            if ip == ddns["ip"] and ddns["ok"] and not force:
                ddns["time"] = int(time.time())
                return
            changed = await (ddns_cloudflare if p == "cloudflare" else ddns_webhook)(ip)
        ddns.update(ok=True, ip=ip, message="Updated " + ", ".join(changed) if changed else "IP unchanged")
    except (httpx.HTTPError, ValueError, KeyError, AttributeError) as exc:
        ddns.update(ok=False, message=str(exc) if isinstance(exc, ValueError) else "Could not reach the provider")
    ddns["time"] = int(time.time())


async def ddns_loop():
    await asyncio.sleep(5)
    while True:
        try:
            await ddns_ping()
        except Exception:
            ddns.update(ok=False, message="Unexpected error")
        await asyncio.sleep(max(1, int(cfg.get("ddns_every", 5))) * 60)


def apply_ddns(data):
    old = lambda k: cfg.get(k, "")
    provider = str(data.get("provider", ddns_provider())).strip()
    if provider and provider not in PROVIDERS:
        raise ValueError("Unknown provider")
    url, hook = (str(data.get(k, old(f))).strip() for k, f in (("url", "ddns_url"), ("hook", "ddns_hook")))
    for u in (url, hook):
        if u and not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d+)?(/[^\s#@]*)?", u):
            raise ValueError("Addresses must start with https://")
    names = str(data.get("names") or old("ddns_names") or "*").strip().lower()
    if not re.fullmatch(r"(@|\*|[a-z0-9-]+)(\s*,\s*(@|\*|[a-z0-9-]+))*", names):
        raise ValueError("Records: names like *, cloud, tunnel separated by commas")
    every = int(data.get("every") or old("ddns_every") or 5)
    if not 1 <= every <= 1440:
        raise ValueError("Interval must be 1 to 1440 minutes")
    new = {"ddns_provider": provider, "ddns_url": url, "ddns_hook": hook, "ddns_names": names, "ddns_every": every,
           "ddns_user": str(data.get("user", old("ddns_user"))).strip(),
           "ddns_key": str(data.get("key") or old("ddns_key")),
           "ddns_cf_token": str(data.get("cf_token") or old("ddns_cf_token")),
           "ddns_pass": str(data.get("pass") or old("ddns_pass"))}
    if provider == "relay" and not (url and len(new["ddns_key"]) >= 16):
        raise ValueError("Relay needs the update address and a key of 16+ characters")
    if provider == "cloudflare" and not (new["ddns_cf_token"] and DOMAIN):
        raise ValueError("Cloudflare needs an API token, and your domain set above")
    if provider == "webhook" and "{ip}" not in hook:
        raise ValueError("The update URL must contain {ip}")
    cfg.update(new)
    save_cfg()
    ddns.update(ip="", ok=None, message="Saved. Press Update now.")


def valid_name(name):
    return bool(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", name))


def same(a, b):
    return bool(b) and secrets.compare_digest(a.encode(), b.encode())


def name_of(conn):
    host = conn.headers.get("host", "").split(":")[0].lower()
    return host[:-len(DOMAIN) - 1] if host.endswith("." + DOMAIN) else ""


def is_lan(conn):
    return conn.scope["server"][1] == LAN_PORT


# ---------- pause state, usage and history ----------
KEEP_DAYS = 90
CHECK_EVERY = 60  # seconds between status checks
stats = {"paused_routes": [], "inspect_off": [], "users": {}, "history": {}, "traffic": {}, "events": []}
try:
    stats.update(json.loads(STATS.read_text()))
except (OSError, ValueError):
    pass
health = {}   # route name -> "up" | "down" | "paused"
sockets_open = {}  # route name -> open direct WebSockets


def today():
    return time.strftime("%Y-%m-%d")


def save_stats():
    oldest = time.strftime("%Y-%m-%d", time.localtime(time.time() - KEEP_DAYS * 86400))
    for days in [*stats["history"].values(), stats["traffic"]]:
        for day in [d for d in days if d < oldest]:
            del days[day]
    STATS.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATS.with_suffix(".tmp")
    tmp.write_text(json.dumps(stats))
    tmp.replace(STATS)


def log_event(text):
    stats["events"] = [{"time": int(time.time()), "text": text}] + stats["events"][:199]


def user_of(client):
    return stats["users"].get(client["key"], {})


def count_request(name, status, client=None, received=0, sent=0):
    day = stats["traffic"].setdefault(today(), {})
    day[name] = day.get(name, 0) + 1
    if client:
        u = user_of(client)
        if u:
            u["requests"] += 1
            u["errors"] += status >= 500
            u["received"] += received
            u["sent"] += sent
            u["last_seen"] = int(time.time())


async def route_state(name, route):
    if name in stats["paused_routes"]:
        return "paused"
    if route["type"] == "tunnel":
        if client_for(name)[0]:
            return "up"
        held = any(user_of(c).get("paused") and serves(c, name, route) for c in clients.values())
        return "paused" if held else "down"
    u = urlsplit(route["target"])
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(u.hostname, u.port or (443 if u.scheme == "https" else 80)), 3)
        writer.close()
        return "up"
    except (OSError, asyncio.TimeoutError, ValueError):
        return "down"


async def check_routes(sample=False):
    """Refresh route status. With sample=True, also add it to the daily history."""
    routes = {**live, **saved}
    states = await asyncio.gather(*(route_state(n, r) for n, r in routes.items()))
    for name, state in zip(routes, states):
        before = health.get(name)
        if before and before != state and "paused" not in (before, state):
            log_event(f"Route {name} " + ("is back online" if state == "up" else "went offline"))
        health[name] = state
        if sample:
            day = stats["history"].setdefault(name, {}).setdefault(today(), {"up": 0, "down": 0, "paused": 0})
            day[state] += 1


async def monitor_loop():
    await asyncio.sleep(10)  # give clients time to reconnect after a restart
    while True:
        try:
            await check_routes(sample=True)
            save_stats()
        except Exception as exc:
            print("Status check failed:", exc, flush=True)
        await asyncio.sleep(CHECK_EVERY)


def serves(client, name, route):
    if "client" in route:
        return client["id"] == route["client"]
    return client["allow"] == "any" or route["port"] in client["allow"]


def client_for(name):
    """Find the connected client that serves a tunnel route."""
    route = saved.get(name) or live.get(name)
    if not route or route["type"] != "tunnel":
        return None, None
    for c in clients.values():
        if serves(c, name, route) and not user_of(c).get("paused"):
            return c, route["port"]
    return None, route["port"]


def save():
    DATA.parent.mkdir(parents=True, exist_ok=True)
    tmp = DATA.with_suffix(".tmp")
    tmp.write_text(json.dumps(saved, indent=2))
    tmp.replace(DATA)


# ---------- countries ----------
geo = {}           # public IP -> {"code", "country"}
geo_busy = set()
geo_tasks = set()  # keeps references to running lookups


async def geo_lookup(ip):
    try:
        data = (await http.get(f"https://ipwho.is/{ip}", timeout=8)).json()
        if data.get("success"):
            found = {"code": str(data.get("country_code", "")), "country": str(data.get("country", ""))}
        else:
            found = {"code": "", "country": "Unknown"}
    except (httpx.HTTPError, ValueError, AttributeError):
        found = {"code": "", "country": "Unknown"}
    if len(geo) >= 2000:
        geo.clear()
    geo[ip] = found
    geo_busy.discard(ip)


def region(ip):
    """Country of an address. Returns at once; unknown public IPs are looked up in the background."""
    try:
        if not ipaddress.ip_address(ip).is_global:
            return {"code": "LAN", "country": "Local network"}
    except ValueError:
        return {"code": "", "country": ""}
    if not cfg.get("geo", True):
        return {"code": "", "country": ""}
    if ip not in geo and ip not in geo_busy and len(geo_busy) < 5:
        geo_busy.add(ip)
        task = asyncio.create_task(geo_lookup(ip))
        geo_tasks.add(task)
        task.add_done_callback(geo_tasks.discard)
    return geo.get(ip, {"code": "", "country": ""})


# ---------- request log (memory only, cleared on restart) ----------
LOG_SIZE = 500
logs = deque(maxlen=LOG_SIZE)
log_ids = itertools.count(1)
SECRET_HEADERS = {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key", "x-auth-token"}
SECRET_QUERY = re.compile(r"(?i)((?:^|&)[^=&]*(?:token|key|secret|pass|pwd|auth|sig|code|session)[^=&]*=)[^&]*")


def visitor_ip(conn):
    ip = conn.client.host if conn.client else ""
    if ip == "127.0.0.1":  # came through Caddy, which sets this header
        ip = conn.headers.get("x-forwarded-for", ip).split(",")[-1].strip()
    return ip


def safe_headers(raw):
    out = []
    for k, v in raw:
        k, v = k.decode("latin-1"), v.decode("latin-1")
        out.append([k, "(hidden)" if k.lower() in SECRET_HEADERS else v[:500]])
    return out[:60]


def log_request(conn, name, route, status, started, response_headers=(), error=""):
    if name in stats["inspect_off"]:
        return
    length = lambda pairs: next((int(v) for k, v in pairs
                                 if k.lower() == b"content-length" and v.isdigit()), None)
    query = SECRET_QUERY.sub(r"\1(hidden)", conn.url.query)
    logs.appendleft({
        "id": next(log_ids), "time": time.time(), "route": name, "type": route["type"],
        "host": conn.headers.get("host", ""), "method": conn.scope.get("method", "WS"),
        "path": conn.url.path[:500] + ("?" + query[:500] if query else ""),
        "status": status, "ms": round((time.monotonic() - started) * 1000), "ip": visitor_ip(conn),
        "received": length(conn.headers.raw), "sent": length(response_headers), "error": error,
        "request": safe_headers(conn.headers.raw), "response": safe_headers(response_headers)})


def problem(text, status):
    """An error answered by LocalToDomain itself; the text also goes to the request log."""
    response = Response(text, status)
    response.ltd_error = text
    return response


# ---------- sign in ----------
SESSION_DAYS = 7
sessions = {}  # sha256(cookie) -> expiry time
failures = {}  # IP -> (failed tries, time of last one)


def session_key(request):
    return hashlib.sha256(request.cookies.get("ltd_session", "").encode()).hexdigest()


def signed_in(request):
    return sessions.get(session_key(request), 0) > time.time()


async def login(request):
    ip, now = visitor_ip(request), time.time()
    count, last = failures.get(ip, (0, 0))
    if now - last > 60:
        count = 0
    if count >= 5:
        return JSONResponse({"error": "Too many tries. Wait one minute."}, 429)
    try:
        password = str((await request.json())["password"])[:200]
    except (ValueError, KeyError, TypeError):
        return JSONResponse({"error": "Enter your password"}, 400)
    failures[ip] = (count + 1, now)  # counted before checking, so parallel tries count too
    if not check_pw(password, cfg["password"]):
        log_event(f"Failed sign-in from {ip}")
        save_stats()
        await asyncio.sleep(1)
        return JSONResponse({"error": "Wrong password"}, 403)
    failures.pop(ip, None)
    for old in [k for k, v in sessions.items() if v <= now]:
        del sessions[old]
    token = secrets.token_urlsafe(32)
    sessions[hashlib.sha256(token.encode()).hexdigest()] = now + SESSION_DAYS * 86400
    response = JSONResponse({"ok": True})
    response.set_cookie("ltd_session", token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="strict",
                        secure=request.headers.get("x-forwarded-proto") == "https")
    return response


download_lock = asyncio.Lock()


async def release_file(kind, suffix=""):
    """The client from the latest GitHub release, checked and kept until a newer one appears."""
    repo, ver = await latest_version()
    name = f"{repo.split('/')[1]}-{kind}-{ver}{suffix}"
    path = DATA.parent / "cache" / name
    async with download_lock:
        if not path.is_file():
            base = f"https://github.com/{repo}/releases/download/v{ver}/"
            data = (await fetch(base + name)).content
            sums = (await fetch(base + "SHA256SUMS")).text
            want = next((l.split()[0] for l in sums.splitlines() if l.endswith(name)), "")
            if hashlib.sha256(data).hexdigest() != want:
                raise ValueError("Checksum mismatch")
            path.parent.mkdir(parents=True, exist_ok=True)
            for old in path.parent.glob(f"*-{kind}-*"):
                old.unlink()
            tmp = path.with_name("download.tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
    return path


async def send_client(filename, kind, suffix=""):
    """Latest release first; a file copied into the data folder is the fallback."""
    try:
        return FileResponse(await release_file(kind, suffix), filename=filename)
    except (ValueError, OSError) as exc:
        local = DATA.parent / filename
        if local.is_file():
            return FileResponse(local, filename=filename)
        return Response(f"No {filename} available: {exc}", 404)


def client_download():
    """Where the dashboard offers the Windows client from."""
    repo = read_file("REPO")
    released = re.fullmatch(r"[\w.-]+/[\w.-]+", repo) and repo != "OWNER/REPO"
    if released or (DATA.parent / "localtodomain.exe").is_file():
        return "/download/localtodomain.exe"
    return ""


def client_script():
    """The Python client, with this server's version written into it."""
    for path in (BASE / "localtodomain.py", BASE.parent / "client" / "localtodomain.py"):
        if path.is_file():
            return path.read_text().replace('or "0.0.0"', f'or "{VERSION}"', 1)
    return ""


# ---------- dashboard (LAN port only) ----------
async def admin(request, path):
    json_body = request.headers.get("content-type", "").startswith("application/json")
    if path == "api/login" and request.method == "POST":
        return await login(request) if json_body else JSONResponse({"error": "JSON required"}, 415)
    if path == "" and request.method == "GET":
        page = "dashboard.html" if signed_in(request) else "login.html"
        return FileResponse(BASE / page, headers={"Cache-Control": "no-store"})
    # no sign-in: these hold no secrets, and a Linux server can fetch them with curl
    if path == "download/localtodomain.py" and request.method == "GET" and client_script():
        return Response(client_script(), media_type="text/x-python")
    if path == "download/localtodomain" and request.method == "GET":
        return await send_client("localtodomain", "linux")
    if not signed_in(request):
        return JSONResponse({"error": "Sign in required"}, 401)

    if path == "api/logout" and request.method == "POST":
        if not json_body:
            return JSONResponse({"error": "JSON required"}, 415)
        sessions.pop(session_key(request), None)
        response = JSONResponse({"ok": True})
        response.delete_cookie("ltd_session")
        return response
    if path == "download/localtodomain.exe" and request.method == "GET":
        return await send_client("localtodomain.exe", "win", ".exe")
    if path == "api/client" and request.method == "GET":
        return JSONResponse({"download": client_download(), "script": bool(client_script()),
                             "binary": bool(client_download()) or (DATA.parent / "localtodomain").is_file()})
    if path == "api/logs" and request.method == "GET":
        rows = [{**{k: v for k, v in e.items() if k not in ("request", "response")},
                 "region": region(e["ip"])} for e in logs]
        return JSONResponse({"logs": rows, "keep": LOG_SIZE})
    if path.startswith("api/logs/") and request.method == "GET":
        entry = next((e for e in logs if str(e["id"]) == path[9:]), None)
        if entry:
            return JSONResponse({**entry, "region": region(entry["ip"])})
    if path == "api/clear" and request.method == "POST":
        if not json_body:
            return JSONResponse({"error": "JSON required"}, 415)
        try:
            what = (await request.json())["what"]
        except (ValueError, KeyError, TypeError):
            what = ""
        if what == "logs":
            logs.clear()
        elif what == "events":
            stats["events"] = []
        elif what == "status":
            stats["history"] = {}
        elif what == "traffic":
            stats["traffic"] = {}
        else:
            return JSONResponse({"error": "Choose what to clear"}, 400)
        save_stats()
        return JSONResponse({"ok": True})
    inspect = re.fullmatch(r"api/routes/([a-z0-9-]+)/inspect", path)
    if inspect and request.method == "POST":
        if not json_body:
            return JSONResponse({"error": "JSON required"}, 415)
        name = inspect.group(1)
        try:
            on = bool((await request.json())["on"])
        except (ValueError, KeyError, TypeError):
            return JSONResponse({"error": "Choose on or off"}, 400)
        off = set(stats["inspect_off"])
        (off.discard if on else off.add)(name)
        stats["inspect_off"] = sorted(off)
        save_stats()
        return JSONResponse({"ok": True})
    if path == "api/routes" and request.method == "GET":
        routes = {**live, **saved}
        if any(n not in health for n in routes):
            await check_routes()
        rows = []
        for name, r in routes.items():
            state = health.get(name, "down")
            if r["type"] == "tunnel" or name in stats["paused_routes"]:
                state = await route_state(name, r)  # instant for these, no network needed
            elif state == "paused":
                state = await route_state(name, r)
                health[name] = state
            pc = client_for(name)[0] if r["type"] == "tunnel" else None
            rows.append({"name": name, "type": r["type"], "state": state,
                         "inspect": name not in stats["inspect_off"],
                         "region": region(pc["ip"]) if pc else None,
                         "paused": name in stats["paused_routes"],
                         "target": r.get("target") or f"PC port {r['port']}",
                         "url": f"https://{name}.{DOMAIN}", "saved": name in saved,
                         "today": stats["traffic"].get(today(), {}).get(name, 0)})
        return JSONResponse({"routes": rows})
    if path == "api/pcs" and request.method == "GET":
        pcs = []
        for key, u in stats["users"].items():
            mine = [c for c in clients.values() if c["key"] == key]
            allow = "any" if any(c["allow"] == "any" for c in mine) else sorted(
                {p for c in mine for p in c["allow"]})
            pcs.append({**u, "key": key, "region": region(u.get("ip", "")), "online": bool(mine), "allow": allow,
                        "since": min((c["since"] for c in mine), default=0),
                        "routes": [n for n, r in {**live, **saved}.items()
                                   if r["type"] == "tunnel" and any(serves(c, n, r) for c in mine)]})
        pcs.sort(key=lambda p: (not p["online"], -p["last_seen"]))
        return JSONResponse({"pcs": pcs})
    if path == "api/pcs" and request.method == "POST":
        if not request.headers.get("content-type", "").startswith("application/json"):
            return JSONResponse({"error": "JSON required"}, 415)
        try:
            data = await request.json()
            key, action = str(data["key"]), str(data["action"])
            u = stats["users"][key]
        except (KeyError, ValueError, TypeError):
            return JSONResponse({"error": "That PC was not found"}, 404)
        label = u["host"] or u["ip"]
        mine = [c for c in clients.values() if c["key"] == key]
        if action in ("pause", "resume"):
            u["paused"] = action == "pause"
        elif action in ("block", "unblock"):
            u["blocked"] = action == "block"
        elif action == "forget" and not mine and not u["blocked"]:
            del stats["users"][key]
        elif action != "disconnect":
            return JSONResponse({"error": "That action is not possible now"}, 400)
        done = {"pause": "paused", "resume": "resumed", "block": "blocked", "unblock": "unblocked",
                "disconnect": "disconnected", "forget": "removed from the list"}[action]
        log_event(f"PC {label} {done} by admin")
        if action in ("disconnect", "block"):
            for c in mine:
                await drop_client(c, 4003 if action == "block" else 4001)
        save_stats()
        return JSONResponse({"ok": True})
    if path == "api/history" and request.method == "GET":
        now = time.time()
        days = [time.strftime("%Y-%m-%d", time.localtime(now - i * 86400)) for i in range(KEEP_DAYS - 1, -1, -1)]
        routes = [{"name": n, "days": [stats["history"].get(n, {}).get(d) for d in days]}
                  for n in {**live, **saved}]
        return JSONResponse({"days": days, "routes": routes, "events": stats["events"],
                             "requests": [sum(stats["traffic"].get(d, {}).values()) for d in days]})
    action = re.fullmatch(r"api/routes/([a-z0-9-]+)/(pause|resume)", path)
    if action and request.method == "POST":
        if not request.headers.get("content-type", "").startswith("application/json"):
            return JSONResponse({"error": "JSON required"}, 415)
        name, verb = action.groups()
        if name not in saved and name not in live:
            return JSONResponse({"error": "Route not found"}, 404)
        held = set(stats["paused_routes"])
        (held.add if verb == "pause" else held.discard)(name)
        stats["paused_routes"] = sorted(held)
        health.pop(name, None)
        log_event(f"Route {name} {verb}d by admin")
        if verb == "pause":
            for ws in list(sockets_open.get(name, ())):
                try:
                    await ws.close(1008)
                except Exception:
                    pass
        save_stats()
        return JSONResponse({"ok": True})
    if path == "api/routes" and request.method == "POST":
        if not request.headers.get("content-type", "").startswith("application/json"):
            return JSONResponse({"error": "JSON required"}, 415)
        try:
            data = await request.json()
            name, kind, target = (str(data[k]).strip() for k in ("name", "type", "target"))
            name = name.lower()
            if not valid_name(name) or name == "tunnel":
                raise ValueError("Use letters, numbers and hyphens. 'tunnel' is taken.")
            if name in saved or name in live:
                raise ValueError("That subdomain is already in use.")
            if kind == "direct":
                u = urlsplit(target)
                if u.scheme not in ("http", "https") or not u.hostname or "@" in u.netloc:
                    raise ValueError("Enter a target like http://192.168.1.103:5212")
                u.port  # raises if invalid
                saved[name] = {"type": "direct", "target": f"{u.scheme}://{u.netloc}"}
            elif kind == "tunnel" and name not in RESERVED:
                if not 1 <= int(target) <= 65535:
                    raise ValueError("Port must be 1 to 65535.")
                saved[name] = {"type": "tunnel", "port": int(target)}
            else:
                raise ValueError("That name is reserved for direct routes.")
        except (KeyError, ValueError, TypeError) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        save()
        log_event(f"Route {name} added")
        await check_routes()
        save_stats()
        return JSONResponse({"ok": True})
    if path == "api/update" and request.method == "GET":
        try:
            latest, error = (await latest_version())[1], ""
        except ValueError as exc:
            latest, error = None, str(exc)
        return JSONResponse({"current": VERSION, "latest": latest, "error": error,
                             "newer": bool(latest) and vt(latest) > vt(VERSION)})
    if path == "api/update" and request.method == "POST":
        if not request.headers.get("content-type", "").startswith("application/json"):
            return JSONResponse({"error": "JSON required"}, 415)
        try:
            await install_update()
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        return JSONResponse({"ok": True})
    if path == "api/ddns" and request.method == "GET":
        return JSONResponse({"provider": ddns_provider(), "url": cfg.get("ddns_url", ""), "hook": cfg.get("ddns_hook", ""),
                             "user": cfg.get("ddns_user", ""), "names": cfg.get("ddns_names", "*"),
                             "every": cfg.get("ddns_every", 5), "key_set": bool(cfg.get("ddns_key")),
                             "cf_set": bool(cfg.get("ddns_cf_token")), "pass_set": bool(cfg.get("ddns_pass")), **ddns})
    if path == "api/ddns" and request.method == "POST":
        if not request.headers.get("content-type", "").startswith("application/json"):
            return JSONResponse({"error": "JSON required"}, 415)
        try:
            data = await request.json()
            if "provider" in data:
                apply_ddns(data)
        except (ValueError, TypeError, AttributeError) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        if data.get("run"):
            await ddns_ping(True)
        return JSONResponse({"ok": True})
    if path == "api/settings" and request.method == "GET":
        return JSONResponse({"domain": DOMAIN, "token": TOKEN, "geo": cfg.get("geo", True)})
    if path == "api/settings" and request.method == "POST":
        if not request.headers.get("content-type", "").startswith("application/json"):
            return JSONResponse({"error": "JSON required"}, 415)
        try:
            token_changed = apply_settings(await request.json())
        except (ValueError, TypeError, AttributeError) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        if token_changed:
            for c in list(clients.values()):
                await c["ws"].close(1008)
        return JSONResponse({"ok": True})
    if path.startswith("api/routes/") and request.method == "DELETE":
        name = path.rsplit("/", 1)[1]
        if saved.pop(name, None):
            save()
            stats["paused_routes"] = [n for n in stats["paused_routes"] if n != name]
            stats["history"].pop(name, None)
            stats["inspect_off"] = [n for n in stats["inspect_off"] if n != name]
            health.pop(name, None)
            log_event(f"Route {name} removed")
            save_stats()
            return JSONResponse({"ok": True})
    return JSONResponse({"error": "Not found"}, 404)


# ---------- proxying ----------
def forward_headers(conn):
    return [(k, v) for k, v in conn.headers.raw if k.decode().lower() not in HOP]


async def direct(request, name, target):
    url = target + request.scope["raw_path"].decode()
    if request.url.query:
        url += "?" + request.url.query
    has_body = "content-length" in request.headers or "transfer-encoding" in request.headers
    req = http.build_request(request.method, url, headers=forward_headers(request),
                             content=request.stream() if has_body else None)
    try:
        upstream = await http.send(req, stream=True)
    except httpx.HTTPError:
        count_request(name, 502)
        return problem("Target is not reachable", 502)
    count_request(name, upstream.status_code)

    async def body():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()

    response = StreamingResponse(body(), upstream.status_code)
    response.raw_headers = [(k.lower(), v) for k, v in upstream.headers.raw
                            if k.decode().lower() not in HOP]
    return response


async def tunnel(request, name, path):
    client, port = client_for(name)
    if not client:
        count_request(name, 502)
        return problem("Tunnel is offline", 502)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            return problem("Request too large", 413)
    rid = str(uuid.uuid4())
    future = asyncio.get_running_loop().create_future()
    pending[rid] = (client["id"], future)
    try:
        async with client["lock"]:
            await client["ws"].send_json({
                "type": "http_request", "id": rid, "name": name, "port": port,
                "method": request.method, "path": "/" + path, "query": request.url.query,
                "ip": visitor_ip(request), "host": request.headers.get("host", ""),
                "country": region(visitor_ip(request))["code"],
                "headers": {k: v for k, v in request.headers.items()
                            if k not in HOP | {"host", "content-length"}},
                "body": base64.b64encode(bytes(body)).decode()})
        result = await asyncio.wait_for(future, 60)
        resp = Response(base64.b64decode(result.get("body", "")), int(result.get("status", 200)))
        count_request(name, resp.status_code, client, len(body), len(resp.body))
        pairs = result.get("header_list") or list((result.get("headers") or {}).items())
        resp.raw_headers = [(b"content-length", str(len(resp.body)).encode())] + [
            (str(k).lower().encode(), str(v).encode()) for k, v in pairs
            if str(k).lower() not in HOP | {"content-length"}]
        return resp
    except asyncio.TimeoutError:
        count_request(name, 504, client, len(body))
        return problem("Local application timeout", 504)
    except Exception:
        count_request(name, 502, client, len(body))
        return problem("Tunnel connection error", 502)
    finally:
        pending.pop(rid, None)


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD",
               "PROPFIND", "PROPPATCH", "MKCOL", "COPY", "MOVE", "LOCK", "UNLOCK"])
async def ingress(path: str, request: Request):
    if is_lan(request):
        return await admin(request, path)
    name = name_of(request)
    route = saved.get(name) or live.get(name)
    if path == "tls-check" and request.client.host == "127.0.0.1" and not request.headers.get("x-forwarded-for"):
        domain = request.query_params.get("domain", "").lower().rstrip(".")
        sub = domain[:-len(DOMAIN) - 1] if domain.endswith("." + DOMAIN) else ""
        ok = sub == "tunnel" or (sub in saved) or client_for(sub)[0] is not None
        return Response(status_code=200 if ok else 404)
    if path == "health" and name in ("tunnel", ""):
        return JSONResponse({"status": "ok", "service": "LocalToDomain"})
    if not route:
        return Response("Unknown or offline address", 404)
    started = time.monotonic()
    if name in stats["paused_routes"]:
        response = problem("This address is paused", 503)
    elif route["type"] == "direct":
        response = await direct(request, name, route["target"])
    else:
        response = await tunnel(request, name, path)
    log_request(request, name, route, response.status_code, started, response.raw_headers,
                getattr(response, "ltd_error", ""))
    return response


# ---------- WebSockets ----------
async def drop_client(client, code):
    clients.pop(client["id"], None)  # stop routing to it at once
    for name in [n for n, r in live.items() if r.get("client") == client["id"]]:
        del live[name]
    for owner, future in list(pending.values()):
        if owner == client["id"] and not future.done():
            future.set_exception(ConnectionError("Tunnel disconnected"))
    try:
        await client["ws"].close(code)
    except Exception:
        pass


def remember(me, hello):
    """Store what a client says about its PC. Returns False if that PC is blocked."""
    def text(k):
        return "".join(ch for ch in str(hello.get(k) or "") if ch.isprintable())[:64]
    me["key"] = text("id") or "ip:" + me["ip"]
    now = int(time.time())
    u = stats["users"].setdefault(me["key"], {
        "first_seen": now, "requests": 0, "errors": 0, "received": 0, "sent": 0,
        "paused": False, "blocked": False})
    u.update(ip=me["ip"], last_seen=now, **{k: text(k) for k in ("host", "user", "os", "version", "lan_ip")})
    return not u["blocked"]


async def client_session(ws):
    if not same(ws.query_params.get("token", ""), TOKEN):
        return await ws.close(1008)
    await ws.accept()
    cid = str(uuid.uuid4())
    ip = ws.client.host
    if ip == "127.0.0.1":  # came through Caddy, which sets this header
        ip = ws.headers.get("x-forwarded-for", ip).split(",")[-1].strip()
    me = clients[cid] = {"id": cid, "ws": ws, "lock": asyncio.Lock(), "allow": [],
                         "ip": ip, "key": "", "since": int(time.time())}

    async def reply(data):
        async with me["lock"]:
            await ws.send_json(data)

    try:
        while True:
            m = await ws.receive_json()
            kind, name = m.get("type"), str(m.get("name", "")).lower()
            if cid not in clients:  # dropped by the admin
                break
            if kind == "hello":
                if not remember(me, m):
                    await drop_client(me, 4003)
                    break
                me["joined"] = True
                log_event(f"PC {user_of(me)['host'] or me['ip']} connected")
                allow = m.get("allow")
                me["allow"] = "any" if allow == "any" else [
                    p for p in allow or [] if type(p) is int and 0 < p < 65536]
            elif kind == "register":
                port = m.get("port")
                error = None
                if not me["key"]:
                    error = "Client did not introduce itself"
                elif not valid_name(name) or name in RESERVED:
                    error = "Invalid or reserved subdomain"
                elif type(port) is not int or not 0 < port < 65536:
                    error = "Invalid local port"
                elif m.get("host", "127.0.0.1") not in ("127.0.0.1", "localhost", "::1"):
                    error = "Only localhost addresses are allowed"
                elif name in saved or live.get(name, {}).get("client", cid) != cid:
                    error = "Subdomain already in use"
                if not error:
                    live[name] = {"type": "tunnel", "port": port, "client": cid}
                await reply({"type": "registered", "ok": not error, "name": name,
                             "error": error, "url": f"https://{name}.{DOMAIN}"})
            elif kind == "unregister":
                if live.get(name, {}).get("client") == cid:
                    del live[name]
                await reply({"type": "unregistered", "ok": True, "name": name})
            elif kind == "http_response":
                owner, future = pending.get(m.get("id"), (None, None))
                if owner == cid and not future.done():
                    future.set_result(m)
    except WebSocketDisconnect:
        pass
    finally:
        if me.get("joined") and user_of(me):
            user_of(me)["last_seen"] = int(time.time())
            log_event(f"PC {user_of(me)['host'] or me['ip']} disconnected")
        clients.pop(cid, None)
        for name in [n for n, r in live.items() if r["client"] == cid]:
            del live[name]
        for owner, future in list(pending.values()):
            if owner == cid and not future.done():
                future.set_exception(ConnectionError("Tunnel disconnected"))


async def direct_socket(ws, target):
    url = "ws" + target[4:] + ws.scope["raw_path"].decode()
    if ws.url.query:
        url += "?" + ws.url.query
    skip = HOP | {"host", "origin", "user-agent"}
    headers = [(k, v) for k, v in ws.headers.items()
               if k not in skip and not k.startswith("sec-websocket")]
    headers.append(("Host", ws.headers.get("host", "")))
    try:
        upstream = await websockets.connect(
            url, additional_headers=headers, origin=ws.headers.get("origin"),
            user_agent_header=ws.headers.get("user-agent"),
            subprotocols=ws.scope.get("subprotocols") or None, max_size=None)
    except Exception:
        return await ws.close(1011)
    await ws.accept(subprotocol=upstream.subprotocol)

    async def up():
        while True:
            m = await ws.receive()
            if m["type"] == "websocket.disconnect":
                return
            await upstream.send(m["text"] if m.get("text") is not None else m["bytes"])

    async def down():
        async for data in upstream:
            await (ws.send_text if isinstance(data, str) else ws.send_bytes)(data)
        await ws.close()

    tasks = [asyncio.create_task(up()), asyncio.create_task(down())]
    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await upstream.close()


@app.websocket("/{path:path}")
async def sockets(ws: WebSocket, path: str):
    name = name_of(ws)
    if path == "connect" and (is_lan(ws) or name == "tunnel"):
        return await client_session(ws)
    route = saved.get(name)
    if not is_lan(ws) and route and route["type"] == "direct" and name not in stats["paused_routes"]:
        sockets_open.setdefault(name, set()).add(ws)
        count_request(name, 101)
        log_request(ws, name, route, 101, time.monotonic())
        try:
            return await direct_socket(ws, route["target"])
        finally:
            sockets_open[name].discard(ws)
    await ws.close(1008)


async def main():
    if len(TOKEN) < 16 or not cfg["password"]:
        raise SystemExit("First run needs LTD_TOKEN (16+ chars) and LTD_ADMIN_PASSWORD (10+ chars)")
    if not SETTINGS.exists():
        save_cfg()
    # log_level=warning keeps the client token out of the logs
    servers = [uvicorn.Server(uvicorn.Config(app, host=h, port=p, log_level="warning",
               access_log=False, proxy_headers=False, lifespan="off"))
               for h, p in (("127.0.0.1", INGRESS_PORT), ("0.0.0.0", LAN_PORT))]
    print(f"LocalToDomain: public 127.0.0.1:{INGRESS_PORT}, dashboard port {LAN_PORT}", flush=True)
    tasks = [asyncio.create_task(s.serve()) for s in servers]
    ddns_task = asyncio.create_task(ddns_loop())  # noqa: F841 (keeps a reference)
    monitor_task = asyncio.create_task(monitor_loop())  # noqa: F841
    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for s in servers:
        s.should_exit = True
    await asyncio.gather(*tasks)
    save_stats()


if __name__ == "__main__":
    asyncio.run(main())
