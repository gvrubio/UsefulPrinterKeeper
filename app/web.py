"""Web interface: setup wizard, login, puzzle view, queue, printer status, settings, history."""
import asyncio
import contextlib
import logging
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo, available_timezones

from fastapi import Depends, FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image
from starlette.middleware.sessions import SessionMiddleware

from . import auth, config, db, ipp, queue, render, scheduler, tiling

HERE = Path(__file__).parent
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
MAX_REQUEST_BYTES = MAX_UPLOAD_BYTES + 1024 * 1024  # file + form fields
templates = Jinja2Templates(directory=HERE / "templates")
log = logging.getLogger(__name__)


class SetupRequired(Exception):
    pass


def get_conn():
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


Conn = Annotated[object, Depends(get_conn)]


def current_user(request: Request, conn: Conn) -> str:
    if not auth.has_user(conn):
        raise SetupRequired()
    return auth.require_user(request)


User = Annotated[str, Depends(current_user)]


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def flash(request: Request, msg: str) -> None:
    request.session.setdefault("flash", []).append(msg)


def page(request: Request, name: str, status: int = 200, **ctx) -> Response:
    ctx.setdefault("flashes", request.session.pop("flash", []))
    ctx.setdefault("user", request.session.get("user"))
    return templates.TemplateResponse(request, name, ctx, status_code=status)


def safe_next(target: str | None) -> str:
    # only same-site absolute paths: "/x", never "//host" or "/\\host"
    if target and target.startswith("/") and not target.startswith(("//", "/\\")):
        return target
    return "/"


def local_time(conn, iso: str | None) -> str:
    if not iso:
        return ""
    tz = db.get_setting(conn, "timezone") or "UTC"
    return datetime.fromisoformat(iso).astimezone(ZoneInfo(tz)).strftime("%a %d %b %Y %H:%M")


# ---------- form parsing ----------

def parse_schedule(days: list[str], time: str) -> list[dict]:
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", time or ""):
        raise ValueError("Time must be HH:MM (24 h)")
    picked = sorted({int(d) for d in days if d.isdigit() and 0 <= int(d) <= 6})
    if not picked:
        raise ValueError("Pick at least one day")
    return [{"day": d, "time": time} for d in picked]


def check_timezone(tz: str) -> str:
    if tz not in available_timezones():
        raise ValueError("Unknown timezone")
    return tz


def check_uri(uri: str) -> str:
    uri = uri.strip()
    if not re.fullmatch(r"ipps?://[^\s/]+(/\S*)?", uri):
        raise ValueError("Printer URI must look like ipp://host/ipp/print or ipps://…")
    return uri


def number(raw: str, lo: float, hi: float, name: str, cast=float):
    try:
        v = cast(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number") from None
    if not lo <= v <= hi:
        raise ValueError(f"{name} must be between {lo:g} and {hi:g}")
    return v


# ---------- view models ----------

def image_dims(image) -> tuple[int, int]:
    with Image.open(config.images_dir() / image["filename"]) as im:
        return im.width, im.height


def image_margins(conn, image) -> tuple[float, float]:
    """Margin and pattern width the image's tiles are (or will be) printed with."""
    margin = image["margin_mm"]
    if margin is None:
        margin = db.get_setting(conn, "fallback_margin_mm")
    return margin, image["pattern_mm"]


def puzzle(conn, image) -> dict:
    w, h = image_dims(image)
    margin, pattern_mm = image_margins(conn, image)
    lay = tiling.fixed_layout(w, h, image["rows"], image["cols"], image["tile_orientation"], margin, pattern_mm)
    pw, ph = lay.cols * lay.tile_w_mm, lay.rows * lay.tile_h_mm
    iw, ih = w / lay.scale_px_per_mm, h / lay.scale_px_per_mm
    tiles = conn.execute("SELECT * FROM tiles WHERE image_id=? ORDER BY row, col", (image["id"],)).fetchall()
    return {
        "image": image,
        "aspect": f"{pw:.1f} / {ph:.1f}",
        "img_style": f"left:{lay.offset_mm[0] / pw:.4%};top:{lay.offset_mm[1] / ph:.4%};"
                     f"width:{iw / pw:.4%};height:{ih / ph:.4%}",
        "size_cm": f"{pw / 10:.0f} × {ph / 10:.0f} cm",
        "dpi": round(tiling.effective_dpi(lay)),
        "tiles": [{"t": t, "label": f"{chr(65 + t['row'])}{t['col'] + 1}",
                   "printed": local_time(conn, t["printed_at"])} for t in tiles],
    }


def ink_color(c: str) -> str:
    return c if re.fullmatch(r"#[0-9A-Fa-f]{6}", c or "") else "#888888"


# ---------- app ----------

def create_app() -> FastAPI:
    conn = db.connect()
    secret = auth.get_secret_key(conn)
    conn.close()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        stop = asyncio.Event()
        task = None
        if not os.environ.get("UPK_NO_SCHEDULER"):
            task = asyncio.create_task(scheduler.run_forever(stop))
        yield
        stop.set()
        if task:
            await task

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(SessionMiddleware, secret_key=secret, session_cookie="upk_session",
                       same_site="lax", https_only=not os.environ.get("UPK_INSECURE_COOKIE"),
                       max_age=30 * 24 * 3600)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    @app.middleware("http")
    async def limit_body(request: Request, call_next):
        # checked before FastAPI parses (and spools) a multipart body, even for anonymous requests
        if int(request.headers.get("content-length") or 0) > MAX_REQUEST_BYTES:
            return Response("Request too large", status_code=413)
        return await call_next(request)
    background: set[asyncio.Task] = set()

    @app.exception_handler(SetupRequired)
    async def _setup(request, exc):
        return redirect("/setup")

    @app.exception_handler(auth.LoginRequired)
    async def _login(request, exc):
        return redirect(f"/login?next={exc.next_path}")

    def start_print(request: Request, tile_id: int | None) -> None:
        if scheduler.PRINT_LOCK.locked():
            flash(request, "The printer is already printing a tile; try again when it is done.")
            return

        async def job():
            c = db.connect()
            try:
                await scheduler.print_tile(c, tile_id)
            except Exception:
                log.exception("manual print failed")
            finally:
                c.close()
        task = asyncio.create_task(job())
        background.add(task)
        task.add_done_callback(background.discard)
        flash(request, "Printing… refresh in a minute to see the result.")

    # ----- setup & login -----

    @app.get("/setup")
    def setup_form(request: Request, conn: Conn):
        if auth.has_user(conn):
            raise HTTPException(404)
        return page(request, "setup.html", timezones=sorted(available_timezones()), days=DAYS, form={})

    @app.post("/setup")
    def setup_submit(request: Request, conn: Conn,
                     username: Annotated[str, Form()], password: Annotated[str, Form()],
                     password2: Annotated[str, Form()], timezone: Annotated[str, Form()],
                     printer_uri: Annotated[str, Form()], time: Annotated[str, Form()],
                     days: Annotated[list[str], Form()] = [],  # noqa: B006
                     telegram_token: Annotated[str, Form()] = "",
                     telegram_chat_id: Annotated[str, Form()] = ""):
        if auth.has_user(conn):
            raise HTTPException(404)
        try:
            if not username.strip():
                raise ValueError("Username is required")
            if len(password) < 8:
                raise ValueError("Password must be at least 8 characters")
            if password != password2:
                raise ValueError("Passwords do not match")
            values = {"timezone": check_timezone(timezone), "printer_uri": check_uri(printer_uri),
                      "schedule": parse_schedule(days, time),
                      "telegram_token": telegram_token.strip(), "telegram_chat_id": telegram_chat_id.strip()}
        except ValueError as e:
            form = {"username": username, "timezone": timezone, "printer_uri": printer_uri,
                    "time": time, "days": days, "telegram_chat_id": telegram_chat_id}
            return page(request, "setup.html", 400, error=str(e), form=form,
                        timezones=sorted(available_timezones()), days=DAYS)
        for k, v in values.items():
            db.set_setting(conn, k, v)
        auth.set_user(conn, username.strip(), password)
        request.session["user"] = username.strip()
        return redirect("/")

    @app.get("/login")
    def login_form(request: Request, conn: Conn, next: str = "/"):
        if not auth.has_user(conn):
            return redirect("/setup")
        return page(request, "login.html", next=safe_next(next))

    @app.post("/login")
    def login_submit(request: Request, conn: Conn, username: Annotated[str, Form()],
                     password: Annotated[str, Form()], next: Annotated[str, Form()] = "/"):
        if not auth.check_login(conn, username, password):
            return page(request, "login.html", 401, error="Wrong username or password", next=safe_next(next))
        request.session.clear()
        request.session["user"] = username
        return redirect(safe_next(next))

    @app.post("/logout")
    def logout(request: Request):
        request.session.clear()
        return redirect("/login")

    # ----- dashboard -----

    @app.get("/")
    async def dashboard(request: Request, conn: Conn, user: User):
        uri = db.get_setting(conn, "printer_uri")
        info = await asyncio.to_thread(ipp.get_printer_info, uri, 5) if uri else None
        current = queue.current_image(conn)
        upcoming = conn.execute("SELECT * FROM images WHERE status != 'complete' ORDER BY position").fetchall()
        last_job = conn.execute(
            "SELECT j.*, t.row, t.col, t.image_id FROM jobs j JOIN tiles t ON t.id = j.tile_id "
            "ORDER BY j.id DESC LIMIT 1").fetchone()
        retry = conn.execute("SELECT * FROM retry").fetchone()
        nxt = queue.next_tile(conn) if db.get_setting(conn, "order_mode") == "row" else None
        return page(request, "dashboard.html",
                    puzzle=puzzle(conn, current) if current else None,
                    upcoming=upcoming[1:], info=info, ink_color=ink_color,
                    next_run=local_time(conn, db.get_setting(conn, "next_run")),
                    next_tile=nxt, retry=retry,
                    retry_until=local_time(conn, retry["deadline"]) if retry else "",
                    last_job=last_job, last_job_at=local_time(conn, last_job["finished_at"]) if last_job else "",
                    label=tiling.tile_label, busy=scheduler.PRINT_LOCK.locked())

    @app.post("/print-next")
    async def print_next(request: Request, user: User):
        start_print(request, None)
        return redirect("/")

    # ----- tiles -----

    def get_tile(conn, tile_id: int):
        tile = conn.execute("SELECT * FROM tiles WHERE id=?", (tile_id,)).fetchone()
        if tile is None:
            raise HTTPException(404)
        image = conn.execute("SELECT * FROM images WHERE id=?", (tile["image_id"],)).fetchone()
        return tile, image

    @app.get("/tiles/{tile_id}")
    def tile_page(request: Request, conn: Conn, user: User, tile_id: int):
        tile, image = get_tile(conn, tile_id)
        jobs = conn.execute("SELECT * FROM jobs WHERE tile_id=? ORDER BY id DESC", (tile_id,)).fetchall()
        return page(request, "tile.html", tile=tile, image=image,
                    label=tiling.tile_label(image["id"], tile["row"], tile["col"]),
                    printed=local_time(conn, tile["printed_at"]),
                    jobs=[(j, local_time(conn, j["finished_at"])) for j in jobs])

    @app.get("/tiles/{tile_id}/preview.jpg")
    async def tile_preview(conn: Conn, user: User, tile_id: int):
        tile, image = get_tile(conn, tile_id)
        margin, pattern_mm = image_margins(conn, image)

        def make() -> bytes:
            with Image.open(config.images_dir() / image["filename"]) as src:
                src.draft("RGB", (src.width // 4, src.height // 4))  # fast JPEG decode at lower res
                w, h = image_dims(image)
                lay = tiling.fixed_layout(w, h, image["rows"], image["cols"], image["tile_orientation"],
                                          margin, pattern_mm)
                # rescale layout to the (possibly) reduced decode size
                lay = tiling.fixed_layout(src.width, src.height, lay.rows, lay.cols, lay.orientation,
                                          margin, pattern_mm)
                pg = render.render_page(src, lay, image["id"], tile["row"], tile["col"], margin, pattern_mm, dpi=100)
            return render.page_bytes(pg, "image/jpeg")
        return Response(await asyncio.to_thread(make), media_type="image/jpeg")

    @app.post("/tiles/{tile_id}/print-now")
    async def tile_print_now(request: Request, conn: Conn, user: User, tile_id: int):
        get_tile(conn, tile_id)
        start_print(request, tile_id)
        return redirect(f"/tiles/{tile_id}")

    @app.post("/tiles/{tile_id}/skip")
    def tile_skip(conn: Conn, user: User, tile_id: int):
        get_tile(conn, tile_id)
        queue.skip_tile(conn, tile_id)
        return redirect(f"/tiles/{tile_id}")

    @app.post("/tiles/{tile_id}/reprint")
    def tile_reprint(conn: Conn, user: User, tile_id: int):
        get_tile(conn, tile_id)
        queue.reprint_tile(conn, tile_id)
        return redirect(f"/tiles/{tile_id}")

    # ----- images -----

    def images_page(request, conn, status=200, error=None):
        rows = conn.execute("SELECT * FROM images ORDER BY status = 'complete', position, completed_at DESC").fetchall()
        items = []
        min_dpi = db.get_setting(conn, "min_dpi")
        for im in rows:
            p = puzzle(conn, im)
            done = sum(t["t"]["status"] in ("printed", "skipped") for t in p["tiles"])
            items.append({"im": im, "dpi": p["dpi"], "low": p["dpi"] < min_dpi, "size": p["size_cm"],
                          "done": done, "total": len(p["tiles"]),
                          "editable": not any(t["t"]["status"] == "printed" for t in p["tiles"])})
        return page(request, "images.html", status, items=items, error=error,
                    rows=db.get_setting(conn, "default_rows"), cols=db.get_setting(conn, "default_cols"),
                    min_dpi=min_dpi)

    @app.get("/images")
    def images(request: Request, conn: Conn, user: User):
        return images_page(request, conn)

    @app.post("/images")
    async def upload(request: Request, conn: Conn, user: User, file: UploadFile,
                     title: Annotated[str, Form()] = "", rows: Annotated[str, Form()] = "2",
                     cols: Annotated[str, Form()] = "3"):
        tmp = tempfile.NamedTemporaryFile(dir=config.data_dir(), suffix=".upload", delete=False)
        try:
            with tmp:
                size = 0
                while chunk := await file.read(1 << 20):
                    size += len(chunk)
                    if size > MAX_UPLOAD_BYTES:
                        raise ValueError("File is larger than 200 MB")
                    tmp.write(chunk)
            r = number(rows, 1, 20, "Rows", int)
            c = number(cols, 1, 20, "Columns", int)
            name = title.strip() or Path(file.filename or "image").stem
            _, dpi = await asyncio.to_thread(queue.add_image, conn, Path(tmp.name), name, r, c)
        except ValueError as e:
            return images_page(request, conn, 400, error=str(e))
        finally:
            Path(tmp.name).unlink(missing_ok=True)
        if dpi < db.get_setting(conn, "min_dpi"):
            flash(request, f"Warning: “{name}” prints at only {dpi:.0f} DPI; it may look blurry.")
        else:
            flash(request, f"“{name}” added to the queue ({dpi:.0f} DPI).")
        return redirect("/images")

    @app.get("/images/{image_id}/thumb.jpg")
    async def thumb(conn: Conn, user: User, image_id: int):
        im = conn.execute("SELECT * FROM images WHERE id=?", (image_id,)).fetchone()
        if im is None:
            raise HTTPException(404)
        path = config.thumbs_dir() / f"{image_id}.jpg"
        if not path.exists():
            def make():
                config.thumbs_dir().mkdir(parents=True, exist_ok=True)
                with Image.open(config.images_dir() / im["filename"]) as src:
                    src.draft("RGB", (1600, 1600))
                    t = src.convert("RGB")
                    t.thumbnail((1600, 1600))
                    part = path.with_suffix(".part")
                    t.save(part, "JPEG", quality=85)
                    part.replace(path)
            await asyncio.to_thread(make)
        return FileResponse(path, media_type="image/jpeg")

    def editable_image(conn, image_id: int):
        im = conn.execute("SELECT * FROM images WHERE id=?", (image_id,)).fetchone()
        if im is None:
            raise HTTPException(404)
        if not queue.can_edit(conn, image_id):
            raise HTTPException(409, "This image already has printed tiles; its grid can't change any more.")
        return im

    def edit_page(request, im, status=200, error=None, form=None):
        return page(request, "image_edit.html", status, im=im, error=error,
                    form=form or {"title": im["title"], "rows": im["rows"], "cols": im["cols"],
                                  "pattern_mm": im["pattern_mm"]})

    @app.get("/images/{image_id}/edit")
    def image_edit_form(request: Request, conn: Conn, user: User, image_id: int):
        return edit_page(request, editable_image(conn, image_id))

    @app.post("/images/{image_id}/edit")
    def image_edit(request: Request, conn: Conn, user: User, image_id: int,
                   title: Annotated[str, Form()] = "", rows: Annotated[str, Form()] = "",
                   cols: Annotated[str, Form()] = "", pattern_mm: Annotated[str, Form()] = ""):
        im = editable_image(conn, image_id)
        if scheduler.PRINT_LOCK.locked():
            raise HTTPException(409, "A tile is printing right now; try again in a minute.")
        try:
            dpi = queue.update_image(conn, image_id, title,
                                     number(rows, 1, 20, "Rows", int), number(cols, 1, 20, "Columns", int),
                                     number(pattern_mm, 2, 30, "Pattern width"))
        except ValueError as e:
            form = {"title": title, "rows": rows, "cols": cols, "pattern_mm": pattern_mm}
            return edit_page(request, im, 400, str(e), form)
        warn = " Warning: low resolution, it may look blurry." if dpi < db.get_setting(conn, "min_dpi") else ""
        flash(request, f"“{title.strip()}” updated ({dpi:.0f} DPI).{warn}")
        return redirect("/images")

    @app.post("/images/{image_id}/{action}")
    def image_action(conn: Conn, user: User, image_id: int, action: str):
        if action in ("up", "down"):
            queue.move_image(conn, image_id, action)
        elif action == "delete":
            queue.delete_image(conn, image_id)
        else:
            raise HTTPException(404)
        return redirect("/images")

    # ----- settings -----

    def settings_page(request, conn, status=200, error=None):
        s = {k: db.get_setting(conn, k) for k in config.DEFAULTS}
        sched = s["schedule"] or []
        return page(request, "settings.html", status, s=s, error=error, days=DAYS,
                    sched_days={x["day"] for x in sched}, sched_time=sched[0]["time"] if sched else "10:00",
                    timezones=sorted(available_timezones()), has_token=bool(s["telegram_token"]))

    @app.get("/settings")
    def settings(request: Request, conn: Conn, user: User):
        return settings_page(request, conn)

    @app.post("/settings")
    def settings_save(request: Request, conn: Conn, user: User,
                      printer_uri: Annotated[str, Form()], timezone: Annotated[str, Form()],
                      time: Annotated[str, Form()], order_mode: Annotated[str, Form()],
                      pattern_width_mm: Annotated[str, Form()], fallback_margin_mm: Annotated[str, Form()],
                      min_dpi: Annotated[str, Form()], default_rows: Annotated[str, Form()],
                      default_cols: Annotated[str, Form()],
                      days: Annotated[list[str], Form()] = [],  # noqa: B006
                      telegram_token: Annotated[str, Form()] = "",
                      telegram_chat_id: Annotated[str, Form()] = ""):
        try:
            if order_mode not in ("row", "random"):
                raise ValueError("Unknown tile order")
            values = {
                "printer_uri": check_uri(printer_uri),
                "timezone": check_timezone(timezone),
                "schedule": parse_schedule(days, time),
                "order_mode": order_mode,
                "pattern_width_mm": number(pattern_width_mm, 2, 30, "Pattern width"),
                "fallback_margin_mm": number(fallback_margin_mm, 0, 20, "Fallback margin"),
                "min_dpi": number(min_dpi, 50, 1200, "Minimum DPI", int),
                "default_rows": number(default_rows, 1, 20, "Rows", int),
                "default_cols": number(default_cols, 1, 20, "Columns", int),
                "telegram_chat_id": telegram_chat_id.strip(),
            }
        except ValueError as e:
            return settings_page(request, conn, 400, error=str(e))
        if telegram_token.strip():  # blank keeps the stored token (it is never echoed back)
            values["telegram_token"] = telegram_token.strip()
        if (values["schedule"] != db.get_setting(conn, "schedule")
                or values["timezone"] != db.get_setting(conn, "timezone")):
            db.set_setting(conn, "next_run", None)
        for k, v in values.items():
            db.set_setting(conn, k, v)
        flash(request, "Settings saved.")
        return redirect("/settings")

    @app.post("/settings/password")
    def change_password(request: Request, conn: Conn, user: User, current: Annotated[str, Form()],
                        new: Annotated[str, Form()], new2: Annotated[str, Form()]):
        if not auth.check_login(conn, user, current):
            return settings_page(request, conn, 400, error="Current password is wrong")
        if len(new) < 8:
            return settings_page(request, conn, 400, error="New password must be at least 8 characters")
        if new != new2:
            return settings_page(request, conn, 400, error="New passwords do not match")
        auth.set_user(conn, user, new)
        flash(request, "Password changed.")
        return redirect("/settings")

    @app.post("/settings/telegram-test")
    def telegram_test(request: Request, conn: Conn, user: User):
        from . import notify
        ok = notify.send(conn, "UsefulPrinterKeeper: test message")
        flash(request, "Telegram test message sent." if ok else "Telegram message failed: check token and chat ID.")
        return redirect("/settings")

    # ----- history -----

    @app.get("/history")
    def history(request: Request, conn: Conn, user: User):
        jobs = conn.execute(
            "SELECT j.*, t.row, t.col, t.image_id, i.title FROM jobs j "
            "JOIN tiles t ON t.id = j.tile_id JOIN images i ON i.id = t.image_id "
            "ORDER BY j.id DESC LIMIT 300").fetchall()
        done = conn.execute("SELECT * FROM images WHERE status='complete' ORDER BY completed_at DESC").fetchall()
        return page(request, "history.html",
                    jobs=[(j, local_time(conn, j["finished_at"]), tiling.tile_label(j["image_id"], j["row"], j["col"]))
                          for j in jobs],
                    done=[(im, local_time(conn, im["completed_at"])) for im in done])

    return app
