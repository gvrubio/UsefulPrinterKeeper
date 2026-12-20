import plistlib
import subprocess

import pytest

from app import ipp

ATTRS = {
    "printer-state": 3,
    "printer-state-reasons": "none",
    "document-format-supported": ["application/octet-stream", "application/pdf", "image/jpeg"],
    "media-top-margin-supported": [300, 500],
    "media-bottom-margin-supported": [300],
    "media-left-margin-supported": 300,
    "media-right-margin-supported": [300, 600],
    "marker-names": ["Cyan ink", "Magenta ink", "Yellow ink", "Black ink"],
    "marker-colors": ["#00FFFF", "#FF00FF", "#FFFF00", "#000000"],
    "marker-levels": [60, 40, 80, 20],
}


def _plist(groups, ok=True, status="successful-ok"):
    return plistlib.dumps({"Successful": ok, "Tests": [
        {"Successful": ok, "StatusCode": status, "ResponseAttributes": [
            {"attributes-charset": "utf-8"}, *groups]}]})


class FakeRun:
    """Stands in for subprocess.run: returns queued (returncode, stdout) pairs."""

    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        rc, out = self.outputs.pop(0) if len(self.outputs) > 1 else self.outputs[0]
        return subprocess.CompletedProcess(cmd, rc, out, b"")


def test_parse_printer_info(monkeypatch):
    monkeypatch.setattr(ipp.subprocess, "run", FakeRun((0, _plist([ATTRS]))))
    info = ipp.get_printer_info("ipp://printer.local/ipp/print")
    assert info.state == "idle"
    assert info.margins_mm == 3.0
    assert "image/jpeg" in info.formats
    assert [m["level"] for m in info.markers] == [60, 40, 80, 20]
    assert info.markers[0] == {"name": "Cyan ink", "color": "#00FFFF", "level": 60}


def test_single_marker_scalar_values(monkeypatch):
    attrs = {"printer-state": 5, "marker-names": "Black", "marker-colors": "#000000", "marker-levels": 10}
    monkeypatch.setattr(ipp.subprocess, "run", FakeRun((0, _plist([attrs]))))
    info = ipp.get_printer_info("ipp://x")
    assert info.state == "stopped"
    assert info.markers == [{"name": "Black", "color": "#000000", "level": 10}]


def test_unreachable(monkeypatch):
    monkeypatch.setattr(ipp.subprocess, "run", FakeRun((1, _plist([], ok=False))))
    assert ipp.get_printer_info("ipp://x").state == "unreachable"


def test_unreachable_when_ipptool_times_out(monkeypatch):
    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)
    monkeypatch.setattr(ipp.subprocess, "run", boom)
    assert ipp.get_printer_info("ipp://x").state == "unreachable"


def test_margins_fallback(monkeypatch):
    attrs = {k: v for k, v in ATTRS.items() if "margin" not in k}
    monkeypatch.setattr(ipp.subprocess, "run", FakeRun((0, _plist([attrs]))))
    info = ipp.get_printer_info("ipp://x")
    assert info.margins_mm is None
    assert ipp.effective_margin_mm(info, 3.0) == 3.0


def test_effective_margin_uses_printer_value():
    info = ipp.PrinterInfo("idle", [], [], 4.5, [])
    assert ipp.effective_margin_mm(info, 3.0) == 4.5


def test_pick_format_prefers_jpeg():
    assert ipp.pick_format(["application/pdf", "image/jpeg"]) == "image/jpeg"
    assert ipp.pick_format(["application/pdf"]) == "application/pdf"


def test_pick_format_none():
    assert ipp.pick_format(["image/pwg-raster"]) is None


def test_print_and_wait_completed(monkeypatch):
    fake = FakeRun((0, _plist([{"job-id": 7, "job-state": 3}])),
                   (0, _plist([{"job-state": 5}])),
                   (0, _plist([{"job-state": 5}])),
                   (0, _plist([{"job-state": 9}])))
    monkeypatch.setattr(ipp.subprocess, "run", fake)
    ipp.print_and_wait("ipp://x", b"data", "image/jpeg", "tile", poll_s=0)
    assert len(fake.calls) == 4
    assert "job_id=7" in fake.calls[1]
    assert "format=image/jpeg" in fake.calls[0]


def test_print_and_wait_aborted(monkeypatch):
    fake = FakeRun((0, _plist([{"job-id": 7}])), (0, _plist([{"job-state": 8}])))
    monkeypatch.setattr(ipp.subprocess, "run", fake)
    with pytest.raises(ipp.IppError, match="aborted"):
        ipp.print_and_wait("ipp://x", b"data", "image/jpeg", "tile", poll_s=0)


def test_print_and_wait_timeout(monkeypatch):
    fake = FakeRun((0, _plist([{"job-id": 7}])), (0, _plist([{"job-state": 5}])))
    monkeypatch.setattr(ipp.subprocess, "run", fake)
    with pytest.raises(ipp.IppError, match="timed out"):
        ipp.print_and_wait("ipp://x", b"data", "image/jpeg", "tile", poll_s=0, timeout_s=0)


def test_print_rejected(monkeypatch):
    monkeypatch.setattr(ipp.subprocess, "run", FakeRun((1, _plist([], ok=False, status="client-error-document-format-not-supported"))))
    with pytest.raises(ipp.IppError, match="document-format-not-supported"):
        ipp.print_and_wait("ipp://x", b"data", "image/jpeg", "tile", poll_s=0)


# --- final review fixes ---

def test_poll_error_is_transient(monkeypatch):
    # I1: a failed status poll after the job was accepted must not fail the print
    fake = FakeRun((0, _plist([{"job-id": 7}])),
                   (1, _plist([], ok=False, status="server-error-service-unavailable")),
                   (0, _plist([{"job-state": 9}])))
    monkeypatch.setattr(ipp.subprocess, "run", fake)
    ipp.print_and_wait("ipp://x", b"data", "image/jpeg", "tile", poll_s=0)


def test_job_not_found_counts_as_completed(monkeypatch):
    # I1: printer purged the finished job
    fake = FakeRun((0, _plist([{"job-id": 7}])),
                   (1, _plist([], ok=False, status="client-error-not-found")))
    monkeypatch.setattr(ipp.subprocess, "run", fake)
    ipp.print_and_wait("ipp://x", b"data", "image/jpeg", "tile", poll_s=0)


def test_timeout_cancels_job(monkeypatch):
    # I1: don't leave a queued copy on the printer when we give up and retry later
    fake = FakeRun((0, _plist([{"job-id": 7}])), (0, _plist([{"job-state": 6}])))
    monkeypatch.setattr(ipp.subprocess, "run", fake)
    with pytest.raises(ipp.IppError, match="timed out"):
        ipp.print_and_wait("ipp://x", b"data", "image/jpeg", "tile", poll_s=0, timeout_s=0)
    assert any("cancel-job.test" in " ".join(c) for c in fake.calls)


def test_borderless_zero_margin_ignored(monkeypatch):
    # M1: a printer listing 0 (borderless) and 300 keeps the 3 mm normal margin
    attrs = {**ATTRS, "media-top-margin-supported": [0, 300], "media-bottom-margin-supported": [0, 300],
             "media-left-margin-supported": [0, 300], "media-right-margin-supported": [0, 300]}
    monkeypatch.setattr(ipp.subprocess, "run", FakeRun((0, _plist([attrs]))))
    assert ipp.get_printer_info("ipp://x").margins_mm == 3.0


def test_print_job_disables_scaling():
    assert "print-scaling none" in (ipp.TESTS / "print-job.test").read_text()


def test_ipptool_uses_bundled_client_conf(monkeypatch):
    # Epson ET-1910 drops TLS 1.3 connections from CUPS; our client.conf caps TLS at 1.2
    seen = {}

    def fake(cmd, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(cmd, 0, _plist([ATTRS]), b"")
    monkeypatch.setattr(ipp.subprocess, "run", fake)
    ipp.get_printer_info("ipps://x/ipp/print")
    root = seen["env"]["CUPS_SERVERROOT"]
    assert "SSLOptions MaxTLS1.2" in (ipp.Path(root) / "client.conf").read_text()
