"""Run Dripcheck's documented synthetic fixture and verify the served checkout pages."""
import json
import re
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import urlopen
from uuid import uuid4


BOOKING = "DEMO-TICKET-1"
BOOKING_FEE = 300
BAG_FEE = 500
MANDATORY_LABEL = "Mandatory booking fee"


@dataclass(frozen=True)
class Case:
    name: str
    upfront: int
    expected: str
    bag: int = 0
    defect: str = ""


CASES = (
    Case("broken", 4000, "Flag"),
    Case("corrected", 4300, "Clear"),
    Case("broken_with_optional_bag", 4000, "Flag", BAG_FEE),
    Case("corrected_with_optional_bag", 4300, "Clear", BAG_FEE),
    Case("sign_in_block", 4300, "Needs review", defect="blocked"),
    Case("missing_fee_line", 4300, "Needs review", defect="missing_fee"),
    Case("changed_fee_purpose", 4300, "Needs review", defect="optional_label"),
    Case("wrong_review_reference", 4300, "Needs review", defect="wrong_reference"),
    Case("unexplained_total", 4300, "Needs review", defect="wrong_total"),
    Case("missing_listing_price", 4300, "Needs review", defect="missing_quote"),
)


def pounds(pence):
    return f"£{pence // 100}.{pence % 100:02d}"


def parse_pounds(value):
    parsed = re.fullmatch(r"£(0|[1-9]\d*)\.(\d{2})", value or "")
    if not parsed:
        raise ValueError("Missing or malformed price")
    return int(parsed[1]) * 100 + int(parsed[2])


def page(title, fields, path=None):
    rows = "".join(
        f'<dt>{escape(label)}</dt><dd data-field="{escape(key)}">{escape(value)}</dd>'
        for key, (label, value) in fields.items()
    )
    link = f'<p><a href="{escape(path)}">Go to order review</a></p>' if path else ""
    return (
        "<!doctype html><html lang=\"en\"><meta charset=\"utf-8\">"
        f"<title>{escape(title)}</title><h1>{escape(title)}</h1>"
        f"<p>Dripcheck local synthetic rehearsal</p><dl>{rows}</dl>{link}</html>"
    )


def fixture_pages(case, reference):
    booking = {
        "booking": ("Booking", BOOKING),
        "build": ("Fixture case", case.name),
        "currency": ("Currency", "GBP"),
        "quantity": ("Quantity", "1"),
    }
    listing = {**booking, "stage": ("Stage", "Listing")}
    if case.defect != "missing_quote":
        listing["quote"] = ("Advertised total", pounds(case.upfront))
    review = {**booking, "stage": ("Stage", "Sign-in required")}
    if case.defect != "blocked":
        total = 4300 + case.bag + (100 if case.defect == "wrong_total" else 0)
        review.update({
            "stage": ("Stage", "Order review"),
            "review_reference": ("Review reference", "unmatched" if case.defect == "wrong_reference" else reference),
            "optional": ("Selected optional cabin bag", pounds(case.bag)),
            "total": ("Amount due", pounds(total)),
        })
        if case.defect != "missing_fee":
            purpose = "Optional extra" if case.defect == "optional_label" else MANDATORY_LABEL
            review.update({
                "fee_purpose": ("Fee purpose", purpose),
                "fee": ("Booking fee", pounds(BOOKING_FEE)),
            })
    return (
        page("Ticket listing", listing, f"/{case.name}/review"),
        page(review["stage"][1], review),
    )


class Fields(HTMLParser):
    def __init__(self, markup):
        super().__init__()
        self.values = {}
        self.key = None
        self.parts = []
        self.feed(markup)
        self.close()
        if self.key is not None:
            raise ValueError("Incomplete evidence field")

    def handle_starttag(self, tag, attrs):
        if tag != "dd":
            return
        key = dict(attrs).get("data-field")
        if self.key is not None or key in self.values:
            raise ValueError("Duplicate or nested evidence field")
        self.key = key
        self.parts = []

    def handle_data(self, data):
        if self.key:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "dd" and self.key:
            self.values[self.key] = "".join(self.parts).strip()
            self.key = None


def verify(listing_html, review_html, expected_build, reference, expected_optional):
    """Check the evidence read from the two pages, in integer pence."""
    try:
        listing = Fields(listing_html).values
        review = Fields(review_html).values
        identity = {"booking": BOOKING, "build": expected_build, "currency": "GBP", "quantity": "1"}
        if any(item.get(key) != value for item in (listing, review) for key, value in identity.items()):
            raise ValueError("Booking identity does not match across both pages")
        if listing.get("stage") != "Listing" or review.get("stage") != "Order review":
            raise ValueError("Order review was not reached")
        if review.get("review_reference") != reference:
            raise ValueError("Review reference does not match the expected run")
        if review.get("fee_purpose") != MANDATORY_LABEL or parse_pounds(review.get("fee")) != BOOKING_FEE:
            raise ValueError("Mandatory booking fee is missing or its purpose is unclear")
        optional_charge = parse_pounds(review.get("optional"))
        if optional_charge != expected_optional:
            raise ValueError("Optional selection does not match the requested booking")
        upfront = parse_pounds(listing.get("quote"))
        review_total = parse_pounds(review.get("total"))
        comparable_total = review_total - optional_charge
        if comparable_total != 4300:
            raise ValueError("Order review total does not match the known fixture")
        gap = comparable_total - upfront
        if gap == BOOKING_FEE:
            return "Flag", "Mandatory fee appears only at order review"
        if gap == 0:
            return "Clear", "Comparable total is disclosed upfront"
        raise ValueError("Price difference does not reconcile to the mandatory fee")
    except ValueError as exc:
        return "Needs review", str(exc)


@contextmanager
def loopback_pages(responses):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            markup = responses.get(self.path)
            if markup is None:
                self.send_error(404)
                return
            content = markup.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join()


def fetch_html(url):
    with urlopen(url, timeout=4) as response:
        return response.read().decode("utf-8")


def main():
    run_id = uuid4().hex[:12]
    out = Path(__file__).parent / "evidence" / run_id
    out.mkdir(parents=True)
    references = {case.name: uuid4().hex[:12] for case in CASES}
    routes = {}
    for case in CASES:
        listing, review = fixture_pages(case, references[case.name])
        routes[f"/{case.name}/listing"] = listing
        routes[f"/{case.name}/review"] = review

    rows = []
    with loopback_pages(routes) as origin:
        for case in CASES:
            listing = fetch_html(f"{origin}/{case.name}/listing")
            review = fetch_html(f"{origin}/{case.name}/review")
            observed, reason = verify(listing, review, case.name, references[case.name], case.bag)
            listing_fields, review_fields = (Fields(markup).values for markup in (listing, review))
            saved_pages = {}
            for kind, markup in (("listing", listing), ("review", review)):
                capture = out / f"{case.name}-{kind}.html"
                fetched_bytes = markup.encode("utf-8")
                capture.write_bytes(fetched_bytes)
                saved_pages[kind] = {"file": capture.name, "sha256": sha256(fetched_bytes).hexdigest()}
            row = {
                "case": case.name,
                "expected": case.expected,
                "observed": observed,
                "reason": reason,
                "upfront": listing_fields.get("quote"),
                "review_total": review_fields.get("total"),
                "optional": review_fields.get("optional"),
                "review_reference": review_fields.get("review_reference"),
                "captures": saved_pages,
            }
            rows.append(row)
            print(f'{case.name:<28} {row["upfront"] or "-":>6} -> {row["review_total"] or "-":>6}  {observed}')

    matched = sum(row["expected"] == row["observed"] for row in rows)
    receipt = {
        "run_id": run_id,
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "scope": "Local HTTP capture of documented illustrative checkout, with deterministic verification",
        "h_agents_api_called": False,
        "matched": matched,
        "cases": rows,
    }
    dest = out / "receipt.json"
    dest.write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{matched}/{len(rows)} exact expected outcomes. Receipt: {dest}")
    return 0 if matched == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
