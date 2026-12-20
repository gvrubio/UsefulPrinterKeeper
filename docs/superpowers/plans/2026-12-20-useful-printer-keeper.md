# UsefulPrinterKeeper Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Docker service that prints one A4 tile of a large poster image on a schedule over IPP. Each tile is framed by a test-pattern strip so that every ink gets used. A web UI shows the puzzle, the queue, the printer and the settings.

**Architecture:** One Python process. FastAPI serves server-rendered Jinja pages and runs an asyncio scheduler loop. State (settings, images, tiles, jobs, user) lives in one SQLite file in `/data`. Uploaded images live in `/data/images`. Pillow renders each tile page at print time. Printing and printer status go through CUPS's `ipptool` with `-X` (plist output, parsed with `plistlib`). Caddy sits in front for self-signed HTTPS.

**Tech Stack:** Python 3.12, FastAPI, uvicorn, Jinja2, python-multipart, Pillow, `ipptool` (Debian package `cups-ipp-utils`), SQLite (stdlib), pytest + httpx, Docker, docker-compose, Caddy 2.

**Spec:** `UserSpecs.md` (original text plus answers to Q1–Q36). Executors read both documents.

## Global Constraints

- License: GPL-3.0-or-later (`LICENSE` file, SPDX in `pyproject.toml`).
- Git: commit with the repo-local identity only (already set: `G.V. Rubio <82053814+gvrubio@users.noreply.github.com>`). Never commit `/data`, `.env`, real printer URLs, Telegram tokens or IPs. Use example values such as `ipp://printer.local/ipp/print`.
- No Docker Hub / GHCR publishing.
- Paper: A4 only (210×297 mm). Render at 300 DPI (2480×3508 px portrait).
- Single printer, single user account.
- Printer-agnostic: nothing ET-1910-specific. Margins and formats come from IPP, with a fallback margin of 3 mm.
- All runtime state lives under `DATA_DIR` (env, default `/data`).
- Stdlib before dependencies: scrypt via `hashlib`, Telegram via `urllib.request`, schedule via `zoneinfo` + asyncio (no APScheduler).

## Review Focus

1. **Non-image or huge upload** (PDF renamed `.jpg`, 100 MP photo): the upload is rejected with a message. The server does not crash, and no image row is left half-written. → Task 9 test `test_upload_rejects_non_image`.
2. **Printer reports no margin attributes, or reports neither JPEG nor PDF**: the margin falls back to 3 mm. An unsupported format becomes a clear job failure that goes through the retry/alert path, not an exception that kills the scheduler. → Task 4 tests `test_margins_fallback`, `test_pick_format_none`.
3. **Container restart during a retry window**: retry state is persisted, so after a restart retries continue until the original 6 h deadline. They do not reset. → Task 7 test `test_retry_state_survives_reload`.
4. **"Print now" pressed while a scheduled job is running**: only one print job runs at a time (an asyncio lock), and the second request waits or returns "busy". The same tile is never printed twice. → Task 7 test `test_concurrent_print_serialized`.
5. **DST change / schedule time in configured timezone**: a slot such as "Mon 10:00 Europe/Madrid" fires once at the local 10:00 across a DST switch. → Task 7 test `test_next_slot_across_dst`.

---

## File Structure

```
pyproject.toml, LICENSE, .gitignore, README.md
Dockerfile, docker-compose.yml, Caddyfile
app/
  config.py      DATA_DIR, paths, defaults
  db.py          sqlite connection, schema, settings get/set
  tiling.py      layout maths: grid/orientation choice, per-tile crop boxes, DPI
  pattern.py     test-pattern strip drawing
  render.py      full A4 page for one tile (image + pattern + label)
  ipp.py         ipptool wrapper: printer attrs, print job, job state
  queue.py       images/tiles CRUD, next-tile selection, actions, history pruning
  notify.py      Telegram sendMessage
  scheduler.py   slot calculation, retry policy, print_tile orchestration, loop
  auth.py        password hashing, session login dependency
  web.py         FastAPI app, routes
  cli.py         `python -m app.cli reset-password`
  templates/     base, setup, dashboard, images, settings, history
tests/
  conftest.py    tmp DATA_DIR fixture, sample image fixture
  test_*.py      one per module
```

---

### Task 1: Scaffold, DB and settings

**Files:**
- Create: `pyproject.toml`, `LICENSE` (GPL-3.0 full text), `.gitignore` (`/data`, `.env`, `__pycache__`, `.venv`), `app/__init__.py`, `app/config.py`, `app/db.py`, `tests/conftest.py`
- Test: `tests/test_db.py`

**Interfaces:**
- Produces:
  - `config.DATA_DIR: Path` (from env `DATA_DIR`, default `/data`), `config.IMAGES_DIR = DATA_DIR/"images"`, `config.DB_PATH = DATA_DIR/"upk.sqlite3"`
  - `config.DEFAULTS: dict` with exactly: `timezone=None`, `printer_uri=""`, `schedule=[{"day":0,"time":"10:00"},{"day":3,"time":"10:00"}]` (0=Mon), `order_mode="row"` (`"row"|"random"`), `pattern_width_mm=8.0`, `fallback_margin_mm=3.0`, `min_dpi=150`, `default_rows=2`, `default_cols=3`, `telegram_token=""`, `telegram_chat_id=""`, `history_images=6`, `retry_interval_min=15`, `retry_window_h=6`
  - `db.connect() -> sqlite3.Connection` (row_factory=Row, creates dirs and schema, `PRAGMA foreign_keys=ON`)
  - `db.get_setting(conn, key) -> Any` (JSON-decoded, falls back to `DEFAULTS`), `db.set_setting(conn, key, value) -> None`
  - Tables:
    - `settings(key PK, value JSON)`
    - `user(id=1 PK, username, pw_hash)`
    - `images(id PK, filename, title, rows, cols, tile_orientation 'P'|'L', position INT, status 'queued'|'active'|'complete', created_at, completed_at)`
    - `tiles(id PK, image_id FK ON DELETE CASCADE, row, col, status 'pending'|'printed'|'failed'|'skipped', printed_at)`
    - `jobs(id PK, tile_id FK ON DELETE CASCADE, started_at, finished_at, result 'ok'|'error', message)`
    - `retry(id=1 PK, tile_id, deadline, next_attempt)`

- [ ] **Step 1: Write failing tests** in `tests/test_db.py`: `test_schema_created` (all 6 tables exist), `test_setting_default` (`get_setting(conn,"pattern_width_mm") == 8.0`), `test_setting_roundtrip` (set `schedule` to a list, get back an equal list). `conftest.py` provides a `data_dir` fixture that monkeypatches `DATA_DIR` to `tmp_path` (and sets env before `app.config` is imported, or makes config read env lazily via functions; pick lazy `config.data_dir()`-style getters if import-time is awkward and use them consistently).
- [ ] **Step 2: Run** `pytest tests/test_db.py -v`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** `pyproject.toml` (deps: fastapi, uvicorn[standard], jinja2, python-multipart, pillow, itsdangerous (for Starlette SessionMiddleware); dev: pytest, httpx; `license = "GPL-3.0-or-later"`), `config.py`, `db.py`.
- [ ] **Step 4: Run** `pytest -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: project scaffold, sqlite schema and settings` (include `UserSpecs.md` and this plan).

---

### Task 2: Tiling layout

**Files:** Create `app/tiling.py`. Test: `tests/test_tiling.py`

**Interfaces:**
- Produces:
  - `@dataclass Layout: rows:int, cols:int, orientation:str ('P'|'L'), tile_w_mm:float, tile_h_mm:float, scale_px_per_mm:float, offset_mm:tuple[float,float]` (image placement inside the poster, centred)
  - `image_area_mm(orientation:str, margin_mm:float, pattern_mm:float) -> tuple[float,float]`: A4 (210×297, swapped for 'L') minus `2*(margin+pattern)` on each axis
  - `plan_layout(img_w:int, img_h:int, rows:int, cols:int, margin_mm:float, pattern_mm:float) -> Layout`: tries the 4 combos {rows×cols, cols×rows} × {'P','L'}, contain-fits the image into the poster (`cols*tile_w` × `rows*tile_h`), and returns the combo with the largest **printed image area** (spec Q7, Q10, Q30). Ties: prefer the given rows×cols, then 'P'.
  - `tile_crop_box(layout, img_w, img_h, row, col) -> tuple[int,int,int,int] | None`: source-pixel box for that tile (clipped). `None` if the tile holds no image.
  - `effective_dpi(layout) -> float`: source pixels per paper inch = `layout.scale_px_per_mm * 25.4`
  - `tile_label(image_id:int, row:int, col:int) -> str`: `f"Image {image_id} – {chr(65+row)}{col+1}"` (spec Q9 format "Image 3 – B2")

- [ ] **Step 1: Write failing tests**:
  - `test_image_area_portrait`: `image_area_mm('P',3,8) == (188,275)`.
  - `test_plan_layout_tall_image_picks_tall_poster`: 3000×9000 px, 2×3 → the result's poster is taller than wide.
  - `test_plan_layout_wide_image_swaps_grid`: 9000×6000, rows=2, cols=3, best combo has `cols >= rows` and area ≥ the area of any other combo (compute all 4 in the test).
  - `test_crop_boxes_cover_image`: the union of all tile boxes covers `(0,0,w,h)`, with no gaps or overlaps beyond 1 px rounding.
  - `test_dpi`: a 1880-px-wide image on one portrait tile 188 mm wide → `effective_dpi ≈ 254`.
  - `test_label`: `tile_label(3,1,1) == "Image 3 – B2"`.
- [ ] **Step 2: Run** `pytest tests/test_tiling.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `app/tiling.py` (pure functions, no Pillow).
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: tiling layout with best-fit grid and orientation`.

---

### Task 3: Test pattern and page render

**Files:** Create `app/pattern.py`, `app/render.py`. Test: `tests/test_render.py`

**Interfaces:**
- Consumes: `tiling.Layout`, `tile_crop_box`, `tile_label`, `image_area_mm`
- Produces:
  - `pattern.draw_strip(draw: ImageDraw, box: tuple[int,int,int,int], horizontal: bool) -> None`: fills the strip with repeating segments of solid C, M, Y, K, R, G, B patches; a 0→100 % gradient for each of C, M, Y, K; and a fine-line block (1 px and 2 px lines in K, C, M, Y, alternating, a nozzle-check style). Colours in RGB: C=(0,255,255), M=(255,0,255), Y=(255,255,0), K=(0,0,0), R=(255,0,0), G=(0,255,0), B=(0,0,255).
  - `render.render_page(src: PIL.Image, layout, image_id, row, col, margin_mm, pattern_mm, dpi=300) -> PIL.Image`: an RGB page of 2480×3508 ('P') or 3508×2480 ('L'), white background. The tile's image slice is resized into the image area (white where the tile holds no image). A pattern strip on all 4 sides inside the margin (spec Q12). The label sits small (about 7 px cap height at 300 DPI ≈ 6 pt) in the top-left corner **over the image** on a white box, so it survives guillotine trimming (spec Q9).
  - `render.page_bytes(page, fmt: str) -> bytes`: `fmt` in `"image/jpeg"` (quality 92, dpi=(300,300)) or `"application/pdf"` (Pillow PDF, resolution=300)

- [ ] **Step 1: Write failing tests**:
  - `test_page_size_portrait` / `test_page_size_landscape`.
  - `test_strip_contains_all_inks`: render a page, crop the top strip region, and assert each of the C, M, Y, K solid colours is present (exact pixel match on at least one pixel each).
  - `test_image_area_has_source_pixels`: use a solid red source image. The page centre is red.
  - `test_page_bytes_jpeg_and_pdf`: the bytes start with `b"\xff\xd8"` and `b"%PDF"` respectively.
- [ ] **Step 2: Run** `pytest tests/test_render.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** both modules. Load the label font with `ImageFont.load_default(size=...)` (Pillow ≥10.1), so no font files are needed.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: test-pattern strip and tile page rendering`.

---

### Task 4: IPP client (ipptool)

**Files:** Create `app/ipp.py`, `app/ipp_tests/get-attrs.test`, `app/ipp_tests/print-job.test`, `app/ipp_tests/get-job.test`. Test: `tests/test_ipp.py`, fixture `tests/fixtures/printer_attrs.plist`

**Interfaces:**
- Produces:
  - `class IppError(Exception)`
  - `@dataclass PrinterInfo: state:str ('idle'|'processing'|'stopped'|'unreachable'), reasons:list[str], formats:list[str], margins_mm:float|None, markers:list[dict]` (each `{"name","color","level"}`, level −1 if unknown)
  - `run_ipptool(uri:str, test_file:str, file:Path|None=None, defines:dict|None=None, timeout:int=60) -> dict`: runs `ipptool -X -T <timeout> [-f file] [-d k=v ...] uri test`. Raises `IppError` on a non-zero exit or a timeout, and returns the parsed plist.
  - `get_printer_info(uri) -> PrinterInfo`: returns `state="unreachable"` instead of raising when the printer is down. `margins_mm` = max over `media-{top,bottom,left,right}-margin-supported` minimum values / 100. `None` if absent.
  - `effective_margin_mm(info, fallback:float) -> float`
  - `pick_format(formats:list[str]) -> str | None`: prefers `image/jpeg`, then `application/pdf`. Add `# shortcut: no PWG-raster/URF encoder, add one if a printer supports neither JPEG nor PDF.`
  - `print_and_wait(uri, data:bytes, fmt:str, job_name:str, poll_s:int=10, timeout_s:int=1800) -> None`: writes a temp file, Print-Job, then polls Get-Job-Attributes until `job-state` is 9 (completed; returns). 7/8 (canceled/aborted) or a timeout raises `IppError` (spec Q18: "printed" = job completed).

- [ ] **Step 1: Write failing tests** (monkeypatch `subprocess.run` and feed plist fixtures; no real printer):
  - `test_parse_printer_info` (fixture with state 3, `marker-levels` [60,40,80,20], the 4 margins `[300]`, formats including jpeg) → `idle`, `margins_mm == 3.0`, 4 markers.
  - `test_unreachable` (subprocess exit 1) → `state == "unreachable"`.
  - `test_margins_fallback` (no margin attrs) → `effective_margin_mm(info, 3.0) == 3.0`.
  - `test_pick_format_prefers_jpeg`, `test_pick_format_none` (`["image/pwg-raster"]` → `None`).
  - `test_print_and_wait_completed` (job-state sequence 5,5,9 → returns), `test_print_and_wait_aborted` (8 → raises `IppError`).
- [ ] **Step 2: Run** `pytest tests/test_ipp.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the `.test` files (Get-Printer-Attributes requesting `all`, `media-col-database`; Print-Job with `document-format $fmt` and `job-name $name`, expecting `job-id`; Get-Job-Attributes with `job-id $job_id`) and `ipp.py`.
- [ ] **Step 4: Run.** Expected: PASS. Then a manual check against the real printer: `docker compose run --rm app python -c "from app.ipp import *; print(get_printer_info('<uri>'))"`.
- [ ] **Step 5: Commit** `feat: IPP client via ipptool`.

---

### Task 5: Queue and history

**Files:** Create `app/queue.py`. Test: `tests/test_queue.py`

**Interfaces:**
- Consumes: `db.connect`, `db.get_setting`, `tiling.plan_layout`, `tiling.effective_dpi`
- Produces:
  - `add_image(conn, src_path:Path, title:str, rows:int, cols:int) -> tuple[int, float]`: validates with `PIL.Image.open(...).verify()`, rejects images over 200 MP (`ValueError`), copies the file to `IMAGES_DIR/<id>.<ext>`, stores the layout's final rows/cols/orientation, creates the tile rows, puts the image at the end of the queue, and returns `(image_id, dpi)`. The UI warns when `dpi < min_dpi` (spec Q11). The DB rows and the copied file are written in one transaction, and the file is removed if the insert fails.
  - `delete_image(conn, image_id)`: removes rows (cascade) and the file
  - `move_image(conn, image_id, direction: Literal["up","down"])`
  - `current_image(conn) -> Row | None`: the lowest-position image that is not complete (spec Q16: one after another)
  - `next_tile(conn, rng=random) -> Row | None`: the next pending tile of `current_image`. `order_mode` "row" → lowest (row, col); "random" → `rng.choice`.
  - `mark_printed(conn, tile_id) -> bool`: sets printed and returns True if this completed the image (sets image `complete`, `completed_at`). Then calls `prune_history`.
  - `mark_failed(conn, tile_id)`, `skip_tile(conn, tile_id)` (status `skipped`; counts as done), `reprint_tile(conn, tile_id)` (status back to `pending`, image back to not-complete)
  - `log_job(conn, tile_id, started_at, finished_at, result, message)`
  - `prune_history(conn)`: keeps the newest `history_images` (6) complete images and deletes older complete ones, with their files and jobs (spec Q26)

- [ ] **Step 1: Write failing tests**: `test_add_image_creates_tiles` (6 rows), `test_upload_rejects_non_image` (a text file saved as `.jpg` → `ValueError`, no rows, no file in `IMAGES_DIR`), `test_next_tile_row_order`, `test_next_tile_random_uses_rng` (seeded `random.Random`), `test_queue_order_one_image_at_a_time`, `test_mark_printed_completes_image`, `test_skip_and_reprint`, `test_move_image`, `test_prune_keeps_six` (create 8 complete images → 6 remain, files of the 2 oldest gone).
- [ ] **Step 2: Run** `pytest tests/test_queue.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `app/queue.py`.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: image queue, tile actions and history pruning`.

---

### Task 6: Telegram notifications

**Files:** Create `app/notify.py`. Test: `tests/test_notify.py`

**Interfaces:**
- Produces: `send(conn, text:str) -> bool`: POSTs `https://api.telegram.org/bot{token}/sendMessage` with form data `chat_id`, `text` via `urllib.request`, 10 s timeout. Returns False (and logs) on any error or when the token or chat ID is empty. Never raises.

- [ ] **Step 1: Write failing tests**: `test_send_posts_message` (monkeypatch `urllib.request.urlopen` and assert the URL and the body contain the chat_id and text), `test_send_noop_without_token`, `test_send_swallows_errors`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: telegram notifications`.

---

### Task 7: Scheduler and print orchestration

**Files:** Create `app/scheduler.py`. Test: `tests/test_scheduler.py`

**Interfaces:**
- Consumes: Tasks 1–6.
- Produces:
  - `next_slot(schedule:list[dict], tz:str, now:datetime) -> datetime` (aware, UTC): the next `{day,time}` occurrence strictly after `now`, computed in `tz` with `zoneinfo`
  - `PRINT_LOCK: asyncio.Lock`
  - `async print_tile(conn, tile_id:int|None=None) -> str`: under `PRINT_LOCK`. Picks `tile_id or next_tile`, fetches printer info, renders the page, picks the format, and calls `print_and_wait` (in `asyncio.to_thread`). On success: `mark_printed`, logs the job, clears the retry row, and sends Telegram "Tile <label> printed" plus "Image <title> complete" when the image is done (spec Q32). On `IppError`: logs the job, and if there is no retry row, inserts one with `deadline = now + retry_window_h`, `next_attempt = now + retry_interval_min`. If the deadline has passed: `mark_failed`, deletes the retry row, and sends Telegram "Printing failed for <label>: <msg>". The tile is put back to `pending` so it stays first in the queue (spec Q28). Returns `"ok"|"retry"|"failed"|"empty"|"busy"`. Returns `"busy"` without waiting if the lock is held.
  - `async tick(conn, now:datetime) -> None`: if a retry row is due → `print_tile(retry.tile_id)`; elif `now >= stored next_run` → `print_tile()` and store `next_slot(...)` as the new `next_run` (if `next_run` is unset, only store it). Changing the schedule or timezone in settings clears `next_run`. Does nothing until `timezone` is set.
  - `async run_forever(stop:asyncio.Event)`: calls `tick` every 30 s; exceptions are logged, never fatal

- [ ] **Step 1: Write failing tests** (monkeypatch `ipp` and `notify`; pass `now` explicitly):
  - `test_next_slot_basic` (Mon 10:00 and Thu 10:00, now = Mon 11:00 → Thu 10:00).
  - `test_next_slot_across_dst` (Europe/Madrid, now = Sat 2027-03-27 12:00; the Mon slot is 10:00 local, i.e. 08:00 UTC after the switch).
  - `test_print_ok_marks_and_notifies`.
  - `test_print_error_starts_retry`.
  - `test_retry_deadline_alerts_and_fails`.
  - `test_retry_state_survives_reload` (new connection to the same DB → same deadline).
  - `test_concurrent_print_serialized` (two `print_tile` calls gathered while `print_and_wait` blocks → one returns `"busy"`, and `print_and_wait` is called once).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: scheduler with retry window and notifications`.

---

### Task 8: Auth, setup wizard backend and reset CLI

**Files:** Create `app/auth.py`, `app/cli.py`. Test: `tests/test_auth.py`

**Interfaces:**
- Produces:
  - `hash_password(pw:str) -> str` (scrypt n=2**14, r=8, p=1, random 16 B salt, stored as `scrypt$<salt hex>$<hash hex>`), `verify_password(pw, stored) -> bool` (`hmac.compare_digest`)
  - `set_user(conn, username, password)`, `has_user(conn) -> bool`
  - `get_secret_key(conn) -> str`: random 32-byte hex, generated once and stored in settings `secret_key`. Used by Starlette `SessionMiddleware` (cookie `upk_session`, `same_site="lax"`, `https_only=True` unless env `UPK_INSECURE_COOKIE=1` for tests, max_age 30 days).
  - `require_user(request)` FastAPI dependency: if `request.session.get("user")` is missing, raises an exception that the app turns into a 303 redirect to `/login?next=<path>`.
  - `app.cli`: `python -m app.cli reset-password [--username NAME]` prompts twice with `getpass` and calls `set_user` (spec Q33)

- [ ] **Step 1: Write failing tests**: `test_hash_roundtrip`, `test_wrong_password`, `test_cli_reset_password` (monkeypatch getpass → the user's hash changes and the new password verifies).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: password auth and reset-password cli`.

---

### Task 9: Web UI

**Files:** Create `app/web.py`, `app/templates/{base,setup,dashboard,images,settings,history}.html`, `app/static/style.css` (small, plain). Test: `tests/test_web.py`

**Interfaces:**
- Consumes: everything above.
- Produces: `app.web:app` (FastAPI). On startup it starts `scheduler.run_forever` as a task, and stops it on shutdown.
- Routes (all except `/setup`, `/login` and static files require `require_user`; while `has_user` is False, every route redirects to `/setup`, and `/setup` returns 404 once a user exists):
  - `GET/POST /login`: login form (username, password). On success, sets `session["user"]` and redirects to `next` (only relative paths starting with `/`). On failure, re-renders the form with "Wrong username or password" and status 401. `POST /logout` clears the session.
  - `GET/POST /setup`: username, password ×2, timezone (`<select>` from `zoneinfo.available_timezones()`), printer URI, schedule (day checkboxes + time), Telegram token and chat ID (optional) (spec Q25, Q34)
  - `GET /`: dashboard. Current image with a CSS grid overlay coloured by tile status (pending/printed/failed/skipped) and printed dates. Each tile links to its preview. Upcoming images. Next run time. Printer state, ink bars from `markers`, last job result (spec Q19, Q21).
  - `GET /tiles/{id}/preview.jpg`: `render_page` at 100 DPI for speed (spec Q19 "see how the tile will look, test pattern included")
  - `POST /tiles/{id}/print-now`, `/skip`, `/reprint`, `POST /print-next`: "print now" runs `print_tile` in the background and redirects (spec Q17)
  - `GET/POST /images`: upload (title, rows, cols; defaults from settings), list with DPI warning, `POST /images/{id}/up|down|delete` (spec Q20)
  - `GET/POST /settings`: printer URI, schedule, order mode, pattern width, fallback margin, min DPI, default grid, Telegram, timezone (spec Q15, Q29)
  - `GET /history`: last jobs per image

- [ ] **Step 1: Write failing tests** (TestClient, scheduler loop disabled via env `UPK_NO_SCHEDULER=1`, ipp monkeypatched): `test_redirects_to_setup`, `test_setup_creates_user_then_404`, `test_requires_login_redirect` (303 to `/login`), `test_login_wrong_password` (401), `test_login_then_dashboard`, `test_login_rejects_external_next` (`next=https://evil` → redirect to `/`), `test_upload_and_dashboard_shows_grid` (6 tile cells), `test_upload_rejects_non_image` (form error shown, status 400), `test_preview_returns_jpeg`, `test_settings_roundtrip`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** routes and templates (server-rendered forms, no JS framework; a `<meta refresh>` of 60 s on the dashboard is enough).
- [ ] **Step 4: Run** `pytest -v`. Expected: all PASS.
- [ ] **Step 5: Commit** `feat: web interface`.

---

### Task 10: Docker, Caddy, README

**Files:** Create `Dockerfile`, `docker-compose.yml`, `Caddyfile`, `README.md`

**Interfaces:**
- `Dockerfile`: `python:3.12-slim`, `apt-get install -y --no-install-recommends cups-ipp-utils`, installs the package, runs as a non-root user, `VOLUME /data`, `CMD uvicorn app.web:app --host 0.0.0.0 --port 8000`.
- `docker-compose.yml`: services `app` (build ., volume `upk-data:/data`, `TZ` not needed since the timezone comes from settings, `restart: unless-stopped`, no published port) and `caddy` (`caddy:2`, ports 80/443, mounts `./Caddyfile`, volume `caddy-data:/data`).
- `Caddyfile`: `{$SITE_ADDRESS:localhost} { tls internal  reverse_proxy app:8000 }` (spec Q22, self-signed).
- `README.md`: what it does; quick start (`SITE_ADDRESS=192.168.1.50 docker compose up -d`, open `https://<address>`, accept the self-signed certificate, run the setup wizard); finding your printer's IPP URI (`ippfind` or the printer's web page); **password reset:** `docker compose exec -it app python -m app.cli reset-password`; how tiles, labels and the guillotine trim work; GPL-3.0 notice.

- [ ] **Step 1: Build** `docker compose build`. Expected: success.
- [ ] **Step 2: Smoke test** `SITE_ADDRESS=localhost docker compose up -d && curl -kI https://localhost/`. Expected: `302` to `/setup` (or 307).
- [ ] **Step 3: Real printer check** (manual, by the user): run setup, upload an image, press "Print next", and confirm that a page prints with the pattern strip and the label, and that the dashboard marks the tile as printed.
- [ ] **Step 4: Privacy check** `git log --format='%an <%ae>' | sort -u` shows only the noreply identity, and `git grep -nE '([0-9]{1,3}\.){3}[0-9]{1,3}|bot[0-9]+:'` finds only example addresses.
- [ ] **Step 5: Commit** `feat: docker, caddy and readme`.
