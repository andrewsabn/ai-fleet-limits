"""Parse provider readings without retaining raw responses or session content."""

import json
import os
import queue
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

from .model import Window, number, timestamp, window_name

SOURCE_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError)


def optional_time(value):
    try:
        return timestamp(value)
    except SOURCE_ERRORS:
        return None


def buckets(items, remaining_key, reset_key, *, scale=1, used=False):
    windows = {}
    for name, bucket in items:
        try:
            percent = number(bucket[remaining_key]) * scale
            if used:
                percent = 100 - percent
            windows[window_name(name)] = Window(round(percent, 8), optional_time(bucket.get(reset_key)))
        except SOURCE_ERRORS:
            continue
    return windows


def claude(payload):
    limits = payload.get("rate_limits") or {}
    items = ((name, limits.get(name) or {}) for name in ("five_hour", "seven_day"))
    return buckets(items, "used_percentage", "resets_at", used=True), False


def duration_name(value):
    minutes = number(value)
    if not minutes.is_integer() or minutes <= 0:
        raise ValueError("invalid quota duration")
    return {300: "5h", 10080: "7d"}.get(minutes, f"{int(minutes)}m")


def codex_limits(payload, *, log=False):
    duration = "window_minutes" if log else "windowDurationMins"
    used = "used_percent" if log else "usedPercent"
    reset = "resets_at" if log else "resetsAt"
    reached = "rate_limit_reached_type" if log else "rateLimitReachedType"
    items = []
    for slot in ("primary", "secondary"):
        reading = payload.get(slot)
        if not isinstance(reading, dict):
            continue
        try:
            name = duration_name(reading[duration])
        except SOURCE_ERRORS:
            name = slot
        items.append((name, reading))
    return buckets(items, used, reset, used=True), bool(payload.get(reached))


def codex(payload):
    return codex_limits((payload.get("result") or {}).get("rateLimits") or {})


def gemini(payload, group=None):
    groups = payload["command"]["data"]["groups"]
    matches = [item for item in groups if group is None or item.get("name") == group]
    if len(matches) != 1:
        raise ValueError("select exactly one usage group")
    items = ((bucket["window"], bucket) for bucket in matches[0].get("buckets", [])
             if isinstance(bucket, dict) and "window" in bucket)
    return buckets(items, "remaining_fraction", "reset_time", scale=100), False


def ratio_window(remaining, cap, reset):
    cap = number(cap)
    if cap <= 0:
        raise ValueError("allowance must be positive")
    return Window(100 * number(remaining) / cap, optional_time(reset))


def ollama(payload):
    included = payload.get("included") or {}
    items = ((name, included.get(name) or {}) for name in ("session", "weekly"))
    windows = buckets(items, "remaining_percent", "resets_at")
    if not windows and "balance_usd" in included:
        try:
            windows["billing"] = ratio_window(included["balance_usd"], included["allowance_usd"],
                                               (included.get("period") or {}).get("until"))
        except SOURCE_ERRORS:
            pass
    return windows, False


def kimi_detail(detail):
    cap = number(detail["limit"])
    remaining = detail["remaining"] if "remaining" in detail else cap - number(detail["used"])
    return ratio_window(remaining, cap, detail.get("resetTime"))


def kimi(payload):
    usage = payload.get("usages") or {}
    items = ((window, usage.get(field) or {}) for field, window in (("limit_5h", "5h"), ("limit_7d", "7d")))
    windows = buckets(items, "used_ratio", "reset_time", scale=100, used=True)
    if isinstance(payload.get("usage"), dict):
        try:
            windows["billing"] = kimi_detail(payload["usage"])
        except SOURCE_ERRORS:
            pass
    minutes_per_unit = {"TIME_UNIT_MINUTE": 1, "TIME_UNIT_HOUR": 60, "TIME_UNIT_DAY": 1440,
                        "TIME_UNIT_WEEK": 10080}
    for limit in payload.get("limits") or []:
        try:
            window = limit["window"]
            minutes = number(window["duration"]) * minutes_per_unit[window["timeUnit"]]
            windows[duration_name(minutes)] = kimi_detail(limit["detail"])
        except SOURCE_ERRORS:
            continue
    return windows, False

def manual(payload):
    """Adapter template: map a balance export to named Windows and a blocked flag."""
    items = payload["windows"].items()
    windows = buckets(items, "remaining", "resets_at")
    blocked = payload.get("blocked", False)
    if type(blocked) is not bool:
        raise ValueError("blocked must be boolean")
    return windows, blocked


def app_server(command=("codex", "app-server"), timeout=20):
    messages = queue.Queue()

    def read_messages(stream):
        try:
            for line in stream:
                try:
                    messages.put(json.loads(line))
                except ValueError:
                    continue
        finally:
            messages.put(None)

    deadline = time.monotonic() + timeout
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace") as process:
        reader = threading.Thread(target=read_messages, args=(process.stdout,), daemon=True)
        reader.start()

        def send(message):
            process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
            process.stdin.flush()

        def response(want):
            while time.monotonic() < deadline:
                try:
                    message = messages.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty:
                    break
                if message is None:
                    raise OSError("app-server closed")
                if isinstance(message, dict) and message.get("id") == want:
                    if "result" not in message or "error" in message:
                        raise ValueError("app-server request failed")
                    return message
            raise TimeoutError("app-server timeout")

        try:
            send({"id": 1, "method": "initialize",
                  "params": {"clientInfo": {"name": "fleet-limits", "version": "1"}}})
            response(1)
            send({"method": "initialized"})
            send({"id": 2, "method": "account/rateLimits/read"})
            return response(2)
        finally:
            process.kill()
            reader.join()


def session_logs(location, now):
    path = Path(location).expanduser()
    files = path.rglob("*.jsonl") if path.is_dir() else (path,)
    latest = None
    for file in files:
        try:
            with file.open(encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if '"rate_limits"' not in line:
                        continue
                    try:
                        message = json.loads(line)
                        at = timestamp(message["timestamp"])
                        limits = message["payload"]["rate_limits"]
                        if at > now or not isinstance(limits, dict):
                            continue
                        windows, blocked = codex_limits(limits, log=True)
                        if (windows or blocked) and (latest is None or at > latest[0]):
                            latest = at, windows, blocked
                    except SOURCE_ERRORS:
                        continue
        except OSError:
            continue
    if latest is None:
        raise ValueError("no supported quota events in session logs")
    return latest


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_json(url, key=None):
    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(urllib.request.Request(url, headers=headers), timeout=15) as response:
        return json.load(response)


PARSERS = {"claude": claude, "codex": codex, "gemini": gemini,
           "ollama": ollama, "kimi": kimi, "manual": manual}
CAPTURE_SOURCES = {"claude": "statusline", "codex": "app-server-export",
                   "gemini": "usage-export-version-dependent", "ollama": "balance-export",
                   "kimi": "coding-api-export-unofficial", "manual": "manual"}


def snapshot(provider, observed_at, parsed, source):
    windows, blocked = parsed
    if not windows and not blocked:
        raise ValueError("no supported quota windows")
    return {"provider": provider, "observed_at": observed_at, "windows": windows,
            "blocked": blocked, "source": source}


def capture(provider, settings, payload, observed_at):
    adapter = settings["adapter"]
    parser = PARSERS[adapter]
    parsed = parser(payload, settings.get("usage_group")) if adapter == "gemini" else parser(payload)
    return snapshot(provider, observed_at, parsed, CAPTURE_SOURCES[adapter])


def collect(provider, settings, now):
    adapter = settings["adapter"]
    if adapter == "codex":
        try:
            return snapshot(provider, now, codex(app_server()), "app-server")
        except SOURCE_ERRORS:
            if not settings.get("session_logs"):
                raise
            at, windows, blocked = session_logs(settings["session_logs"], now)
            return snapshot(provider, at, (windows, blocked), "session-log-undocumented")
    if adapter == "ollama":
        key = os.environ.get("OLLAMA_API_KEY")
        if key:
            try:
                parsed = ollama(http_json("https://ollama.com/api/balance", key))
                return snapshot(provider, now, parsed, "cloud-balance")
            except SOURCE_ERRORS:
                if not settings.get("local_daemon"):
                    raise
        if settings.get("local_daemon"):
            parsed = ollama(http_json("http://localhost:11434/api/balance"))
            return snapshot(provider, now, parsed, "local-daemon-version-dependent")
        raise ValueError("cloud balance requires an API key")
    if adapter == "kimi":
        key = os.environ.get("KIMI_CODE_API_KEY")
        if not key:
            raise ValueError("usage endpoint requires a Kimi Code key")
        parsed = kimi(http_json("https://api.kimi.com/coding/v1/usages", key))
        return snapshot(provider, now, parsed, "coding-api-unofficial")
    path = Path(settings["reading_file"]).expanduser()
    with path.open(encoding="utf-8") as handle:
        payload = json.load(handle)
        observed_at = timestamp(payload.get("observed_at", os.fstat(handle.fileno()).st_mtime))
    if observed_at > now:
        raise ValueError("reading has a future timestamp")
    return capture(provider, settings, payload, observed_at)
