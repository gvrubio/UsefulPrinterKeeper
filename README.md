<p align="center"><img src="docs/logo.svg" alt="UPK - Useful Printer Keeper" width="420"></p>

# UPK - Useful Printer Keeper

> I'm a sysadmin, and sysadmins generally hate printers. For reasons, I had to buy one, so I got
> the best of the worst: an Epson EcoTank. But I won't print that often, so I need the printer to
> take care of itself. And I don't want to just waste ink and paper, so I had to make those
> "maintenance" prints useful.
>
> Then I thought: oh! It would be nice to print some cat posters for my house. I don't need them
> printed quickly, and it makes for a fun project.
>
> So now test prints can decorate your house instead of piling up. And if the printer is in an
> office, you can queue some cheat sheets to gift to your colleagues! :D

Inkjet printers that sit unused dry out their nozzles. UsefulPrinterKeeper prints a page on a
schedule (for example twice a week), and makes those pages worth keeping: each print is one A4
tile of a large picture. After a few weeks you have every tile, you trim them and glue them onto a
board to get a poster.

Every tile is framed by a thin **test-pattern strip** (solid cyan, magenta, yellow, black, red,
green, blue patches, ink gradients and fine nozzle-check lines), so every cartridge gets used on
every print. You cut the strip off with a guillotine. A small label such as `Image 3 - B2`
(row B, column 2) is printed on the picture itself, so you always know where a tile goes.

It works with any network printer that speaks **IPP** (IPP Everywhere / AirPrint / Mopria
"driverless" printers) and accepts JPEG or PDF.

## Features

- Upload images; choose rows × columns. The grid may be turned (2×3 ↔ 3×2) and the sheets set
  to portrait or landscape, whichever prints the picture biggest. Warns below 150 DPI.
- Images print one after another; tile order is row by row or random.
- Schedule by weekdays and time, in your timezone.
- Web interface: puzzle view with each tile's status, preview of any tile with its test
  pattern, print now / skip / reprint, queue reordering, printer status and ink levels, history.
- If the printer is off: retries every 15 minutes for 6 hours, then sends an alert and keeps the
  tile first in the queue.
- Telegram messages when a tile prints, when an image is complete, and when printing fails.
- Login page with one user account, HTTPS through Caddy with a self-signed certificate.
- Keeps the last 6 finished images; older ones are deleted.

## Screenshots

Demo data with generated pictures and a simulated printer.

| Dashboard: the puzzle so far | A tile with its test-pattern frame |
|---|---|
| ![Dashboard](docs/screenshots/dashboard.png) | ![Tile preview](docs/screenshots/tile.png) |
| **Image queue** | **History** |
| ![Images](docs/screenshots/images.png) | ![History](docs/screenshots/history.png) |

![Settings](docs/screenshots/settings.png)

## Quick start

Step-by-step instructions, including moving to another server and updating, are in
[INSTALL.md](INSTALL.md).

You need Docker with the Compose plugin (`docker compose version` must work; on Arch:
`pacman -S docker-compose`, on Debian/Ubuntu: `apt install docker-compose-plugin`).

```sh
git clone https://github.com/gvrubio/UsefulPrinterKeeper.git && cd UsefulPrinterKeeper
echo "SITE_ADDRESS=192.168.1.50" > .env   # the IP or host name you'll type in the browser
docker compose up -d --build
```

Caddy only answers for `SITE_ADDRESS`, so open the site with exactly that address. If ports
80/443 are taken, add `HTTP_PORT=8080` and `HTTPS_PORT=8443` (or any free ports) to `.env` and
open `https://<address>:8443`. If your
server's IP changes, edit `.env` and run `docker compose up -d`.

Open `https://192.168.1.50` (use your server's address or host name). The browser will warn
about the self-signed certificate; accept it. The first visit runs the setup:

1. username and password,
2. the printer's IPP address (see below),
3. timezone, print days and time,
4. Telegram bot token and chat ID (optional).

Then upload an image on the **Images** page. Use **Print next tile now** on the dashboard to try it.

### Finding the printer's IPP address

Usually `ipp://<printer-ip>/ipp/print`. To find it:

- run `ippfind` on a Linux/macOS machine on the same network, or
- open the printer's own web page, or check its network status printout.

`ipps://` (IPP over TLS) works too.

### Telegram

Create a bot with [@BotFather](https://t.me/BotFather) to get the token. Send your bot a
message, then open `https://api.telegram.org/bot<token>/getUpdates` to read your chat ID. Enter
both in **Settings** and press **Send Telegram test message**.

## Changing or resetting the password

To change it, use **Settings → Change password** (you need the current password).

Forgot it? On the server run:

```sh
docker compose exec -it app python -m app.cli reset-password
docker compose restart app   # logs out every open session
```

Add `--username NEWNAME` to change the username too.

## Settings

| Setting | Default | Notes |
|---|---|---|
| Print days / time | Mon and Thu, 10:00 | in the configured timezone |
| Tile order | row by row | or random |
| Test pattern width | 8 mm | strip on all four sides of every tile |
| Fallback margin | 3 mm | used only if the printer doesn't report its margins |
| Minimum DPI | 150 | upload warning |
| Default grid | 2 × 3 | |

## Data and backups

Everything (database, images) is in the `upk-data` Docker volume. Back it up with:

```sh
docker run --rm -v usefulprinterkeeper_upk-data:/data -v "$PWD":/backup alpine \
  tar czf /backup/upk-backup.tgz -C /data .
```

## Development

```sh
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/pytest
DATA_DIR=./data UPK_INSECURE_COOKIE=1 .venv/bin/uvicorn --factory app.web:create_app --reload
```

`ipptool` (package `cups-ipp-utils` on Debian/Ubuntu, `cups` on Arch) must be installed. To test
without a real printer, run CUPS' fake printer:
`ippeveprinter -r off -p 8631 -f image/jpeg,application/pdf TestPrinter`, then use
`ipp://localhost:8631/ipp/print`.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
