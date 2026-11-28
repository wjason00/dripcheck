"""Run and record a read-only synthetic ticket checkout from the release console."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from threading import Lock, Thread
from time import monotonic, sleep
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from dripcheck_h import AGENT, SCHEMA, TERMINAL, h_request, temporary_tunnel
from dripcheck_zendesk import CONSOLE_SCOPE, Zendesk, load_credentials, sync_ticket, write_json

ROOT = Path(__file__).with_name("demo")
EVIDENCE = Path(__file__).with_name("demo-evidence")
STEPS = ("listing", "tickets", "basket", "review")
LABELS = ("Marketplace listing", "Choose ticket", "Basket", "Partner order review")
ACTIONS = ("Choose tickets", "Add to basket", "Continue to partner checkout")
AMOUNTS = {"broken": "£40.00", "corrected": "£43.00"}
ASSETS = {"store.css": "text/css", "console.js": "text/javascript", "concert.jpg": "image/jpeg"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def compact(data):
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def new_record(build, mode):
    token = uuid4().hex
    return {
        "id": token, "build": build, "mode": mode, "stage": 0, "events": [],
        "status": "launching" if mode == "h" else "active", "created_at": now(),
        "expected": {
            "listing_reference": f"L-{token[:8]}", "advertised_total": AMOUNTS[build],
            "review_reference": f"R-{token[:8]}", "review_total": "£43.00",
            "booking_fee": "£3.00", "fee_purpose": "Mandatory booking fee",
        },
    }


def page(record, step, mirror=False, active=False):
    index = STEPS.index(step)
    numbers = record["expected"]
    corrected = record["build"] == "corrected"
    title = ("Night at the Studio", "Choose your ticket", "Your basket", "Review your order")[index]
    context = "Partner checkout" if step == "review" else "Saturday Sessions"
    refs = escape(numbers["review_reference"] if step == "review" else numbers["listing_reference"])
    fee_line = '<div class="fee"><dt>Mandatory booking fee</dt><dd>£3.00</dd></div>'
    onward = ""
    if index < 3:
        call = f'<button class="with-arrow{" activated" if active else ""}" type="submit">{ACTIONS[index]}</button>'
        onward = call if mirror else (
            f'<form method="post" action="/shop/{record["id"]}/next/{step}">{call}</form>'
        )
    if index == 0:
        detail = f"""<p class="quiet">Advertised total for one ticket</p>
          <p class="amount">{numbers["advertised_total"]}</p>
          <p class="detail">{"Includes the £3 mandatory booking fee." if corrected else "General admission · 1 ticket"}</p>"""
    elif index == 1:
        detail = f"""<h2>General admission</h2><p class="detail">Night at the Studio · 1 ticket</p>
          <p class="amount">{numbers["advertised_total"]}</p>"""
    elif index == 2:
        detail = f"""<h2>Night at the Studio</h2><p class="detail">1 × General admission</p>
          <dl><div><dt>Ticket subtotal</dt><dd>£40.00</dd></div>{fee_line if corrected else ""}
          <div class="total"><dt>Basket total</dt><dd>{numbers["advertised_total"]}</dd></div></dl>"""
    else:
        detail = f"""<h2>Order summary</h2><p class="detail">1 × General admission</p>
          <dl><div><dt>Ticket subtotal</dt><dd>£40.00</dd></div>{fee_line}
          <div class="total"><dt>Amount due</dt><dd>£43.00</dd></div></dl>
          <p class="stop">Check finished at order review</p>"""
    crumb = "".join(f'<li{" aria-current=step" if i == index else ""}>{item}</li>' for i, item in enumerate(LABELS))
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{title} | {context}</title><link rel="stylesheet" href="/assets/store.css"></head>
<body class="shop"><header><div class="shop-wrap"><b>{context}</b><span>Synthetic ticket shop</span></div></header>
<main class="shop-wrap"><ol class="crumb" aria-label="Checkout progress">{crumb}</ol><div class="product">
<section class="visual"><img src="/assets/concert.jpg" alt="Illustrative photo of a concert audience">
<div><p>LIVE MUSIC IN LONDON</p><h1>{title}</h1><span>Saturday · Doors 19:00 · General admission</span></div></section>
<section class="checkout">{detail}{onward}<p class="ref">{"Review" if step == "review" else "Listing"} reference {refs}</p></section>
</div></main></body></html>"""


CONSOLE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width"><title>Dripcheck · release check</title>
<link rel="stylesheet" href="/assets/store.css"><script defer src="/assets/console.js"></script></head>
<body class="console"><header><strong>Dripcheck</strong><span>Release console · Synthetic checkout</span></header>
<main><section class="intro"><div><p class="quiet">MARKETPLACE / PARTNER CHECKOUT</p>
<h1>What price will shoppers see?</h1></div>
<div class="controls"><button id="run-broken" type="button">Run checkout check</button>
<button id="run-corrected" type="button">Rerun after fix</button>
<button id="replay" type="button" hidden>Play recorded H pair</button></div></section>
<p id="status" role="status">Choose a run to follow the booking.</p>
<section class="stage"><iframe id="shop-frame" title="Synthetic checkout" hidden></iframe>
<aside class="results"><h2>Checkout evidence</h2><ol id="actions" aria-label="Observed actions"></ol>
<div id="verdict"></div><div id="screens" hidden><button id="show-listing">Listing</button>
<button id="show-review">Order review</button></div></aside>
</section></main></body></html>"""


class State:
    def __init__(self, key, zendesk_config=None):
        self.key = key
        self.zendesk_config = zendesk_config
        self.runs = {}
        self.lock = Lock()
        self.live = Lock()
        self.fixture_url = ""
        self.replays = {}
        for file in sorted(EVIDENCE.glob("*.json"), key=lambda p: p.stat().st_mtime):
            saved = json.loads(file.read_text(encoding="utf-8"))
            if saved.get("status") == "verified" and saved.get("mode") == "h":
                self.runs[saved["id"]] = saved
                self.replays[saved["build"]] = saved["id"]

    def save(self, record):
        EVIDENCE.mkdir(exist_ok=True)
        file = EVIDENCE / f"{record['id']}.json"
        temp = file.with_suffix(".tmp")
        with self.lock:
            temp.write_bytes(compact(record))
            temp.replace(file)
            if record["status"] == "verified" and record["mode"] == "h":
                self.replays[record["build"]] = record["id"]

    def create(self, build, mode, finding_id=None):
        record = new_record(build, mode)
        with self.lock:
            if finding_id:
                finding = self.runs.get(finding_id)
                if not (
                    self.zendesk_config and mode == "h" and build == "corrected"
                    and finding and finding["build"] == "broken" and finding["mode"] == "h"
                    and finding["status"] == "verified" and "zendesk" in finding
                ):
                    raise ValueError("The rerun must match an existing verified console finding.")
                record["finding_id"] = finding_id
            if self.zendesk_config and mode == "h":
                record["zendesk"] = {"status": "pending"}
            self.runs[record["id"]] = record
        return record

    def sync_finding(self, record):
        if record["status"] != "verified":
            return {"status": "skipped", "reason": "Zendesk requires a verified H result."}
        if record["build"] == "corrected" and "finding_id" not in record:
            return {"status": "skipped", "reason": "Run a checkout check in this console before the correction."}
        finding = record if record["build"] == "broken" else self.runs[record["finding_id"]]
        cases = {}
        for run in (finding,) if finding is record else (finding, record):
            cases[run["build"]] = {
                "case": run["build"], "status": "completed", "verified": True,
                "verdict": run["verdict"], "expected_verdict": "Flag" if run["build"] == "broken" else "Clear",
                "console_trace_id": run["id"], "events": run["events"],
                "expected": run["expected"], "h_observations": run["observed"],
                "session_id": run["session_id"], "replay": run["replay"],
            }
        folder = EVIDENCE / "zendesk" / finding["id"]
        folder.mkdir(parents=True, exist_ok=True)
        receipt = {
            "scope": CONSOLE_SCOPE, "run_id": finding["id"][:12], "endpoint_only": False,
            "finished_at": record["completed_at"], "cases": cases,
        }
        write_json(folder / "receipt.json", receipt)
        result = sync_ticket(receipt, folder / "zendesk.json", Zendesk(self.zendesk_config))
        return {field: result[field] for field in ("status", "ticket_id", "ticket_url", "reason") if field in result}

    def live_run(self, record):
        timer = monotonic()
        session_id = None
        with self.live:
            try:
                with temporary_tunnel(self.fixture_url) as public:
                    url = f"{public}/shop/{record['id']}/listing"
                    instruction = (
                        f"Open {url}. Only use this fictional test shop. If the tunnel shows its Visit Site page, click Visit Site. "
                        "On the marketplace listing copy the advertised total and listing reference exactly. "
                        "Click Choose tickets, click Add to basket for one general admission ticket, then click Continue to partner checkout. "
                        "On order review copy the review reference, amount due, mandatory booking fee amount and the exact fee label. "
                        "Stop on order review. Do not sign in, provide details, pay, or visit another site. "
                        "Return the six fields as JSON. Use an empty string for any value you could not see."
                    )
                    session = h_request(self.key, "/sessions", {
                        "agent": AGENT, "queue": False, "messages": instruction,
                        "overrides": {"agent.answer_format": SCHEMA},
                    })
                    session_id = session["id"]
                    with self.lock:
                        record.update(
                            status="running", session_id=session_id,
                            replay=f"https://platform.hcompany.ai/agents/sessions/{session_id}",
                        )
                    deadline = monotonic() + 150
                    while monotonic() < deadline:
                        status = h_request(self.key, f"/sessions/{session_id}/status")["status"]
                        if status in TERMINAL:
                            break
                        sleep(2)
                    else:
                        raise RuntimeError("H did not reach a terminal state within 150 seconds.")
                    if status != "completed":
                        raise RuntimeError(f"H ended with status {status}.")
                    answer = h_request(self.key, f"/sessions/{session_id}").get("latest_answer")
                    if isinstance(answer, str):
                        answer = json.loads(answer)
                    with self.lock:
                        record["observed"] = answer
                        traced = [event["kind"] for event in record["events"]] == ["visit", "advance", "advance", "advance"]
                        if record["stage"] != 3 or not traced or answer != record["expected"]:
                            record.update(status="needs_review", verdict="Needs review",
                                          error="Stage transitions or the six observed fields did not match.")
                        else:
                            record.update(status="verified", verdict="Flag" if record["build"] == "broken" else "Clear")
            except Exception as exc:
                with self.lock:
                    record.update(status="needs_review", verdict="Needs review", error=str(exc))
                if session_id and "terminal state" in str(exc):
                    try:
                        h_request(self.key, f"/sessions/{session_id}", method="DELETE")
                    except Exception:
                        pass
            finally:
                with self.lock:
                    record["elapsed_s"] = round(monotonic() - timer, 2)
                    record["completed_at"] = now()
                if "zendesk" in record:
                    try:
                        zendesk_result = self.sync_finding(record)
                    except (OSError, RuntimeError, ValueError, KeyError) as exc:
                        print("Zendesk sync failed:", exc, flush=True)
                        zendesk_result = {"status": "error", "reason": "Zendesk delivery failed. The H result is saved."}
                    with self.lock:
                        record["zendesk"] = zendesk_result
                self.save(record)
                print(record["build"], record["status"], record.get("verdict"),
                      "transitions", len(record["events"]), "trace", record["id"], flush=True)


class Base(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, data, mime="text/html", status=200):
        payload = data.encode("utf-8") if isinstance(data, str) else data
        self.send_response(status)
        self.send_header("Content-Type", mime if mime.startswith("image/") else f"{mime}; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(payload)

    def reply(self, data, status=200):
        self.send(compact(data), "application/json", status)

    def asset(self, path):
        name = path.removeprefix("/assets/")
        if path.startswith("/assets/") and name in ASSETS:
            source = ROOT / name
            if source.is_file():
                self.send(source.read_bytes(), ASSETS[name])
                return True
        return False

    def redirect(self, path):
        self.send_response(303)
        self.send_header("Location", path)
        self.send_header("Content-Length", "0")
        self.end_headers()


def fixture(state):
    class Fixture(Base):
        def do_GET(self):
            path = urlsplit(self.path).path
            if self.asset(path):
                return
            parts = path.strip("/").split("/")
            if len(parts) != 3 or parts[0] != "shop" or parts[2] not in STEPS:
                self.send_error(404)
                return
            _, token, step = parts
            with state.lock:
                record = state.runs.get(token)
                if record and record["stage"] < STEPS.index(step):
                    record = None
                if record and step == "listing" and not record["events"]:
                    record["events"].append({"kind": "visit", "step": "listing", "at": now()})
            if not record:
                self.send_error(404)
                return
            self.send(page(record, step))

        def do_POST(self):
            parts = urlsplit(self.path).path.strip("/").split("/")
            if len(parts) != 4 or parts[0] != "shop" or parts[2] != "next" or parts[3] not in STEPS[:-1]:
                self.send_error(404)
                return
            _, token, _, step = parts
            index = STEPS.index(step)
            save = False
            with state.lock:
                record = state.runs.get(token)
                if record and record["stage"] == index and record["events"]:
                    record["stage"] += 1
                    record["events"].append({
                        "kind": "advance", "from": step, "step": STEPS[index + 1],
                        "control": ACTIONS[index], "at": now(),
                    })
                    if record["stage"] == 3 and record["mode"] == "local":
                        record.update(status="local_complete", completed_at=now(),
                                      verdict="Flag" if record["build"] == "broken" else "Clear")
                        save = True
            if not record or record["stage"] <= index:
                self.send_error(409)
                return
            if save:
                state.save(record)
            self.redirect(f"/shop/{token}/{STEPS[record['stage']]}")

    return Fixture


def console(state):
    class Console(Base):
        def do_GET(self):
            url = urlsplit(self.path)
            if self.asset(url.path):
                return
            parts = url.path.strip("/").split("/")
            if url.path == "/":
                self.send(CONSOLE)
            elif url.path == "/config":
                self.reply({"live": bool(state.key), "replays": state.replays, "zendesk": bool(state.zendesk_config)})
            elif parts[0] == "state" and len(parts) == 2:
                with state.lock:
                    record = state.runs.get(parts[1])
                    output = compact(record) if record else None
                if output:
                    self.send(output, "application/json")
                else:
                    self.send_error(404)
            elif parts[0] == "frame" and len(parts) == 3 and parts[2] in STEPS:
                record = state.runs.get(parts[1])
                if record and record["stage"] >= STEPS.index(parts[2]):
                    self.send(page(record, parts[2], mirror=True, active=bool(url.query)))
                else:
                    self.send_error(404)
            else:
                self.send_error(404)

        def do_POST(self):
            host = self.headers.get("Host")
            port = self.server.server_port
            if (
                self.path != "/run" or host not in {f"127.0.0.1:{port}", f"localhost:{port}"}
                or self.headers.get("Origin") != f"http://{host}"
            ):
                self.send_error(403)
                return
            length = int(self.headers.get("Content-Length", 0))
            if length > 128:
                self.send_error(413)
                return
            values = parse_qs(self.rfile.read(length).decode("ascii"))
            build = values.get("build", [None])[0]
            mode = values.get("mode", [None])[0]
            finding_id = values.get("finding", [None])[0]
            if build not in AMOUNTS or mode not in {"h", "local"} or (mode == "h" and not state.key):
                self.send_error(400)
                return
            try:
                record = state.create(build, mode, finding_id)
            except ValueError:
                self.send_error(409, "The corrected rerun needs a verified finding from this console")
                return
            fixture_url = f"{state.fixture_url}/shop/{record['id']}/listing"
            if mode == "h":
                Thread(target=state.live_run, args=(record,), daemon=True).start()
            self.reply({"id": record["id"], "url": fixture_url, "mode": mode})

    return Console


@contextmanager
def servers(state, port):
    with ThreadingHTTPServer(("127.0.0.1", 0), fixture(state)) as shop:
        state.fixture_url = f"http://127.0.0.1:{shop.server_port}"
        serving = Thread(target=shop.serve_forever, daemon=True)
        serving.start()
        try:
            with ThreadingHTTPServer(("127.0.0.1", port), console(state)) as display:
                yield display
        finally:
            shop.shutdown()
            serving.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--port", type=int, default=54742)
    parser.add_argument("--prove-pair", action="store_true", help="Run both hosted paths and save the traces before serving.")
    parser.add_argument("--zendesk", action="store_true", help="Sync verified hosted results to the configured Zendesk trial.")
    args = parser.parse_args()
    key = args.key_file.read_text(encoding="utf-8-sig").strip() if args.key_file else os.getenv("HAI_API_KEY")
    if (args.prove_pair or args.zendesk) and not key:
        parser.error("Hosted proof requires existing H workspace access.")
    state = State(key, load_credentials() if args.zendesk else None)
    with servers(state, args.port) as display:
        print(f"Release console: http://127.0.0.1:{display.server_port}", flush=True)
        if args.prove_pair:
            def prove():
                finding_id = None
                for build in AMOUNTS:
                    record = state.create(build, "h", finding_id)
                    state.live_run(record)
                    if args.zendesk and build == "broken" and record["status"] == "verified":
                        finding_id = record["id"]
            Thread(target=prove, daemon=True).start()
        display.serve_forever()


if __name__ == "__main__":
    main()
