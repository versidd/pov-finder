# Hosting POV Finder for your friends

Server mode runs one shared POV Finder that your friends open in their browser:

- each friend logs in with a personal **invite link**,
- each friend has their own profile, clips and settings,
- **your** API keys stay on the server,
- scans go through a queue, one at a time, so a free HenrikDev key isn't overloaded.

This guide uses a **Proxmox LXC container** and **Tailscale Funnel**, which gives you a public HTTPS link without opening any port on your router. The same steps work on any Debian or Ubuntu machine. Skip step 1 if you aren't using Proxmox.

> **About your API keys.** Friends' scans count against your HenrikDev and Twitch limits. A Basic HenrikDev key is meant for small projects, so check its terms in the [HenrikDev dashboard](https://api.henrikdev.xyz/dashboard/) before sharing with many people.

## 1. Create the container (Proxmox)

1. In the Proxmox UI, download a template: **local storage → CT Templates → Templates → `debian-12-standard`**.
2. Click **Create CT**:
   - Unprivileged container: **yes**
   - Template: `debian-12-standard`
   - Disk: 4 GB
   - CPU: 1 core
   - Memory: 512 MB
   - Network: DHCP
3. **Don't start it yet.** On the Proxmox host shell, add these two lines to `/etc/pve/lxc/<CTID>.conf`, where `<CTID>` is the container's number. Tailscale needs them inside an LXC:

   ```
   lxc.cgroup2.devices.allow: c 10:200 rwm
   lxc.mount.entry: /dev/net/tun dev/net/tun none bind,create=file
   ```

4. Start the container and open its **Console**. Every command from here on runs inside the container as root.

## 2. Install Tailscale and the basics

```bash
apt update && apt install -y python3 git curl
curl -fsSL https://tailscale.com/install.sh | sh
tailscale up
```

`tailscale up` prints a login link. Open it and add the container to your tailnet.

In the [Tailscale admin console](https://login.tailscale.com/admin), turn on two things:
- **DNS → HTTPS Certificates**,
- **Funnel**. The first time you run the `tailscale funnel` command in step 5, it tells you exactly what to enable if something is missing.

## 3. Install POV Finder

```bash
git clone https://github.com/<you>/<repo>.git /opt/povfinder
useradd --system --no-create-home --shell /usr/sbin/nologin povfinder
```

If the repo is private or not on GitHub yet, copy the project folder to `/opt/povfinder` some other way, for example with `scp` or WinSCP.

## 4. Add your keys

```bash
cp /opt/povfinder/deploy/povfinder.env.example /etc/povfinder.env
chmod 600 /etc/povfinder.env
nano /etc/povfinder.env
```

Fill in the three keys. Leave `POV_PUBLIC_HOST` empty for now; you'll get it in the next step.

## 5. Start it and go public

```bash
cp /opt/povfinder/deploy/povfinder.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now povfinder
tailscale funnel --bg 8765
tailscale funnel status
```

`tailscale funnel status` shows your public address, for example `https://povfinder.tail1234ab.ts.net`. Put the hostname part into the env file, without `https://`:

```bash
nano /etc/povfinder.env          # POV_PUBLIC_HOST=povfinder.tail1234ab.ts.net
systemctl restart povfinder
```

## 6. Become the admin

On its first start, the server prints a one-time admin link:

```bash
journalctl -u povfinder | grep -A1 "No admin yet"
```

That link was printed before you set `POV_PUBLIC_HOST`, so it starts with `http://localhost:8765`. Replace that part with your `https://….ts.net` address and open it. You're now logged in as admin.

Open **Admin**, type a friend's name and press **Create invite link**, then send them the link. Each invite works **once** and keeps them logged in on that browser. If a friend switches device or browser, use **New login link**. **Remove** logs a friend out everywhere and keeps their data.

Lost your admin login? Make a fresh link:

```bash
runuser -u povfinder -- env POV_DATA_DIR=/var/lib/povfinder POV_PUBLIC_HOST=<your-host> \
  python3 /opt/povfinder/run.py --new-admin-link
```

## Everyday commands

| What | Command |
|---|---|
| Logs (live) | `journalctl -u povfinder -f` |
| Restart | `systemctl restart povfinder` |
| Update to the latest code | `cd /opt/povfinder && git pull && systemctl restart povfinder` |
| Back up everything (profiles, invites, cache) | copy `/var/lib/povfinder` |
| Stop sharing publicly | `tailscale funnel --https=443 off` |

## Limits you can change

In `/etc/povfinder.env`, followed by `systemctl restart povfinder`:

- `POV_SCAN_COOLDOWN`: seconds between two scans by the same friend (default 120)
- `POV_MAX_LOOKBACK_DAYS` and `POV_MAX_MATCHES`: the most each scan may cover (defaults 14 and 40)

## Security notes

- The app only listens on `127.0.0.1`. Tailscale Funnel is the only way in, and it handles HTTPS.
- Invite codes and login tokens are random and only stored as hashes. Login cookies are HTTP-only and Secure.
- The service runs as a no-login user and can only write to `/var/lib/povfinder`.
- Your keys live only in `/etc/povfinder.env`, readable by root only. Systemd passes them to the service, and no page ever shows them.
