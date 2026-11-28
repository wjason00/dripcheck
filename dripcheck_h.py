"""Rehearse the broken and corrected Dripcheck case in H's hosted browser."""
import argparse
import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from dripcheck_local import CASES, Fields, fetch_html, fixture_pages, loopback_pages, verify


API = "https://agp.eu.hcompany.ai/api/v2"
AGENT = "h/web-surfer-flash"
TERMINAL = {"completed", "failed", "timed_out", "interrupted", "cancelled"}
READ_FIELDS = ("listing_reference", "advertised_total", "review_reference", "review_total", "booking_fee", "fee_purpose")
SCHEMA = {
    "type": "object",
    "properties": {field: {"type": "string"} for field in READ_FIELDS},
    "required": list(READ_FIELDS),
    "additionalProperties": False,
}


def h_request(key, route, payload=None, method=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(
        API + route, data=data, method=method,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=15) as reply:
            content = reply.read()
            return json.loads(content) if content else None
    except HTTPError as exc:
        raise RuntimeError(f"H API returned HTTP {exc.code} for {request.get_method()} {route}") from None


@contextmanager
def temporary_tunnel(local_origin):
    args = ["ngrok", "http", local_origin, "--inspect=false", "--log=stdout", "--log-format=json"]
    with subprocess.Popen(
        args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as tunnel:
        messages = Queue()
        reader = Thread(target=lambda: [messages.put(line) for line in tunnel.stdout], daemon=True)
        reader.start()
        latest_code = None
        try:
            deadline = monotonic() + 14
            while monotonic() < deadline:
                try:
                    line = messages.get(timeout=0.5)
                except Empty:
                    if tunnel.poll() is not None:
                        break
                    continue
                found = re.search(r"ERR_NGROK_\d+", line)
                if found:
                    latest_code = found[0]
                try:
                    payload = json.loads(line)
                except ValueError:
                    continue
                url = str(payload.get("url", ""))
                if payload.get("msg") == "started tunnel" and urlsplit(url).scheme == "https":
                    yield url.rstrip("/")
                    return
            raise RuntimeError(f"ngrok could not start an HTTPS tunnel ({latest_code or 'no public URL returned'})")
        finally:
            if tunnel.poll() is None:
                tunnel.terminate()
                try:
                    tunnel.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    tunnel.kill()


def public_listing(url):
    request = Request(url, headers={"ngrok-skip-browser-warning": "true"})
    with urlopen(request, timeout=10) as reply:
        return reply.read().decode("utf-8")


def run_h_case(key, public_url, expected, local_verdict, result, save):
    prompt = (
        f"Open {public_url}. Only use this synthetic site. If ngrok shows a Visit Site "
        "screen, use its Visit Site button. On the ticket listing, copy the Listing reference "
        "and Advertised total. Click Go to order review. Copy the Review reference, Amount due, "
        "Booking fee, and Fee purpose from the next page. Copy GBP amounts verbatim including "
        "the £ sign and two decimal places, with no extra words. Stop at order review. "
        "Do not pay, enter data, or sign in. Return the six observed fields as JSON. "
        "If any field is absent, set its string to empty. Never guess."
    )
    session = h_request(key, "/sessions", {
        "agent": AGENT, "queue": False, "messages": prompt,
        "overrides": {"agent.answer_format": SCHEMA},
    })
    session_id = session["id"]
    result["session_id"] = session_id
    result["replay"] = f"https://platform.hcompany.ai/agents/sessions/{session_id}"
    print(f'{result["case"]}: started H session {session_id}', flush=True)
    save()
    deadline = monotonic() + 165
    while monotonic() < deadline:
        status = h_request(key, f"/sessions/{session_id}/status")
        result["status"] = status["status"]
        if status["status"] in TERMINAL:
            break
        sleep(3)
    else:
        raise RuntimeError("H browser did not finish within the rehearsal timebox")
    if result["status"] != "completed":
        code = status.get("error_code") or "no error code"
        raise RuntimeError(f"H ended with status {result['status']} ({code})")
    answer = h_request(key, f"/sessions/{session_id}").get("latest_answer")
    if isinstance(answer, str):
        answer = json.loads(answer)
    if not isinstance(answer, dict):
        raise RuntimeError("H returned no structured answer")
    result["h_observations"] = answer
    result["verified"] = answer == expected and local_verdict == result["expected_verdict"]
    result["verdict"] = local_verdict if result["verified"] else "Needs review"
    if not result["verified"]:
        result["mismatched_fields"] = [k for k in READ_FIELDS if answer.get(k) != expected[k]]
    print(
        f'{result["case"]}: {answer.get("advertised_total")} -> '
        f'{answer.get("review_total")}, {result["verdict"]} '
        f'(exact evidence match={result["verified"]})', flush=True,
    )
    save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--endpoint-only", action="store_true")
    parser.add_argument("--zendesk", action="store_true", help="Sync verified findings to the configured Zendesk trial")
    args = parser.parse_args()
    if args.endpoint_only and args.zendesk:
        parser.error("--zendesk requires hosted H observations")
    key = None
    if not args.endpoint_only:
        key = args.key_file.read_text(encoding="utf-8-sig").strip() if args.key_file else os.getenv("HAI_API_KEY")
        if not key:
            parser.error("Supply the event H key via the private key-file handoff or HAI_API_KEY")
        if args.zendesk:
            from dripcheck_zendesk import Zendesk, load_credentials, sync_ticket

            zendesk = Zendesk(load_credentials())
        remaining = h_request(key, "/quota/tokens").get("remaining")
        if not isinstance(remaining, int) or remaining < 4_000_000:
            raise RuntimeError("Could not confirm enough included H tokens for both sessions")
        available = h_request(key, "/sessions/quota").get("available")
        if not isinstance(available, int) or available < 1:
            raise RuntimeError("H has no free browser session on this account")

    cases = CASES[:2]
    run_id = uuid4().hex[:12]
    routes, inputs = {}, {}
    out = Path(__file__).parent / "evidence" / f"h-{run_id}"
    out.mkdir(parents=True)
    receipt = {
        "run_id": run_id, "scope": "Synthetic checkout on a temporary HTTPS tunnel",
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "endpoint_only": args.endpoint_only, "cases": {},
    }
    dest = out / "receipt.json"

    # Writes are serialized even when both browser sessions finish together.
    from threading import RLock

    lock = RLock()

    def save():
        with lock:
            tmp = dest.with_suffix(".tmp")
            tmp.write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            tmp.replace(dest)

    save()
    print(f"Receipt: {dest}", flush=True)
    for case in cases:
        route = f"/check/{uuid4().hex[:14]}"
        review_ref, listing_ref = uuid4().hex[:10], uuid4().hex[:10]
        listing, review = fixture_pages(case, review_ref)
        listing = listing.replace(f'/{case.name}/review', route + "/review").replace(
            "</dl>", f'<dt>Listing reference</dt><dd data-field="listing_reference">{listing_ref}</dd></dl>',
        )
        routes[route], routes[route + "/review"] = listing, review
        inputs[case.name] = (case, route, review_ref)

    try:
        with loopback_pages(routes) as local, temporary_tunnel(local) as public:
            for name, (case, route, review_ref) in inputs.items():
                listing, review = fetch_html(local + route), fetch_html(local + route + "/review")
                if public_listing(public + route) != listing or public_listing(public + route + "/review") != review:
                    raise RuntimeError("Public checkout does not match the local test fixture")
                for stage, markup in (("listing", listing), ("review", review)):
                    (out / f"{name}-{stage}.html").write_bytes(markup.encode("utf-8"))
                listing_fields, review_fields = (Fields(markup).values for markup in (listing, review))
                expected = {
                    "listing_reference": listing_fields["listing_reference"],
                    "advertised_total": listing_fields["quote"],
                    "review_reference": review_fields["review_reference"],
                    "review_total": review_fields["total"],
                    "booking_fee": review_fields["fee"],
                    "fee_purpose": review_fields["fee_purpose"],
                }
                verdict, _ = verify(listing, review, name, review_ref, 0)
                if verdict != case.expected:
                    raise RuntimeError("Verifier disagrees with the case definition")
                receipt["cases"][name] = {
                    "case": name, "public_pages_match": True, "expected": expected,
                    "expected_verdict": case.expected, "verified": False,
                }
                inputs[name] = (public + route, expected, verdict)
            save()
            print("Both public HTTPS checkout paths match all four local pages", flush=True)

            if not args.endpoint_only:
                def check(name, inputs_for_name):
                    result = receipt["cases"][name]
                    try:
                        run_h_case(key, *inputs_for_name, result, save)
                    except (RuntimeError, URLError, ValueError, KeyError) as exc:
                        result.update(error=str(exc), verdict="Needs review")
                        session_id = result.get("session_id")
                        if session_id and result.get("status") not in TERMINAL:
                            try:
                                h_request(key, f"/sessions/{session_id}", method="DELETE")
                                result["cancellation_requested"] = True
                            except (RuntimeError, URLError, ValueError) as cancel_error:
                                result["cancellation_error"] = str(cancel_error)
                        print(f"{name}: {exc}", flush=True)
                        save()

                with ThreadPoolExecutor(max_workers=min(2, available)) as pool:
                    for future in [pool.submit(check, name, job) for name, job in inputs.items()]:
                        future.result()
    except (RuntimeError, URLError, ValueError, OSError) as exc:
        receipt["error"] = str(exc)
        print(exc, flush=True)
    receipt["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    receipt["passed"] = (
        "error" not in receipt and len(receipt["cases"]) == 2
        and all(case["public_pages_match"] if args.endpoint_only else case["verified"]
                for case in receipt["cases"].values())
    )
    save()
    if args.zendesk:
        result = sync_ticket(receipt, out / "zendesk.json", zendesk)
        print(f"Zendesk: {result['status']} — {result.get('ticket_url') or result.get('reason')}", flush=True)
        if result["status"] != "solved":
            return 1
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, URLError, OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc)) from None
