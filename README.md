![LocalToDomain](docs/logo.svg)

**Local Services. Public Domains.**

LocalToDomain is a self-hosted tunneling system that runs on your own server and your own domain. It exposes web apps from your PC, or from any device on your network, as HTTPS subdomains such as `https://app.example.com`.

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
- For dynamic DNS: a DNS provider that offers an update link or API (Cloudflare, DuckDNS, No-IP and many others)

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

### Pause and start a route

Click **Pause** on a route to stop serving it without removing it. Visitors get "This address is paused". Click **Start** to serve it again. The choice is kept after a restart.

### Connected PCs

Each PC shows its name, user, system, addresses, ports, routes and usage (tunnel requests and data).

| Button | What it does |
|---|---|
| **Pause** | The PC stays connected but receives no requests |
| **Disconnect** | Closes the connection and stops the client. It can be started again |
| **Block** | Stops the client and refuses it until you click **Unblock** |

Block relies on an ID that the client sends. Someone who has the token and changes the client can get around it, so generate a new token to revoke access for certain. Old clients must be updated to show details and to stop on **Disconnect**.

### Status and History

**Status** shows 90 days of uptime per route, checked every minute. A direct route is online when its target port accepts a connection. A tunnel route is online when a PC that allows its port is connected. Paused time does not count against uptime. **History** shows requests per day and recent events. Both are saved in `server/data/stats.json`.

### Settings

- **Domain:** your base domain
- **Admin password:** change the dashboard password (10+ characters)
- **Dynamic DNS:** provider, credentials, check interval and status
- **Client token:** view it, or generate a new one. A new token disconnects all clients
- **Updates:** check for and install new versions

Routes and settings are saved in `/opt/localtodomain/server/data/`. Back up this folder to keep them.

## Dynamic DNS (home IP changes)

If your ISP changes your public IP (for example after a modem restart), your DNS records would point to the old address. LocalToDomain can keep them correct by itself. It works with any DNS provider. Open **Settings, Dynamic DNS** in the dashboard and pick one:

| Provider | Use it when | What you enter |
|---|---|---|
| **Cloudflare** | Your DNS is on Cloudflare (free) | An API token with "Edit zone DNS" permission, and the records to update (default `*`). Missing records are created |
| **Custom update URL** | Your provider gives you an update link: DuckDNS, No-IP, DynDNS, Namecheap Dynamic DNS, FreeDNS and many others | The update URL with `{ip}` where the IP goes, plus a username and password if it needs them |
| **Website relay** | Your DNS or registrar has an API but you want to keep its key on your own website | The address of `ddns/ltd-ddns.php` and a secret key (see below) |

Click **Save**, then **Update now**. The status line shows the last result and IP. The server checks on start and then every few minutes (you choose the interval), and contacts the provider only when your IP changes.

**Examples of update URLs**

```
DuckDNS:   https://www.duckdns.org/update?domains=NAME&token=TOKEN&ip={ip}
DynDNS:    https://members.dyndns.org/nic/update?hostname=home.example.com&myip={ip}   (with username and password)
Namecheap: https://dynamicdns.park-your-domain.com/update?host=*&domain=example.com&password=KEY&ip={ip}
```

If your DNS provider offers no dynamic DNS and you cannot move to Cloudflare, create a free name at a dynamic DNS service such as DuckDNS, then change your `*` record from **A** to **CNAME** pointing at that name.

The server detects its own public IPv4 address, so a public IPv4 address is required (not behind CGNAT).

### Website relay (optional)

A small PHP script on your own website receives the server's request, reads the IP from it, and updates your DNS records through your provider's API. The API key stays on your website, where you can restrict it to your hosting IP. The included script is written for the **Octenium** API. For another provider, only its API calls need to change.

1. Create an API key at your DNS provider and, if possible, restrict it to your hosting IP.
2. Upload `ddns/ltd-ddns.php` to your main website, for example `https://example.com/ltd-ddns.php`. Do not use a name covered by your wildcard record, or it could not repair itself when your IP is wrong.
3. Copy `ddns/ltd-ddns-config.sample.php` to `ltd-ddns-config.php`, one folder **above** the web folder, and fill it in:

   | Setting | Meaning |
   |---|---|
   | `secret` | A long random string (32+ characters). You enter the same value in the dashboard |
   | `api_key` | Your provider's API key |
   | `domain` | Your domain |
   | `order_id` | Leave empty to detect it automatically |
   | `records` | A records to keep updated. Default `['*']`. Do not add `'@'` if your website uses it |
   | `ttl` | Record lifetime in seconds (default 300) |
   | `trust_header` | Only if your website sits behind a proxy, for example `HTTP_CF_CONNECTING_IP` |

4. Test it from the server:

   ```bash
   curl -s -X POST -H "X-LTD-Key: YOUR_SECRET" https://example.com/ltd-ddns.php
   ```

   It should return `"ok":true`, your IP, and which records changed. Add `?action=records` to the address to see the raw records the provider returns.
5. In the dashboard, choose **Website relay**, enter the address and secret, and click **Save** and **Update now**.

The script only updates records that already exist, and it never deletes any.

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
- Dynamic DNS credentials are stored on the server in a file only root can read. With the website relay, your DNS API key stays on your website instead, and the script accepts only POST requests with the secret key.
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
ddns/                 Optional PHP relay script and sample config for dynamic DNS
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
| Dynamic DNS says "Could not detect your public IP" | The server has internet access and is not behind CGNAT |
| Dynamic DNS says "Provider answered: ..." | The update URL, username and password are correct |
| Dynamic DNS says "Cloudflare: zone not found" | The domain is set in Settings, and the token can edit that zone's DNS |
| Relay says "Wrong key" | The secret in the dashboard matches `secret` in `ltd-ddns-config.php` |
| Relay says "Unknown record format" | Call the script with `?action=records` and check the record fields |

Useful commands inside the server container:

```bash
systemctl status localtodomain caddy
journalctl -u localtodomain -n 50 --no-pager
```

## Limits

- Tunnel routes buffer each request and response, with a 10 MB request limit and a 60 second timeout. WebSockets work on direct routes only.
- Routes registered by clients with `--expose` live in memory and disappear when the client disconnects. Routes added in the dashboard are saved.
