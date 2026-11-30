"""Passive Playwright capture for the Friday real-order recon session.

Launches Chromium with the existing persistent profile (already logged in to
pagliacci.com from the May-6 address-book recon) and records every API
request + response as JSONL while the user drives the order to completion.

Captures land OUTSIDE the repo at:
    C:\\Users\\stesli\\.local\\pagliacci-captures\\<DATE>\\raw.jsonl

After the session, hand-review raw.jsonl, write the scrubbed schema notes to
docs/api-recon.md, and DELETE raw.jsonl. The repo's .gitignore also blocks
docs/captures/ as a belt-and-suspenders.

Usage:
    python scripts/capture_order.py

The browser stays open until you close it. Place the order normally; do not
reload the confirmation page.
"""
from __future__ import annotations

import datetime as _dt
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

PROFILE_DIR = Path(r"C:\Users\stesli\.playwright-profiles\order-capture")
OUT_ROOT = Path(r"C:\Users\stesli\.local\pagliacci-captures")
START_URL = "https://www.pagliacci.com/"

# Match anything under /api/ on either host. Captures all pag-api XHRs
# (the actual backend) plus any pagliacci.com/api shims.
INTERESTING = ("/api/",)


def _interesting(url: str) -> bool:
    return any(tok in url for tok in INTERESTING)


def main() -> int:
    today = _dt.date.today().isoformat()
    out_dir = OUT_ROOT / today
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "raw.jsonl"
    fh = out_path.open("a", encoding="utf-8")
    print(f"[capture] writing to {out_path}")
    print(f"[capture] profile  : {PROFILE_DIR}")
    print("[capture] close the browser window when the order is confirmed.")

    # Track requests by id so we can pair them with responses.
    pending: dict[str, dict] = {}

    def write(rec: dict) -> None:
        rec["ts"] = _dt.datetime.now().isoformat()
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        fh.flush()

    # Cancel-flow safety net: anything that looks like an order cancellation
    # gets aborted before it leaves the browser, but we still log the would-be
    # request so we capture the cancel endpoint shape. Patterns are deliberately
    # broad — better to over-block than to nuke a real order by accident.
    def _looks_like_cancel(method: str, url: str) -> bool:
        u = url.lower()
        if "cancel" in u:
            return True
        if method.upper() == "DELETE" and "/api/order" in u:
            return True
        return False

    def guard(route, request):
        if _looks_like_cancel(request.method, request.url):
            try:
                body = request.post_data
            except Exception:
                body = None
            write({
                "kind": "blocked_cancel",
                "url": request.url,
                "method": request.method,
                "headers": dict(request.headers),
                "body": body,
            })
            print(f"[capture] BLOCKED cancel-shaped {request.method} {request.url}")
            try:
                route.abort()
            except Exception:
                pass
            return
        try:
            route.continue_()
        except Exception:
            pass

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=False,
            viewport={"width": 1280, "height": 900},
        )

        def on_request(req):
            if not _interesting(req.url):
                return
            try:
                body = req.post_data
            except Exception:
                body = None
            pending[id(req)] = {
                "url": req.url,
                "method": req.method,
                "headers": dict(req.headers),
                "body": body,
                "resource_type": req.resource_type,
            }

        def on_response(resp):
            req = resp.request
            if not _interesting(req.url):
                return
            entry = pending.pop(id(req), {
                "url": req.url,
                "method": req.method,
                "headers": dict(req.headers),
                "body": req.post_data,
            })
            try:
                text = resp.text()
            except Exception as e:
                text = f"<unreadable: {e}>"
            entry.update({
                "status": resp.status,
                "response_headers": dict(resp.headers),
                "response_body": text,
            })
            write({"kind": "xhr", **entry})

        def on_close(_p):
            # Flush anything still pending (request without observed response)
            for entry in pending.values():
                write({"kind": "orphan_request", **entry})
            pending.clear()

        ctx.on("request", on_request)
        ctx.on("response", on_response)
        ctx.on("close", on_close)
        # Only route Pagliacci API traffic through the cancel guard — avoids
        # intercepting every image / font / CDN asset. Non-cancel API calls
        # just get continue_()'d.
        ctx.route("**/pagliacci.com/api/**", guard)
        ctx.route("**/*ancel*", guard)  # belt-and-suspenders for any /Cancel path

        page = ctx.new_page()
        page.goto(START_URL)

        # Block until the user closes every page in the context.
        try:
            while ctx.pages:
                ctx.pages[0].wait_for_event("close", timeout=0)
        except Exception:
            pass
        try:
            ctx.close()
        except Exception:
            pass

    fh.close()
    print(f"[capture] done. {out_path} ({out_path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
