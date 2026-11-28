"""Send the verified synthetic checkout finding and recovery to Zendesk."""

import argparse
import json
import os
import re
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from http.client import HTTPSConnection
from pathlib import Path
from uuid import UUID, uuid4

from dripcheck_local import MANDATORY_LABEL, parse_pounds


READ_FIELDS = (
    "listing_reference", "advertised_total", "review_reference", "review_total",
    "booking_fee", "fee_purpose",
)
SCOPES = "tickets:read tickets:write"
REHEARSAL_SCOPE = "Synthetic checkout on a temporary HTTPS tunnel"
CONSOLE_SCOPE = "Synthetic release-console checkout on a temporary HTTPS tunnel"
CHECKOUT_TRACE = (
    ("visit", None, "listing"),
    ("advance", "listing", "tickets"),
    ("advance", "tickets", "basket"),
    ("advance", "basket", "review"),
)


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_json(path, data):
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def sync_lock(state_path):
    """Serialize two launchers or retries operating on the same H receipt."""
    with state_path.with_suffix(".lock").open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("Another process is syncing this H receipt") from None
        yield


def load_credentials():
    """Use the ticket-scoped local OAuth client, or settings injected by a secret store."""
    config = {name: os.getenv(f"DRIPCHECK_ZENDESK_{name.upper()}") for name in (
        "subdomain", "client_id", "client_secret", "requester_id",
    )}
    if not any(config.values()) and os.name == "nt" and os.getenv("LOCALAPPDATA"):
        path = Path(os.environ["LOCALAPPDATA"]) / "Dripcheck" / "zendesk-oauth.json"
        if path.is_file():
            config = json.loads(path.read_text(encoding="utf-8"))
            secret = subprocess.run(
                [
                    "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference='Stop'; "
                    "$protected=[Console]::In.ReadToEnd(); "
                    "$secure=ConvertTo-SecureString $protected; "
                    "[Console]::Write([Net.NetworkCredential]::new('', $secure).Password)",
                ],
                input=config.get("client_secret_dpapi", ""), text=True,
                capture_output=True, timeout=12, check=False,
            )
            if secret.returncode != 0:
                raise RuntimeError("Could not open the Windows-protected Zendesk credential")
            config["client_secret"] = secret.stdout.strip()
    if not all(config.get(name) for name in ("subdomain", "client_id", "client_secret", "requester_id")):
        raise RuntimeError("Zendesk OAuth client and trial requester are not configured")
    return config


class Zendesk:
    def __init__(self, config):
        self.subdomain = config["subdomain"]
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{1,61}[a-z0-9])", self.subdomain):
            raise ValueError("Invalid Zendesk subdomain")
        self.host = f"{self.subdomain}.zendesk.com"
        self.requester = int(config["requester_id"])
        if self.requester < 1:
            raise ValueError("Zendesk requester must be an existing trial agent")
        secret = config["client_secret"]
        if not secret or any(character.isspace() for character in secret) or secret.endswith(("...", "…")):
            raise ValueError("Zendesk requires the full generated OAuth client secret")
        self.token = None
        response = self.request("POST", "/oauth/tokens", {
            "grant_type": "client_credentials", "client_id": config["client_id"],
            "client_secret": secret, "scope": SCOPES, "expires_in": 1800,
        })
        if not isinstance(response.get("access_token"), str) or not response["access_token"]:
            raise RuntimeError("Zendesk did not return an OAuth access token")
        self.token = response["access_token"]

    def request(self, method, route, data=None, idempotency_key=None):
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        connection = HTTPSConnection(self.host, timeout=15)
        try:
            body = None if data is None else json.dumps(data).encode("utf-8")
            connection.request(method, route, body=body, headers=headers)
            response = connection.getresponse()
            if not 200 <= response.status < 300:
                raise RuntimeError(f"Zendesk returned HTTP {response.status} for {method} {route}")
            return json.loads(response.read())
        finally:
            connection.close()

    def read_ticket(self, ticket_id, external_id):
        ticket = self.request("GET", f"/api/v2/tickets/{ticket_id}.json")["ticket"]
        if ticket.get("id") != ticket_id or ticket.get("external_id") != external_id:
            raise RuntimeError("Zendesk ticket does not match this Dripcheck run")
        notes = self.request("GET", f"/api/v2/tickets/{ticket_id}/comments.json")["comments"]
        return ticket, notes


def verified_observation(receipt, name, verdict):
    case = receipt["cases"].get(name, {})
    evidence = case.get("h_observations")
    if (
        case.get("case") != name or case.get("status") != "completed"
        or case.get("verified") is not True
        or case.get("verdict") != verdict or case.get("expected_verdict") != verdict
        or not isinstance(evidence, dict) or evidence != case.get("expected")
        or any(not isinstance(evidence.get(key), str) or not evidence[key] for key in READ_FIELDS)
        or evidence["fee_purpose"] != MANDATORY_LABEL
    ):
        return None
    if receipt["scope"] == CONSOLE_SCOPE:
        trace_id = case.get("console_trace_id")
        events = case.get("events")
        if (
            not isinstance(trace_id, str) or not re.fullmatch(r"[a-f0-9]{32}", trace_id)
            or not isinstance(events, list) or not all(isinstance(event, dict) for event in events)
            or tuple((event.get("kind"), event.get("from"), event.get("step")) for event in events)
            != CHECKOUT_TRACE
            or evidence["listing_reference"] != f"L-{trace_id[:8]}"
            or evidence["review_reference"] != f"R-{trace_id[:8]}"
        ):
            return None
    elif case.get("public_pages_match") is not True:
        return None
    try:
        replay = f"https://platform.hcompany.ai/agents/sessions/{UUID(case['session_id'])}"
        listing, total, fee = (parse_pounds(evidence[key]) for key in (
            "advertised_total", "review_total", "booking_fee",
        ))
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if case.get("replay") != replay or fee <= 0 or listing <= 0:
        return None
    if total - listing != (fee if verdict == "Flag" else 0):
        return None
    return {**evidence, "replay": replay}


def internal_note_exists(notes, content):
    expected = " ".join(content.split())
    return any(
        note.get("public") is False
        and expected == " ".join((note.get("plain_body") or note.get("body") or "").split())
        for note in notes
    )


def sync_ticket(receipt, state_path, client):
    """Create once for one H run, and solve only after its matching corrected rerun."""
    run_id = receipt.get("run_id")
    if (
        not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{12}", run_id)
        or receipt.get("scope") not in (REHEARSAL_SCOPE, CONSOLE_SCOPE)
        or receipt.get("endpoint_only") is not False or not receipt.get("finished_at")
        or not isinstance(receipt.get("cases"), dict)
    ):
        raise ValueError("Zendesk sync needs a finished hosted synthetic Dripcheck receipt")
    broken = verified_observation(receipt, "broken", "Flag")
    if broken is None:
        return {"status": "skipped", "reason": "No verified late mandatory fee"}
    corrected = verified_observation(receipt, "corrected", "Clear")
    matching_fix = (
        corrected is not None and corrected["replay"] != broken["replay"]
        and corrected["review_total"] == broken["review_total"]
        and corrected["booking_fee"] == broken["booking_fee"]
    )
    issue = f"dripcheck-run-{run_id}"
    finding = (
        f"Synthetic partner checkout for the marketplace release team. H run {run_id}. "
        f"The listing shows {broken['advertised_total']}. Order review shows "
        f"{broken['review_total']} after adding a mandatory {broken['booking_fee']} booking fee. "
        f"Ask the responsible team to disclose {broken['review_total']} on the listing.\n\n"
        f"Broken-build H replay\n{broken['replay']}"
    )
    with sync_lock(state_path):
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {
            "run_id": run_id, "subdomain": client.subdomain, "external_id": issue,
        }
        if (state.get("run_id"), state.get("subdomain"), state.get("external_id")) != (
            run_id, client.subdomain, issue,
        ):
            raise RuntimeError("Zendesk receipt belongs to another run or workspace")
        ticket_id = state.get("ticket_id")
        if ticket_id is not None and (type(ticket_id) is not int or ticket_id < 1):
            raise RuntimeError("Zendesk receipt contains an invalid ticket ID")
        if ticket_id is None:
            state.setdefault("create_started_at", utc_now())
            elapsed = datetime.now(timezone.utc) - datetime.fromisoformat(state["create_started_at"])
            if elapsed.total_seconds() >= 7200:
                raise RuntimeError("Zendesk creation reply is missing and its retry key has expired")
            write_json(state_path, state)
            created = client.request("POST", "/api/v2/tickets.json", {"ticket": {
                "external_id": issue,
                "subject": f"[Dripcheck Demo] Late mandatory fee on partner checkout ({run_id})",
                "requester_id": client.requester, "assignee_id": client.requester,
                "status": "open", "tags": ["dripcheck_demo", "synthetic_checkout"],
                "comment": {"body": finding, "public": False},
            }}, idempotency_key=issue)["ticket"]
            ticket_id = created.get("id")
            if type(ticket_id) is not int or ticket_id < 1:
                raise RuntimeError("Zendesk did not return a usable ticket ID")
            state.update(ticket_id=ticket_id, ticket_url=f"https://{client.host}/agent/tickets/{ticket_id}")
            write_json(state_path, state)
        ticket, notes = client.read_ticket(ticket_id, issue)
        if not internal_note_exists(notes, finding):
            raise RuntimeError("Zendesk did not return the verified finding as an internal note")
        if matching_fix:
            recovery = (
                f"Verified the corrected synthetic partner checkout in H run {run_id}. "
                f"The listing and review both show {corrected['review_total']}. The mandatory "
                f"{corrected['booking_fee']} booking fee is included in the upfront total.\n\n"
                f"Corrected-build H replay\n{corrected['replay']}"
            )
            has_recovery = internal_note_exists(notes, recovery)
            if ticket["status"] == "solved" and has_recovery:
                pass
            elif has_recovery or ticket["status"] in {"closed", "solved"}:
                raise RuntimeError("Zendesk ticket state changed outside this verified correction")
            else:
                client.request("PUT", f"/api/v2/tickets/{ticket_id}.json", {"ticket": {
                    "status": "solved", "safe_update": True, "updated_stamp": ticket["updated_at"],
                    "comment": {"body": recovery, "public": False},
                }})
                ticket, notes = client.read_ticket(ticket_id, issue)
                if ticket["status"] != "solved" or not internal_note_exists(notes, recovery):
                    raise RuntimeError("Zendesk did not confirm the Solved status and internal correction")
        state.update(status=ticket["status"], correction_verified=matching_fix, verified_at=utc_now())
        write_json(state_path, state)
        return state


def sync_path(path):
    receipt = json.loads(path.read_text(encoding="utf-8"))
    result = sync_ticket(receipt, path.with_name("zendesk.json"), Zendesk(load_credentials()))
    print(f"Zendesk: {result['status']} — {result.get('ticket_url') or result.get('reason')}")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path, help="The finished hosted H run receipt.json")
    try:
        sync_path(parser.parse_args().receipt)
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc)) from None
