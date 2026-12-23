#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""InstaBox always-on keeper for the Jesus Self bot.

Why this exists
---------------
A free InstaBox machine is force-stopped after 480 minutes (8 h) of continuous
run, and every API call then fails with 409 machine_cooldown for 5-20 minutes.
Pausing and resuming the machine restarts that 8 h counter immediately with NO
cooldown, and a resume restores the machine's memory, so the bot process inside
keeps running as if nothing happened.

The machine is also auto-paused after ~30 minutes without real activity. Only
`exec`, file access, terminal/SSH traffic, requests to public ports and CPU
load count as activity - a plain status GET does NOT. So this keeper sends a
tiny `exec` every tick.

Where to run it
---------------
OUTSIDE the machine (a second host / free VPS / GitHub Actions). A paused
machine cannot execute anything, so the keeper must not live on the machine it
is keeping alive.

Configuration (environment)
---------------------------
INSTABOX_API_KEY      required. Dashboard -> API keys.
INSTABOX_MACHINE_ID   required. The m_... id (or the machine name).
INSTABOX_API_URL      default https://api.instabox.sh
ROTATE_AFTER_MIN      default 465  (rotate after this many minutes of uptime)
POLL_SECONDS          default 600  (daemon mode; 10 min keeps idle pause away)
RUN_ONCE              1 = one tick then exit (cron / GitHub Actions)
STATE_FILE            default /tmp/instabox_keepalive_state.json
"""
import datetime as _dt
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

API = (os.getenv("INSTABOX_API_URL") or "https://api.instabox.sh").rstrip("/")
KEY = (os.getenv("INSTABOX_API_KEY") or "").strip()
MID = (os.getenv("INSTABOX_MACHINE_ID") or "").strip()
ROTATE_AFTER_MIN = int(os.getenv("ROTATE_AFTER_MIN", "465"))
# Safety margin in minutes: rotate this long BEFORE the machine's runtime cap.
# Free boxes cap a run at 120 min (growing to 480) and a runtime pause triggers a
# 5-20 min cooldown during which every wake path fails - the bot goes dark.
# Rotating (suspend->resume) resets the run timer with NO cooldown and keeps the
# running processes, so we stay far away from the cap.
ROTATE_SAFETY_MIN = int(os.getenv("ROTATE_SAFETY_MIN", "75"))
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "600"))
RUN_ONCE = (os.getenv("RUN_ONCE", "") or "").strip().lower() in ("1", "true", "yes", "on")
STATE_FILE = os.getenv("STATE_FILE") or "/tmp/instabox_keepalive_state.json"


def log(msg):
    ts = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    print("[%s] %s" % (ts, msg), flush=True)


def api(method, path, body=None, accept_json=True):
    headers = {"X-API-Key": KEY, "Idempotency-Key": str(uuid.uuid4())}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if not accept_json:
        headers["Accept"] = "application/json"
    req = urllib.request.Request(API + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8") or "{}"
            try:
                return resp.status, json.loads(raw)
            except Exception:
                return resp.status, {"raw": raw[:500]}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8") or "{}"
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"raw": raw[:500]}
    except Exception as exc:
        return 0, {"error": "%s: %s" % (type(exc).__name__, exc)}


def _now_iso():
    return _dt.datetime.now(_dt.timezone.utc).isoformat()


def _parse_time(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            return _dt.datetime.fromtimestamp(float(value), _dt.timezone.utc)
        except Exception:
            return None
    s = str(value).strip()
    if not s:
        return None
    if s.isdigit():
        try:
            return _dt.datetime.fromtimestamp(int(s), _dt.timezone.utc)
        except Exception:
            return None
    try:
        return _dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def _load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_state(data):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
    except Exception as exc:
        log("state file not written: %s" % exc)


def _machine_fields(payload):
    if not isinstance(payload, dict):
        return {}
    for key in ("machine", "sandbox", "data"):
        inner = payload.get(key)
        if isinstance(inner, dict):
            return inner
    return payload


def _state_of(machine):
    for key in ("state", "status", "lifecycle"):
        val = machine.get(key)
        if isinstance(val, str) and val:
            return val.strip().lower()
    return ""


def _run_started_at(machine):
    for key in ("runStartedAt", "run_started_at", "startedAt", "started_at",
                "bootedAt", "booted_at"):
        if key in machine:
            parsed = _parse_time(machine.get(key))
            if parsed is not None:
                return parsed
    return None


def _get_machine():
    status, payload = api("GET", "/v1/machines/%s" % MID)
    if status == 200:
        return 200, _machine_fields(payload)
    if status in (404, 405):
        status2, payload2 = api("GET", "/v1/machines")
        if status2 == 200:
            items = payload2.get("machines") or payload2.get("data") or []
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict) and (item.get("id") == MID or item.get("name") == MID):
                        return 200, item
    return status, _machine_fields(payload)


def _post(path, body=None):
    status, payload = api("POST", path, body=body)
    if status in (200, 201, 202, 204):
        return payload if payload is not None else {}
    if status == 409:
        detail = payload.get("error") if isinstance(payload, dict) else payload
        log("%s -> 409 %s (retrying on the next tick)" % (path, detail))
        return None
    log("%s -> HTTP %s %s" % (path, status, str(payload)[:300]))
    return None


def _wait_operation(op, timeout=120):
    if not isinstance(op, dict):
        time.sleep(10)
        return
    op_id = op.get("id") or op.get("operation_id") or op.get("operationId")
    if not op_id and isinstance(op.get("operation"), dict):
        op_id = op["operation"].get("id")
    if not op_id:
        time.sleep(10)
        return
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, payload = api("GET", "/v1/operations/%s" % op_id)
        if status >= 400:
            time.sleep(10)
            return
        data = payload.get("operation", payload) if isinstance(payload, dict) else {}
        state = str(data.get("status") or data.get("state") or "").strip().lower()
        if state in ("succeeded", "success", "done", "completed"):
            log("operation %s %s" % (op_id, state))
            return
        if state in ("failed", "error", "cancelled", "canceled"):
            log("operation %s %s: %s" % (op_id, state, str(data)[:300]))
            return
        time.sleep(3)
    log("operation %s still running after %ss" % (op_id, timeout))


def _rotate_threshold(machine):
    """Minutes of uptime after which we rotate (suspend->resume).

    The machine's real runtime cap (maxRunMinutes) is authoritative: on the free
    plan it starts at 120 min and grows with use up to 480. Rotating a margin
    BEFORE that cap avoids the runtime pause + its 5-20 min cooldown. GitHub
    scheduled workflows can be delayed by tens of minutes, so the margin is
    deliberately large (ROTATE_SAFETY_MIN, default 75).
    """
    try:
        max_run = int(machine.get("maxRunMinutes"))
    except Exception:
        max_run = 0
    if max_run > 0:
        return max(30, max_run - max(5, ROTATE_SAFETY_MIN))
    # Fallback when the field is missing (older API): explicit env or old default.
    if ROTATE_AFTER_MIN and ROTATE_AFTER_MIN > 0 and ROTATE_AFTER_MIN < 400:
        return ROTATE_AFTER_MIN
    return 465


def _rotate(state):
    log("rotating: suspend -> resume (resets the 8 h run counter, keeps memory)")
    op = _post("/v1/machines/%s/suspend" % MID)
    if op is None:
        return
    _wait_operation(op, 120)
    op2 = _post("/v1/machines/%s/resume" % MID)
    if op2 is None:
        log("resume failed; next tick will retry")
        return
    _wait_operation(op2, 120)
    _save_state(dict(state, run_started_at=_now_iso(), last_rotate_at=_now_iso(), last_action="rotate"))


def _nudge(machine):
    """Send a tiny exec so the idle timer (30 min) never fires.

    Real activity = exec / file access / terminal / public port / CPU load.
    A plain status GET does not count. Body shape differs between API versions,
    so try the common variants.
    """
    for path in ("/v1/machines/%s/exec" % MID,):
        for body in ({"command": "true"}, {"cmd": "true"}, {"command": ["true"]}):
            status, payload = api("POST", path, body=body)
            if status in (200, 201, 202, 204):
                log("nudge ok (exec accepted, HTTP %s)" % status)
                return True
            if status == 409:
                log("nudge -> 409 cooldown")
                return False
            if status in (400, 422):
                continue
            log("nudge failed HTTP %s %s" % (status, str(payload)[:200]))
            return False
    log("nudge: no exec body variant accepted (machine stays up, idle pause risk)")
    return False


def tick():
    state = _load_state()
    status, machine = _get_machine()
    if status == 409:
        log("API says 409 (machine is in cooldown); retrying later")
        return
    if status != 200:
        log("GET machine failed: HTTP %s %s" % (status, str(machine)[:300]))
        return

    name = _state_of(machine)
    log("machine state=%s" % (name or "?"))

    if name in ("paused", "suspended", "hibernated", "stopped_paused"):
        log("machine is paused -> resume")
        op = _post("/v1/machines/%s/resume" % MID)
        if op is not None:
            _wait_operation(op, 120)
            _save_state(dict(state, run_started_at=_now_iso(), last_action="resume"))
        return

    if name and name not in ("running", "started", "active", "ready"):
        log("state %r is not handled; leaving the machine alone" % name)
        return

    started = _run_started_at(machine)
    if started is None:
        started = _parse_time(state.get("run_started_at"))
    if started is None:
        started = _parse_time(state.get("last_rotate_at"))
    if started is None:
        # No way to learn the uptime (API field missing on this version and no
        # persisted state). Rotate once, then the saved state drives the rest.
        log("run start time unknown -> one baseline rotation")
        _rotate(state)
        return

    elapsed_min = (_dt.datetime.now(_dt.timezone.utc) - started).total_seconds() / 60.0
    threshold = _rotate_threshold(machine)
    log("uptime ~%.0f min (runtime cap %s, rotate at %s)" % (elapsed_min, machine.get("maxRunMinutes"), threshold))

    if elapsed_min >= threshold:
        _rotate(state)
        return

    # Not time to rotate yet: keep the idle timer from pausing the machine.
    _nudge(machine)


def main():
    if not KEY or not MID:
        print("INSTABOX_API_KEY and INSTABOX_MACHINE_ID must be set", file=sys.stderr)
        return 2
    if RUN_ONCE:
        tick()
        return 0
    log("keeper started (poll %ss, rotate at %s min)" % (POLL_SECONDS, ROTATE_AFTER_MIN))
    while True:
        try:
            tick()
        except KeyboardInterrupt:
            log("stopped")
            break
        except Exception as exc:
            log("tick error: %s: %s" % (type(exc).__name__, exc))
        time.sleep(POLL_SECONDS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
