"""Talk to the printer through CUPS' ipptool (-X gives plist output we can parse)."""
import os
import plistlib
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

TESTS = Path(__file__).parent / "ipp_tests"
CUPS_ROOT = Path(__file__).parent / "cups"  # client.conf with TLS options for ipptool
STATES = {3: "idle", 4: "processing", 5: "stopped"}
JOB_COMPLETED, JOB_CANCELED, JOB_ABORTED = 9, 7, 8


class IppError(Exception):
    pass


@dataclass
class PrinterInfo:
    state: str  # idle | processing | stopped | unreachable
    reasons: list[str]
    formats: list[str]
    margins_mm: float | None
    markers: list[dict]


def _list(v) -> list:
    # ipptool gives a scalar for single-value attributes and an array otherwise
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def run_ipptool(uri: str, test_file: str, file: Path | None = None,
                defines: dict | None = None, timeout: int = 60) -> dict:
    cmd = ["ipptool", "-X", "-T", str(timeout)]
    if file is not None:
        cmd += ["-f", str(file)]
    for k, v in (defines or {}).items():
        cmd += ["-d", f"{k}={v}"]
    cmd += [uri, str(TESTS / test_file)]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout + 15,
                              env={**os.environ, "CUPS_SERVERROOT": str(CUPS_ROOT)})
    except subprocess.TimeoutExpired as e:
        raise IppError(f"ipptool timed out talking to {uri}") from e
    except FileNotFoundError as e:
        raise IppError("ipptool is not installed") from e
    try:
        result = plistlib.loads(proc.stdout)
    except Exception as e:
        raise IppError(f"ipptool failed: {proc.stderr.decode(errors='replace').strip()}") from e
    if proc.returncode != 0 or not result.get("Successful"):
        tests = result.get("Tests") or [{}]
        msg = result.get("ErrorMessage") or tests[0].get("StatusCode") or "unknown error"
        raise IppError(f"IPP request failed: {msg}")
    return result


def _attrs(result: dict) -> dict:
    merged = {}
    for group in result["Tests"][0].get("ResponseAttributes", []):
        merged.update(group)
    return merged


def get_printer_info(uri: str, timeout: int = 20) -> PrinterInfo:
    try:
        a = _attrs(run_ipptool(uri, "get-attrs.test", timeout=timeout))
    except IppError as e:
        return PrinterInfo("unreachable", [str(e)], [], None, [])
    sides = [_list(a.get(f"media-{s}-margin-supported")) for s in ("top", "bottom", "left", "right")]
    # ignore 0 (borderless): we don't request borderless printing
    margins = [min(x for x in v if x > 0) for v in sides if any(x > 0 for x in v)]
    names, colors, levels = (_list(a.get(k)) for k in ("marker-names", "marker-colors", "marker-levels"))
    markers = [{"name": n,
                "color": colors[i] if i < len(colors) else "",
                "level": levels[i] if i < len(levels) else -1}
               for i, n in enumerate(names)]
    return PrinterInfo(
        state=STATES.get(a.get("printer-state"), "unreachable"),
        reasons=[r for r in _list(a.get("printer-state-reasons")) if r != "none"],
        formats=_list(a.get("document-format-supported")),
        margins_mm=max(margins) / 100 if margins else None,  # IPP margins are in 1/100 mm
        markers=markers,
    )


def effective_margin_mm(info: PrinterInfo, fallback: float) -> float:
    return info.margins_mm if info.margins_mm is not None else fallback


def pick_format(formats: list[str]) -> str | None:
    # shortcut: no PWG-raster/URF encoder, add one if a printer supports neither JPEG nor PDF.
    for fmt in ("image/jpeg", "application/pdf"):
        if fmt in formats:
            return fmt
    return None


def print_and_wait(uri: str, data: bytes, fmt: str, job_name: str,
                   poll_s: int = 10, timeout_s: int = 1800) -> None:
    """Send one document and block until the printer reports the job completed."""
    suffix = ".jpg" if fmt == "image/jpeg" else ".pdf"
    with tempfile.NamedTemporaryFile(suffix=suffix) as f:
        f.write(data)
        f.flush()
        res = run_ipptool(uri, "print-job.test", file=Path(f.name),
                          defines={"format": fmt, "job_name": job_name}, timeout=120)
    job_id = _attrs(res).get("job-id")
    if job_id is None:
        raise IppError("printer did not return a job id")
    # From here on the job is on the printer: a failed poll must not cause a reprint.
    deadline = time.monotonic() + timeout_s
    state = None
    while True:
        try:
            state = _attrs(run_ipptool(uri, "get-job.test", defines={"job_id": job_id},
                                       timeout=30)).get("job-state")
        except IppError as e:
            if "not-found" in str(e):
                return  # the printer already purged the finished job
            # transient (Wi-Fi blip, printer asleep): keep polling until the deadline
        if state == JOB_COMPLETED:
            return
        if state in (JOB_CANCELED, JOB_ABORTED):
            raise IppError(f"job {job_id} was {'canceled' if state == JOB_CANCELED else 'aborted'}")
        if time.monotonic() >= deadline:
            try:  # don't leave a queued copy that would print next to the retry
                run_ipptool(uri, "cancel-job.test", defines={"job_id": job_id}, timeout=30)
            except IppError:
                pass
            raise IppError(f"job {job_id} timed out (last state {state})")
        time.sleep(poll_s)
