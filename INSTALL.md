# Installing UsefulPrinterKeeper

These steps install UsefulPrinterKeeper on a Linux server with Docker. The server must be on the
same network as the printer.

## 1. Requirements

- Docker with the Compose plugin. Check with `docker compose version`.
  - Debian/Ubuntu: `sudo apt install docker.io docker-compose-plugin`
  - Arch: `sudo pacman -S docker docker-compose`
  - Then: `sudo systemctl enable --now docker`
- Two free ports on the server: **80** and **443** by default, or others of your choice (step 3).
- `git`.

## 2. Get the code

```sh
git clone https://github.com/gvrubio/UsefulPrinterKeeper.git
cd UsefulPrinterKeeper
```

Keep the folder name `UsefulPrinterKeeper`. Docker Compose names the data volume after it
(`usefulprinterkeeper_upk-data`).

## 3. Set the address

Choose the address you will type in the browser: the server's IP (for example `192.168.1.50`)
or a host name your network resolves (for example `printer-keeper.lan`).

```sh
echo "SITE_ADDRESS=192.168.1.50" > .env
```

Caddy only answers requests for exactly this address. If you open the server under another
address, the page stays blank.

**If ports 80/443 are already taken** on the server, choose others and add them to `.env`:

```sh
echo "HTTP_PORT=8080" >> .env
echo "HTTPS_PORT=8443" >> .env
```

You then open `https://<SITE_ADDRESS>:8443`. Plain `http://<SITE_ADDRESS>:8080` redirects there.

## 4. Start it

```sh
docker compose up -d --build
docker compose ps        # both "app" and "caddy" should be running
```

## 5. First setup

Open `https://<SITE_ADDRESS>` (add `:<HTTPS_PORT>` if you changed it). The certificate is
self-signed, so the browser warns once; accept it. The setup page asks for:

1. a username and password (at least 8 characters),
2. the printer's IPP address, usually `ipp://<printer-ip>/ipp/print`. To find it, run
   `ippfind` on a machine on the same network, or look on the printer's own web page. Some
   printers only accept `ipps://<printer-ip>/ipp/print`. If plain `ipp://` doesn't work,
   try `ipps://`.
3. your timezone, print days and time,
4. optionally, a Telegram bot token and chat ID (see the README).

Afterwards the dashboard should show the printer as **Idle**. Upload an image on **Images**,
then press **Print next tile now** to check that printing works.

## Moving from another server (optional)

This copies the images, queue, history, settings and login from an existing install. On the
**old** server:

```sh
cd UsefulPrinterKeeper
docker compose stop app
docker run --rm -v usefulprinterkeeper_upk-data:/data -v "$PWD":/backup alpine \
  tar czf /backup/upk-backup.tgz -C /data .
scp upk-backup.tgz user@new-server:UsefulPrinterKeeper/
```

On the **new** server, after step 4 and **before** opening the setup page:

```sh
cd UsefulPrinterKeeper
docker compose stop app
docker run --rm -v usefulprinterkeeper_upk-data:/data -v "$PWD":/backup alpine \
  sh -c 'tar xzf /backup/upk-backup.tgz -C /data && chown -R 1000:1000 /data'
docker compose start app
```

Log in with your old username and password. Then remove the old install so the two servers
don't both print: on the old server run `docker compose down`.

## Updating

```sh
cd UsefulPrinterKeeper
git pull
docker compose up -d --build
```

Your data stays in the `upk-data` volume.

## Useful commands

| What | Command |
|---|---|
| Logs | `docker compose logs -f app` |
| Change the password | Settings → Change password in the web interface |
| Reset a forgotten password | `docker compose exec -it app python -m app.cli reset-password` then `docker compose restart app` |
| Change the address or ports | edit `.env`, then `docker compose up -d` |
| Backup | see "Data and backups" in the README |
| Stop | `docker compose down` (keeps the data) |
| Remove everything, including data | `docker compose down -v` |

## Troubleshooting

- **Blank page or TLS error in the browser:** you opened an address other than `SITE_ADDRESS`.
  Use the exact address, or change `.env` and run `docker compose up -d`.
- **`address already in use` when starting:** another service uses port 80 or 443. Set
  `HTTP_PORT` / `HTTPS_PORT` in `.env` (step 3).
- **`unknown shorthand flag: 'd'`:** the Compose plugin is missing. Install it (step 1).
- **Printer "unreachable":** check the printer is on, then check that the server can reach it
  (`ping <printer-ip>`). Try `ipps://` instead of `ipp://`, and make sure the path is right
  (`/ipp/print` on most printers).
- **Ink levels "unknown":** some printers (for example ink-tank models) don't measure ink and
  report nothing. Printing still works.
