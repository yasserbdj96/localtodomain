# LocalToDomain

**Local Services. Public Domains.**

LocalToDomain is a self-hosted tunneling system, similar to ngrok, that runs on your own server and your own domain. It exposes web apps from your PC, or from any device on your network, as HTTPS subdomains such as `https://app.example.com`.

You control everything from a web dashboard on the server. Clients only need the server address and a token.

## Features

- **Web dashboard on the server** to add, remove and monitor routes
- **Two route types**
  - **Direct:** the server forwards a subdomain to any LAN address, for example `cloud.example.com` to `http://192.168.1.103:5212`. No client is needed. Large uploads, streaming and WebSockets are supported.
  - **Tunnel:** the server forwards a subdomain to a port on a PC running the client
- **Simple client** for Windows, or any machine with Python. Give it a server address, a token and the ports it may use
- **Automatic HTTPS** through Caddy, with certificates issued only for names you have added
- **One-click updates** for the server (dashboard) and the client (`--update`)
- **Dynamic DNS:** keeps your domain pointing at your home IP when your ISP changes it
- **Installable as a Proxmox template or a `.deb` package**, built automatically by GitHub Actions

## How it works

```
Internet -> Caddy (HTTPS, ports 80/443) -> LocalToDomain server (127.0.0.1:8766)
                                              |-- Direct route -> LAN address (e.g. 192.168.1.103:5212)
                                              `-- Tunnel route -> WebSocket -> client on your PC -> 127.0.0.1:PORT
```

| Port | Where | Purpose |
|---|---|---|
| 80, 443 | Caddy | Public HTTP and HTTPS |
| 8766 | `127.0.0.1` only | Public traffic from Caddy to the server |
| 8767 | LAN | Dashboard and client connections |

Keep port **8767** off the internet. Do not forward it on your router.

## Requirements

- A domain you control, with a wildcard DNS record: `*.example.com` pointing to your public IP
- Router port forwarding: TCP **80** and **443** to the server
- A Proxmox host, or any Debian 12 machine
- For dynamic DNS: a website you control, with PHP and cURL, and a DNS provider with an API (the included script is written for Octenium)

## Install

Download files from the [Releases](https://github.com/yasserbdj96/localtodomain/releases) page. Each release contains:

| File | Use |
|---|---|
| `localtodomain-template-X.Y.Z.tar.zst` | Proxmox container template |
| `localtodomain-deb-X.Y.Z.deb` | Package for any Debian 12 machine |
| `localtodomain-win-X.Y.Z.exe` | Windows client |
| `SHA256SUMS` | Checksums for all files |

### Option 1: Proxmox template

In the web interface: open your storage, then **CT Templates**, then **Download from URL** (or **Upload**), then **Create CT**. Enable **nesting** in the container options.

Or on the Proxmox host:

```bash
wget -P /var/lib/vz/template/cache https://github.com/yasserbdj96/localtodomain/releases/download/vX.Y.Z/localtodomain-template-X.Y.Z.tar.zst
pct create 200 local:vztmpl/localtodomain-template-X.Y.Z.tar.zst \
  --hostname localtodomain --unprivileged 1 --features nesting=1 \
  --memory 512 --rootfs local-lvm:4 \
  --net0 name=eth0,bridge=vmbr0,ip=dhcp --password --start 1
```

Change `200` to a free container ID and `local-lvm` to your storage name if needed.

### Option 2: `.deb` package

```bash
apt update
apt install ./localtodomain-deb-X.Y.Z.deb
```

If you already have a custom `/etc/caddy/Caddyfile`, the package keeps it and prints the blocks you need to add. They are also in `/usr/share/localtodomain/Caddyfile`.

### First start

On first boot a random token and dashboard password are generated. Read them inside the container:

```bash
cat /root/LOCALTODOMAIN-LOGIN.txt
```

Open `http://CONTAINER_IP:8767`. The username can be anything, for example `admin`. Go to **Settings**, enter your **domain**, and save.

## Using the dashboard

### Add a direct route

1. Enter a subdomain, for example `cloud`.
2. Choose **Direct (LAN address)**.
3. Enter the target as `http://192.168.1.103:5212` (scheme, host and port only).
4. Click **Add route**.

Paths are preserved: `https://cloud.example.com/home` opens `http://192.168.1.103:5212/home`.

### Add a tunnel route

Choose **Tunnel (port on PC)** and enter the port, for example `5001`. The route shows **Online** when a connected client allows that port.

### Settings

- **Domain:** your base domain
- **Admin password:** change the dashboard password (10+ characters)
- **Dynamic DNS:** update address, secret key, check interval and status
- **Client token:** view it, or generate a new one. A new token disconnects all clients
- **Updates:** check for and install new versions

Routes and settings are saved in `/opt/localtodomain/server/data/`. Back up this folder to keep them.

## Dynamic DNS (home IP changes)

If your ISP changes your public IP (for example after a modem restart), your DNS records would point to the old address. LocalToDomain fixes this by itself, using a small PHP script on your own website that updates your DNS records through the Octenium API.

```
LocalToDomain server --POST (secret key)--> ltd-ddns.php on your website --> Octenium API --> updates the * A record
```

The script reads your current IP from the request itself, compares it with your DNS records, and changes them only if needed. The Octenium API key stays on your website, where you can restrict it to your hosting IP.

**Set up**

1. In the Octenium panel, create an **API key** and restrict it to your hosting's IP. Your account must be verified.
2. Upload `ddns/ltd-ddns.php` to your main website, for example `https://example.com/ltd-ddns.php`. Do not put it on a name covered by your wildcard record, or it could not repair itself when your IP is wrong.
3. Copy `ddns/ltd-ddns-config.sample.php` to `ltd-ddns-config.php`, one folder **above** the web folder (above `public_html`), and fill it in:

   | Setting | Meaning |
   |---|---|
   | `secret` | A long random string (32+ characters). You enter the same value in the dashboard |
   | `api_key` | Your Octenium API key |
   | `domain` | Your domain |
   | `order_id` | Leave empty to detect it automatically |
   | `records` | A records to keep updated. Default `['*']`. Do not add `'@'` if your website uses it |
   | `ttl` | Record lifetime in seconds (default 300) |
   | `trust_header` | Only if your website sits behind a proxy, for example `HTTP_CF_CONNECTING_IP` |

4. Test it from the server:

   ```bash
   curl -s -X POST -H "X-LTD-Key: YOUR_SECRET" https://example.com/ltd-ddns.php
   ```

   It should return `"ok":true`, your IP, and which records changed. Add `?action=records` to the address to see the raw records Octenium returns.
5. In the dashboard, open **Settings, Dynamic DNS**. Enter the update address and the secret, set how often to check (5 minutes is fine), and click **Save** and **Update now**. The status line shows the last result and IP.

The server checks on start and then every few minutes. After a modem restart, your records are corrected within that interval.

The script only updates records that already exist and never creates or deletes any. It needs a public IPv4 address, so the server contacts your website over IPv4.

## Using the client

### Windows

Download `localtodomain-win-X.Y.Z.exe`, then run it from a terminal:

```powershell
.\localtodomain-win-X.Y.Z.exe --server 192.168.1.106:8767 --token YOUR_TOKEN --allow 5001,8000
```

From outside your network, use your tunnel address (it connects over HTTPS):

```powershell
.\localtodomain-win-X.Y.Z.exe --server tunnel.example.com --token YOUR_TOKEN --allow 5001
```

### With Python

```bash
pip install -r client/requirements.txt
python client/localtodomain.py --server 192.168.1.106:8767 --token YOUR_TOKEN --allow 5001
```

### Options

| Option | Meaning |
|---|---|
| `--server` | `host:port` for a LAN server (plain), or a domain for HTTPS |
| `--token` | Server token. You can set `LTD_TOKEN` instead, which keeps it out of the process list |
| `--allow 5001,8000` | Local ports the server may reach (default and safest mode) |
| `--allow-any` | Allow any port on `127.0.0.1`. Use only when you need it |
| `--expose name=5001` | Also create `name.example.com` pointing to port 5001. Can be repeated |
| `--update` | Download and install the latest client |
| `--version` | Show the client version |

The client reconnects automatically if the connection drops. It only ever connects to `127.0.0.1` on your PC.

## Updating

- **Server:** dashboard, **Settings**, **Check for updates**, then **Update now**. It downloads the package, verifies its checksum and installs it. Your settings, routes and Caddyfile are kept.
- **Client:** run `localtodomain-win-X.Y.Z.exe --update`, then start it again.

The server needs to reach `github.com`. The first time you move from an older manual install, install the new `.deb` by hand once.

## Security

- The dashboard is on the LAN-only port 8767 and protected by a hashed password.
- The client token is compared safely and kept out of the logs.
- The client forwards only to `127.0.0.1` and only to the ports you allow.
- The dynamic DNS script accepts only POST requests with the secret key, and it keeps your DNS API key on your website, not on the server.
- Certificates are issued only for subdomains you added.
- Update downloads are verified against `SHA256SUMS`. This catches corrupted files. It does not protect against a compromised GitHub account, so enable two-factor authentication there.

**Known limits:** there is no rate limiting or login lockout yet, and the dashboard uses plain HTTP, so use it only on a trusted network. Direct routes have no extra protection beyond the target app's own login. For serious DDoS protection, put a CDN in front of your domain.

## Building and releasing

The repository builds all release files automatically with GitHub Actions.

```bash
bash build/release.sh 1.1.0
```

This changes the `VERSION` file, commits and pushes. The workflow then builds the template, the `.deb` and the `.exe`, and publishes release `v1.1.0` with all files and `SHA256SUMS`. You can also run it by hand from **Actions**, **Release**, **Run workflow**.

To build locally:

| Build | Run on | Command |
|---|---|---|
| Server `.deb` | Debian/Ubuntu | `bash build/build-deb.sh` |
| Proxmox template | Proxmox host, as root | `bash build/build-template.sh` |
| Windows `.exe` | Windows with Python 3.10+ | `build\build-exe.bat` |

Outputs are written to `dist/` (the template goes to `/var/lib/vz/template/cache/`).

## Repository layout

```
VERSION               Version number (single source of truth)
REPO                  GitHub repo, used by the updaters (set by the workflow)
server/               Server, dashboard and systemd unit
ddns/                 PHP script and sample config for dynamic DNS (upload to your website)
client/               Client
build/                Build and release scripts
.github/workflows/    Release automation
```

## Troubleshooting

| Problem | What to check |
|---|---|
| Browser shows an unknown or offline address | The route exists and the subdomain is spelled correctly |
| HTTPS certificate is not issued | `*.example.com` points to your **current** public IP, and ports 80 and 443 reach the server. Check `journalctl -u caddy` |
| Client says "Server rejected the connection" | The token is wrong or was regenerated |
| Tunnel route stays **Offline** | The client is running and `--allow` includes that port |
| "Cannot reach GitHub" when updating | The server can reach `github.com` (check Pi-hole or firewall) |
| Update does not apply | `journalctl -u ltd-update -n 30` |
| Sites stop working after a modem restart | Dynamic DNS status in **Settings**. Click **Update now** |
| Dynamic DNS says "Wrong key" | The secret in the dashboard matches `secret` in `ltd-ddns-config.php` |
| Dynamic DNS says "Octenium API error" | The API key is valid, your account is verified, and the key allows your hosting IP |
| Dynamic DNS says "Unknown record format" | Call the script with `?action=records` and check the record fields |

Useful commands inside the server container:

```bash
systemctl status localtodomain caddy
journalctl -u localtodomain -n 50 --no-pager
```

## Limits

- Tunnel routes buffer each request and response, with a 10 MB request limit and a 60 second timeout. WebSockets work on direct routes only.
- Routes registered by clients with `--expose` live in memory and disappear when the client disconnects. Routes added in the dashboard are saved.
