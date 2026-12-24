"""LocalToDomain client.
Example: python localtodomain.py --server 192.168.1.106:8767 --token TOKEN --allow 5001,8000
         python localtodomain.py --server tunnel.example.com --expose serv1=5001
Token can also be set with the LTD_TOKEN environment variable."""
import argparse, asyncio, base64, getpass, hashlib, json, os, platform, re, socket, sys, uuid
from pathlib import Path

import httpx, websockets

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))


def read_file(name):
    try:
        return (ROOT / name).read_text().strip()
    except OSError:
        return ""


VERSION = read_file("VERSION") or "0.0.0"
vt = lambda v: tuple(int(x) for x in v.split("."))


def latest():
    repo = read_file("REPO")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or repo == "OWNER/REPO":
        return None, None
    try:
        r = httpx.get(f"https://github.com/{repo}/releases/latest", timeout=8)
    except httpx.HTTPError:
        return repo, None
    m = re.search(r"/tag/v?(\d+\.\d+\.\d+)$", r.headers.get("location", ""))
    return repo, (m.group(1) if m else None)


def self_update():
    repo, ver = latest()
    if not ver:
        sys.exit("Cannot check for updates (no internet, or no release yet).")
    if vt(ver) <= vt(VERSION):
        sys.exit(f"Already up to date ({VERSION}).")
    if not getattr(sys, "frozen", False):
        sys.exit(f"Version {ver} is available. Run git pull, or download localtodomain.exe.")
    base = f"https://github.com/{repo}/releases/download/v{ver}/"
    name = f"{repo.split('/')[1]}-win-{ver}.exe"
    try:
        exe_data = httpx.get(base + name, follow_redirects=True, timeout=120)
        sums = httpx.get(base + "SHA256SUMS", follow_redirects=True, timeout=30)
        exe_data.raise_for_status(); sums.raise_for_status()
    except httpx.HTTPError:
        sys.exit("Download failed.")
    want = next((l.split()[0] for l in sums.text.splitlines() if l.endswith(name)), "")
    if hashlib.sha256(exe_data.content).hexdigest() != want:
        sys.exit("Checksum mismatch, update cancelled.")
    exe = Path(sys.executable)
    new, old = exe.with_name(exe.name + ".new"), exe.with_name(exe.name + ".old")
    new.write_bytes(exe_data.content)
    old.unlink(missing_ok=True)
    os.replace(exe, old)
    os.replace(new, exe)
    sys.exit(f"Updated {VERSION} -> {ver}. Start the client again.")

HOP = {"connection", "keep-alive", "transfer-encoding", "upgrade", "te", "trailer",
       "proxy-authorization", "proxy-authenticate", "content-length", "content-encoding"}
b64 = lambda b: base64.b64encode(b).decode()


def server_url(s):
    if s.startswith(("ws://", "wss://")):
        return s.rstrip("/").removesuffix("/connect") + "/connect"
    host, _, port = s.rstrip("/").partition(":")
    return f"{'wss' if port in ('', '443') else 'ws'}://{s.rstrip('/')}/connect"


def machine_id():
    """A random ID kept in the home folder, so the server can recognise this PC."""
    path = Path.home() / ".localtodomain-id"
    try:
        saved = path.read_text().strip()
        if saved:
            return saved
    except OSError:
        pass
    new = uuid.uuid4().hex
    try:
        path.write_text(new)
    except OSError:
        new = hashlib.sha256(f"{uuid.getnode()}{socket.gethostname()}".encode()).hexdigest()[:32]
    return new


def pc_info(ws):
    try:
        user = getpass.getuser()
    except Exception:
        user = ""
    address = ws.transport.get_extra_info("sockname") if ws.transport else None
    return {"id": machine_id(), "host": socket.gethostname(), "user": user,
            "os": f"{platform.system()} {platform.release()}", "version": VERSION,
            "lan_ip": address[0] if address else ""}


STOPPED = {4001: "Disconnected by the server administrator.",
           4003: "This PC is blocked by the server administrator."}


async def handle(ws, http, m, allow):
    port, path = m.get("port"), str(m.get("path", ""))
    out = {"type": "http_response", "id": m.get("id"), "status": 502, "header_list": [], "body": ""}
    try:
        if type(port) is not int or not 0 < port < 65536 or not path.startswith("/") \
                or (allow != "any" and port not in allow):
            out.update(status=403, body=b64(b"Port not allowed by this client"))
        else:
            url = f"http://127.0.0.1:{port}{path}" + (f"?{m['query']}" if m.get("query") else "")
            r = await http.request(m["method"], url, headers=m.get("headers") or {},
                                   content=base64.b64decode(m.get("body", "")))
            out.update(status=r.status_code, body=b64(r.content), header_list=[
                [k.decode(), v.decode()] for k, v in r.headers.raw if k.decode().lower() not in HOP])
    except httpx.HTTPError:
        out.update(body=b64(b"Local application is not reachable"))
    await ws.send(json.dumps(out))


async def run(args, allow, expose):
    url = server_url(args.server) + "?token=" + args.token
    delay = 1

    async def notify():
        ver = (await asyncio.to_thread(latest))[1]
        if ver and vt(ver) > vt(VERSION):
            print(f"Update available: {VERSION} -> {ver}. Run: localtodomain --update", flush=True)
    asyncio.create_task(notify())
    async with httpx.AsyncClient(timeout=55, follow_redirects=False) as http:
        while True:
            try:
                async with websockets.connect(url, max_size=None, ping_interval=20) as ws:
                    delay = 1
                    print("LocalToDomain: connected. Allowed ports:", allow, flush=True)
                    await ws.send(json.dumps({"type": "hello", "allow": allow, **pc_info(ws)}))
                    for name, port in expose:
                        await ws.send(json.dumps({"type": "register", "name": name, "port": port}))
                    async for raw in ws:
                        m = json.loads(raw)
                        if m.get("type") == "http_request":
                            asyncio.create_task(handle(ws, http, m, allow))
                        elif m.get("type") == "registered":
                            print(m["url"] if m.get("ok") else f"Could not register {m['name']}: {m['error']}", flush=True)
            except websockets.ConnectionClosed as exc:
                if exc.rcvd and exc.rcvd.code in STOPPED:
                    sys.exit(STOPPED[exc.rcvd.code])
                print("Disconnected:", exc, flush=True)
            except websockets.InvalidStatus:
                print("Server rejected the connection. Check the token.", flush=True)
            except Exception as exc:
                print("Disconnected:", exc, flush=True)
            print(f"Reconnecting in {delay}s...", flush=True)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)


def main():
    ap = argparse.ArgumentParser(description="LocalToDomain client. Local Services. Public Domains.")
    ap.add_argument("--server", help="host:port (LAN) or domain (uses wss)")
    ap.add_argument("--token", default=os.getenv("LTD_TOKEN", ""))
    ap.add_argument("--allow", default="", help="comma-separated local ports the server may reach")
    ap.add_argument("--allow-any", action="store_true", help="allow any port on 127.0.0.1")
    ap.add_argument("--expose", action="append", default=[], metavar="NAME=PORT")
    ap.add_argument("--update", action="store_true", help="download and install the latest client")
    ap.add_argument("--version", action="store_true")
    args = ap.parse_args()
    if getattr(sys, "frozen", False):
        try:
            Path(sys.executable + ".old").unlink(missing_ok=True)
        except OSError:
            pass
    if args.version:
        sys.exit(f"LocalToDomain client {VERSION}")
    if args.update:
        self_update()
    if not args.server:
        sys.exit("--server is required")
    if not args.token:
        sys.exit("Token required: --token or LTD_TOKEN")
    try:
        ports = {int(p) for p in args.allow.split(",") if p.strip()}
        expose = [(n.strip().lower(), int(p)) for n, p in (e.split("=", 1) for e in args.expose)]
    except ValueError:
        sys.exit("Use --allow 5001,8000 and --expose name=5001")
    allow = "any" if args.allow_any else sorted(ports | {p for _, p in expose})
    if not allow:
        sys.exit("Choose ports with --allow, or use --allow-any")
    try:
        asyncio.run(run(args, allow, expose))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
