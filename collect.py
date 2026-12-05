#!/usr/bin/env python3
"""Collect OpenCode month spend and Go rate-limit usage for the Omarchy bar.

Prints exactly one JSON object on stdout. Never writes to stderr, never
prints credentials, and always exits 0 so the panel keeps its last reading.
"""

import calendar
import csv
import io
import json
import locale
import math
import os
import selectors
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, time as dtime, timezone

GO_URL = "https://opencode.ai/inference/go/v1/usage"
BUDGET_URL = "https://opencode.ai/console/api/policies/current-budgets"
CONSOLE_USAGE_URL = "https://opencode.ai/console/api/activity/usage?view=personal"
CONSOLE_EXPORT_URL = "https://opencode.ai/console/api/v2/usage/export?range=90d"
CONSOLE_BUDGET_URL = "https://opencode.ai/console/api/activity/budgets"
JSON_CAP = 262144
CSV_CAP = 2097152
GO_CAP = 16384
GO_TIMEOUT = 8
CSV_TIMEOUT = 20
STATS_TIMEOUT = 20
STATS_CAP = 8 * 1024 * 1024
CREDENTIAL_TIMEOUT = 3.0
AUTH_CAP = 65536
READ_CHUNK = 65536
MAX_MODELS = 200
MAX_CSV_ROWS = 50000
MODEL_RAW_CAP = 2048
MODEL_FIELD_CAP = 128
REPORT_CAP = 1048576
META_FIELD_CAP = 64
GLOBAL_TIMEOUT = 45
DEADLINE_ERROR = "Collector deadline reached"
ALLOWED_SCHEME = "https"
ALLOWED_HOST = "opencode.ai"
ALLOWED_PORT = 443
WINDOW_LABELS = (
    ("rolling", "Rolling (5h)"),
    ("weekly", "Weekly (7d)"),
    ("monthly", "Monthly"),
)

try:
    # calendar.month_name follows LC_TIME; pin it so the label stays English
    # regardless of the desktop's language.
    locale.setlocale(locale.LC_TIME, "C")
except Exception:
    pass


def allowed_url(url):
    """True only for the documented HTTPS origin.

    The collector talks to one host; a redirect or a malformed URL must never
    hand the bearer token to another one.
    """
    try:
        parsed = urllib.parse.urlsplit(url)
    except Exception:
        return False
    if parsed.scheme != ALLOWED_SCHEME:
        return False
    if parsed.hostname != ALLOWED_HOST:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    return port in (None, ALLOWED_PORT)


class SameOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse a redirect before urllib forwards the request (and its token)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed_url(newurl):
            raise urllib.error.URLError("blocked redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


OPENER = urllib.request.build_opener(SameOriginRedirectHandler())


class StageTimeout(Exception):
    """A stage exceeded its wall-clock slice."""


def remaining_time(deadline):
    return deadline - time.monotonic()


def stage_budget(deadline, timeout):
    left = remaining_time(deadline)
    if left <= 0:
        raise StageTimeout("collector deadline exhausted")
    return min(float(timeout), left)


def run_bounded(operation, timeout):
    """Run one operation in a daemon thread and join it for the timeout.

    A resolver blocked in getaddrinfo cannot be interrupted reliably, so it
    must not run on the main thread. On timeout the thread is abandoned; it
    is a daemon, holds no shared state, and cannot print or write output.
    """
    box = {"done": False, "value": None, "error": None}
    def worker():
        try:
            box["value"] = operation()
        except BaseException as error:
            box["error"] = error
        finally:
            box["done"] = True
    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join(max(0.0, float(timeout)))
    if not box["done"]:
        raise StageTimeout("stage deadline exceeded")
    if box["error"] is not None:
        raise box["error"]
    return box["value"]


def read_capped(response, cap, deadline):
    """Read chunks under a byte cap, checking the deadline between reads.

    The caller's daemon-worker join is what stops a single blocked read.
    """
    chunks = []
    total = 0
    while True:
        if time.monotonic() >= deadline:
            raise TimeoutError("deadline exceeded")
        chunk = response.read(min(READ_CHUNK, cap - total + 1))
        if not chunk:
            break
        total += len(chunk)
        if total > cap:
            raise ValueError("response too large")
        chunks.append(chunk)
    return b"".join(chunks)


CURRENT_CHILD_PGID = None


def kill_child_group(pgid):
    if not pgid:
        return
    try:
        os.killpg(pgid, signal.SIGKILL)
    except Exception:
        pass


def _terminate(signum, frame):
    # The panel watchdog may stop us mid-run; do not leave opencode/node forked
    # in their own session behind.
    kill_child_group(CURRENT_CHILD_PGID)
    os._exit(0)


def install_signal_handlers():
    try:
        signal.signal(signal.SIGTERM, _terminate)
    except Exception:
        pass


def run_capped(command, timeout, cap):
    """Run a command in its own session with capped stdout and a deadline.

    Returns (bytes, None) on success, otherwise (None, reason) where reason is
    "timeout", "cap", or "failed". stderr is discarded because no caller
    reads it.
    """
    global CURRENT_CHILD_PGID
    if timeout <= 0:
        return None, "timeout"
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception:
        return None, "failed"

    pgid = process.pid
    CURRENT_CHILD_PGID = pgid
    deadline = time.monotonic() + timeout
    selector = selectors.DefaultSelector()
    chunks = []
    total = 0
    reason = None
    try:
        selector.register(process.stdout, selectors.EVENT_READ)
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                reason = "timeout"
                break
            if not selector.select(left):
                reason = "timeout"
                break
            chunk = os.read(process.stdout.fileno(), READ_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > cap:
                reason = "cap"
                break
            chunks.append(chunk)
    except Exception:
        reason = "failed"
    finally:
        selector.close()

    if reason is not None:
        kill_child_group(pgid)
        try:
            process.wait(timeout=3)
        except Exception:
            pass
        CURRENT_CHILD_PGID = None
        return None, reason

    try:
        process.wait(timeout=max(0.1, deadline - time.monotonic()))
    except Exception:
        kill_child_group(pgid)
        try:
            process.wait(timeout=3)
        except Exception:
            pass
        CURRENT_CHILD_PGID = None
        return None, "timeout"

    CURRENT_CHILD_PGID = None
    if process.returncode != 0:
        return None, "failed"
    return b"".join(chunks), None


def month_start_ms():
    start = datetime.combine(date.today().replace(day=1), dtime.min)
    return int(start.astimezone().timestamp() * 1000)


def month_label():
    today = date.today()
    return "%s %d" % (calendar.month_name[today.month], today.year)


def serialize(payload):
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


def emit_text(text):
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def emit(payload):
    emit_text(serialize(payload))


def bounded_report(payload):
    """Serialize the report, degrading it until it fits the byte cap."""
    text = serialize(payload)
    if len(text.encode("utf-8")) <= REPORT_CAP:
        return text

    original_models = payload.get("models")
    if not isinstance(original_models, list):
        original_models = []
    original_total = payload.get("modelsTotal")
    if not isinstance(original_total, (int, float)) or original_total <= 0:
        original_total = len(original_models)

    month = payload.get("month") if isinstance(payload.get("month"), dict) else {}
    month_tokens = month.get("tokens") if isinstance(month.get("tokens"), dict) else {}
    kept = sort_models([
        item for item in original_models
        if isinstance(item, dict) and item.get("id") != "Other models"
    ])[:12]
    other = other_models_group(
        as_number(month.get("cost")) or 0,
        month_tokens,
        as_number(month.get("requests")) or 0,
        kept,
    )
    if other is not None:
        kept.append(other)
    payload["models"] = kept
    payload["modelsTotal"] = original_total
    payload["modelsError"] = "Model breakdown truncated"
    text = serialize(payload)
    if len(text.encode("utf-8")) <= REPORT_CAP:
        return text

    payload["models"] = []
    payload["modelsError"] = "Model breakdown unavailable"
    payload.pop("modelsTotal", None)
    text = serialize(payload)
    if len(text.encode("utf-8")) <= REPORT_CAP:
        return text

    payload["budget"] = None
    payload["budgetError"] = "Budget unavailable"
    text = serialize(payload)
    if len(text.encode("utf-8")) <= REPORT_CAP:
        return text

    return serialize({
        "ok": False,
        "updatedAt": int(time.time() * 1000),
        "source": "local",
        "month": empty_month(month_label()),
        "models": [],
        "modelsError": "",
        "budget": None,
        "budgetError": "",
        "go": None,
        "goError": "Go limits unavailable",
    })


def token_dict(inp, out, reasoning, cache_read, cache_write):
    total = inp + out + reasoning + cache_read + cache_write
    return {
        "input": inp,
        "output": out,
        "reasoning": reasoning,
        "cacheRead": cache_read,
        "cacheWrite": cache_write,
        "total": total,
    }


def empty_month(label):
    return {
        "label": label,
        "cost": 0.0,
        "requests": 0,
        "asOf": "",
        "tokens": token_dict(0, 0, 0, 0, 0),
    }


def as_count(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(float(value)) or value < 0:
        return None
    return int(value)


def as_number(value):
    """A non-negative number from a JSON value or a numeric string."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except Exception:
            return None
    else:
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


def as_cost(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    if not math.isfinite(float(value)) or value < 0:
        return 0.0
    return float(value)


def model_tokens(value):
    if not isinstance(value, dict):
        return token_dict(0, 0, 0, 0, 0)
    cache = value.get("cache")
    if not isinstance(cache, dict):
        cache = {}
    counts = []
    for raw in (value.get("input"), value.get("output"), value.get("reasoning"),
                cache.get("read"), cache.get("write")):
        parsed = as_count(raw)
        counts.append(parsed if parsed is not None else 0)
    return token_dict(*counts)


def sort_models(models):
    return sorted(models, key=lambda item: (-item["cost"], -item["tokens"]["total"]))


def other_models_group(month_cost, month_tokens, month_requests, models):
    """A row holding whatever the listed models do not account for.

    Recomputed from the month aggregate rather than from the discarded tail,
    so the panel's Total row always reconciles with the headline.
    """
    used_cost = 0.0
    used_requests = 0
    used = {"input": 0, "output": 0, "reasoning": 0, "cacheRead": 0, "cacheWrite": 0}
    for item in models:
        if not isinstance(item, dict):
            continue
        used_cost += as_cost(item.get("cost"))
        used_requests += int(as_number(item.get("requests")) or 0)
        tokens = item.get("tokens")
        if not isinstance(tokens, dict):
            continue
        for key in used:
            used[key] += int(as_number(tokens.get(key)) or 0)

    cost = max(0.0, float(month_cost) - used_cost)
    requests = max(0, int(month_requests) - used_requests)
    counts = {}
    for key in used:
        value = month_tokens.get(key) if isinstance(month_tokens, dict) else 0
        counts[key] = max(0, int(as_number(value) or 0) - used[key])
    if cost <= 1e-9 and requests == 0 and not any(counts.values()):
        return None
    return {
        "id": "Other models",
        "provider": "",
        "variant": "",
        "steps": requests,
        "requests": requests,
        "cost": cost,
        "tokens": token_dict(
            counts["input"],
            counts["output"],
            counts["reasoning"],
            counts["cacheRead"],
            counts["cacheWrite"],
        ),
    }


def month_has_data(collected):
    if not isinstance(collected, dict):
        return False
    month = collected.get("month")
    if not isinstance(month, dict):
        return False
    tokens = month.get("tokens")
    if not isinstance(tokens, dict):
        tokens = {}
    for value in (month.get("cost"), month.get("requests"), tokens.get("total")):
        number = as_number(value)
        if number is not None and number > 0:
            return True
    return False


def cap_label(value, limit=MODEL_FIELD_CAP):
    """A short, single-line model label.

    Only the retained prefix is scanned for control characters, so a huge
    upstream string is never copied or cleaned in full.
    """
    if not isinstance(value, str):
        return ""
    text = value.strip()
    truncated = len(text) > limit
    if truncated:
        text = text[:limit - 1]
    cleaned = "".join(
        " " if (ord(char) < 0x20 or 0x7f <= ord(char) <= 0x9f
                or ord(char) in (0x2028, 0x2029)) else char
        for char in text
    )
    return cleaned + ("…" if truncated else "")


def normalize_model(entry):
    if not isinstance(entry, dict):
        return None
    model = entry.get("model")
    if not isinstance(model, dict):
        model = {}

    model_id = cap_label(model.get("id"))
    provider = cap_label(model.get("providerID"))
    variant = cap_label(model.get("variant")) or "default"

    steps = as_count(entry.get("steps"))
    return {
        "id": model_id if model_id else "unknown",
        "provider": provider,
        "variant": variant,
        "steps": steps if steps is not None else 0,
        "requests": steps if steps is not None else 0,
        "cost": as_cost(entry.get("cost")),
        "tokens": model_tokens(entry.get("tokens")),
    }


def parse_model_value(raw):
    if not isinstance(raw, str) or len(raw) > MODEL_RAW_CAP:
        return "unknown", "", "default"

    text = raw.strip()
    try:
        data = json.loads(text)
    except Exception:
        data = text

    if isinstance(data, dict):
        model_id = cap_label(data.get("id"))
        provider = data.get("providerID")
        if not isinstance(provider, str):
            provider = data.get("provider")
        provider = cap_label(provider)
        variant = cap_label(data.get("variant")) or "default"
        return model_id if model_id else "unknown", provider, variant

    if isinstance(data, str) and data.strip():
        return cap_label(data) or "unknown", "", "default"
    return "unknown", "", "default"


def parse_stats(payload):
    if not isinstance(payload, dict):
        return None

    cost = payload.get("cost")
    if isinstance(cost, bool) or not isinstance(cost, (int, float)):
        return None
    if not math.isfinite(float(cost)) or cost < 0:
        return None

    tokens = payload.get("tokens")
    if not isinstance(tokens, dict):
        return None
    cache = tokens.get("cache")
    if not isinstance(cache, dict):
        return None

    counts = [
        as_count(tokens.get("input")),
        as_count(tokens.get("output")),
        as_count(tokens.get("reasoning")),
        as_count(cache.get("read")),
        as_count(cache.get("write")),
    ]
    if any(value is None for value in counts):
        return None

    normalized_models = []
    raw_models = payload.get("models")
    if isinstance(raw_models, list):
        for entry in raw_models:
            normalized = normalize_model(entry)
            if normalized is not None:
                normalized_models.append(normalized)

    models = sort_models(normalized_models)[:MAX_MODELS]

    requests = as_count(payload.get("steps"))
    if requests is None:
        requests = sum(item["requests"] for item in normalized_models)

    other = None
    if len(normalized_models) > len(models):
        other = other_models_group(float(cost), token_dict(*counts), requests, models)
        if other is not None:
            models.append(other)

    as_of = ""
    stats_range = payload.get("range")
    if isinstance(stats_range, dict):
        to_ms = as_number(stats_range.get("to"))
        if to_ms is not None:
            as_of = datetime.fromtimestamp(to_ms / 1000, timezone.utc) \
                .isoformat(timespec="milliseconds").replace("+00:00", "Z")

    collected = {
        "month": {
            "label": month_label(),
            "cost": float(cost),
            "requests": requests,
            "asOf": as_of,
            "tokens": token_dict(*counts),
        },
        "models": models,
    }
    if other is not None:
        collected["modelsTotal"] = len(models)
    return collected


def utc_now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def month_label_for(iso):
    text = str(iso or "")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return "%s %d" % (calendar.month_name[parsed.month], parsed.year)
    except Exception:
        return month_label()


def utc_first_of_month_day():
    return datetime.now(timezone.utc).date().replace(day=1).isoformat()


def next_month_start_iso():
    now = datetime.now(timezone.utc)
    if now.month == 12:
        year, month = now.year + 1, 1
    else:
        year, month = now.year, now.month + 1
    return "%04d-%02d-01T00:00:00.000Z" % (year, month)


def console_request(tokens, url, cap, timeout, as_json, deadline=None):
    """GET a Console endpoint with the first key that answers.

    A stale key gets the next one; any other failure stops. Each attempt runs
    in a daemon worker joined for the stage budget, so DNS, connect, TLS,
    headers, redirects, and a trickled body cannot hold the main flow.
    """
    if not allowed_url(url):
        return None
    if deadline is None:
        deadline = time.monotonic() + timeout
    try:
        stage_end = time.monotonic() + stage_budget(deadline, timeout)
    except StageTimeout:
        return None
    for token in tokens:
        budget = stage_end - time.monotonic()
        if budget <= 0:
            return None
        request = urllib.request.Request(
            url,
            headers={
                "Authorization": "Bearer " + token,
                "User-Agent": "omarchy-opencode-expense/1.0",
                "Accept": "application/json" if as_json else "text/csv, text/plain, */*",
            },
        )
        def fetch():
            with OPENER.open(request, timeout=budget) as response:
                return read_capped(response, cap, stage_end)

        try:
            body = run_bounded(fetch, budget)
        except urllib.error.HTTPError as error:
            if error.code in (401, 403, 404) or 500 <= error.code < 600:
                continue
            return None
        except Exception:
            return None

        if not as_json:
            try:
                return body.decode("utf-8")
            except Exception:
                return None
        try:
            return json.loads(body)
        except Exception:
            return None
    return None


def normalize_console_usage(payload):
    if not isinstance(payload, dict):
        return None

    cost = as_number(payload.get("totalCostMicroCents"))
    requests = as_number(payload.get("totalRequests"))
    total_tokens = as_number(payload.get("totalTokens"))
    if cost is None or requests is None or total_tokens is None:
        return None
    if cost < 0 or requests < 0 or total_tokens < 0:
        return None

    as_of = cap_label(payload.get("asOf"), META_FIELD_CAP)
    starts_at = cap_label(payload.get("startsAt"), META_FIELD_CAP)
    start_day = starts_at[:10] if len(starts_at) >= 10 else utc_first_of_month_day()

    tokens = token_dict(0, 0, 0, 0, 0)
    tokens["total"] = int(total_tokens)
    month = {
        "label": month_label_for(starts_at),
        "cost": cost / 100000000.0,
        "requests": int(requests),
        "asOf": as_of,
        "tokens": tokens,
    }
    return month, start_day


def _console_row(row, start_day):
    day = row.get("day") or ""
    if day < start_day:
        return None
    provider = cap_label(row.get("provider") or "")
    model = cap_label(row.get("model") or "unknown") or "unknown"
    requests = int(as_number(row.get("requests")) or 0)
    counts = [
        int(as_number(row.get("input_tokens")) or 0),
        int(as_number(row.get("output_tokens")) or 0),
        int(as_number(row.get("cache_read_tokens")) or 0),
        int(as_number(row.get("cache_write_5m_tokens")) or 0)
        + int(as_number(row.get("cache_write_1h_tokens")) or 0),
    ]
    cost = as_number(row.get("cost_usd"))
    if cost is None:
        cost = (as_number(row.get("cost_micro_cents")) or 0) / 100000000.0
    return (provider, model), requests, counts, cost


def _new_group(model, provider):
    return {
        "id": model,
        "provider": provider,
        "variant": "",
        "steps": 0,
        "requests": 0,
        "cost": 0.0,
        "tokens": token_dict(0, 0, 0, 0, 0),
    }


def _add_row(group, requests, counts, cost):
    group["cost"] += cost
    group["requests"] += requests
    group["steps"] = group["requests"]
    group["tokens"] = token_dict(
        group["tokens"]["input"] + counts[0],
        group["tokens"]["output"] + counts[1],
        0,
        group["tokens"]["cacheRead"] + counts[2],
        group["tokens"]["cacheWrite"] + counts[3],
    )


def aggregate_console_csv(text, start_day):
    """Aggregate Console CSV rows, keeping the top models by cost.

    The first pass finds the biggest spenders so a model that appears late in
    the export is still shown. Everything past the cap folds into one group
    so the token and cost totals stay exact.
    """
    if not isinstance(text, str) or text.strip() == "":
        return None

    required = {
        "day", "provider", "model", "requests", "input_tokens", "output_tokens",
        "cache_read_tokens", "cache_write_5m_tokens", "cache_write_1h_tokens", "cost_usd",
    }
    costs = {}
    totals = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}
    row_count = 0
    truncated_rows = False
    try:
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            return None
        for row in reader:
            row_count += 1
            if row_count > MAX_CSV_ROWS:
                truncated_rows = True
                break
            parsed = _console_row(row, start_day)
            if parsed is None:
                continue
            key, requests, counts, cost = parsed
            costs[key] = costs.get(key, 0.0) + cost
            totals["input"] += counts[0]
            totals["output"] += counts[1]
            totals["cacheRead"] += counts[2]
            totals["cacheWrite"] += counts[3]
    except csv.Error:
        return None

    ordered = sorted(costs, key=lambda key: (-costs[key], key))
    top_keys = set(ordered[:MAX_MODELS])
    groups = {}
    other = None
    row_count = 0
    try:
        for row in csv.DictReader(io.StringIO(text)):
            row_count += 1
            if row_count > MAX_CSV_ROWS:
                break
            parsed = _console_row(row, start_day)
            if parsed is None:
                continue
            key, requests, counts, cost = parsed
            if key in top_keys:
                group = groups.get(key)
                if group is None:
                    group = _new_group(key[1], key[0])
                    groups[key] = group
            else:
                group = other
                if group is None:
                    group = _new_group("Other models", "")
                    other = group
            _add_row(group, requests, counts, cost)
    except csv.Error:
        return None

    models = list(groups.values())
    if other is not None:
        models.append(other)
    return sort_models(models), totals, len(costs), truncated_rows


def collect_console_month(tokens, deadline=None):
    if not tokens:
        return None
    if deadline is None:
        deadline = time.monotonic() + GLOBAL_TIMEOUT

    payload = console_request(tokens, CONSOLE_USAGE_URL, JSON_CAP, GO_TIMEOUT, True, deadline)
    normalized = normalize_console_usage(payload)
    if normalized is None:
        return None
    month, start_day = normalized

    models = []
    models_total = 0
    truncated_rows = False
    models_error = ""
    if remaining_time(deadline) <= 0:
        models_error = DEADLINE_ERROR
    else:
        text = console_request(tokens, CONSOLE_EXPORT_URL, CSV_CAP, CSV_TIMEOUT, False, deadline)
        aggregated = aggregate_console_csv(text, start_day) if text else None
        if aggregated is None:
            models_error = (DEADLINE_ERROR if remaining_time(deadline) <= 0
                            else "Model breakdown unavailable")
        else:
            models, totals, models_total, truncated_rows = aggregated
            if truncated_rows:
                # The split would only cover the rows we managed to read;
                # keep the activity endpoint's authoritative totals instead.
                models_error = "Model breakdown truncated"
            else:
                month["tokens"]["input"] = totals["input"]
                month["tokens"]["output"] = totals["output"]
                month["tokens"]["reasoning"] = 0
                month["tokens"]["cacheRead"] = totals["cacheRead"]
                month["tokens"]["cacheWrite"] = totals["cacheWrite"]
                if month["tokens"]["total"] <= 0:
                    month["tokens"]["total"] = (totals["input"] + totals["output"]
                                                + totals["cacheRead"] + totals["cacheWrite"])

    collected = {"month": month, "models": models, "modelsError": models_error}
    if models_total > len(models) and not truncated_rows:
        collected["modelsTotal"] = len(models)
    return collected


def candidate_binaries():
    override = os.environ.get("OPENCODE_BIN", "").strip()
    if override:
        # An explicit override is the only attempt: when it is wrong the
        # collector falls back to the database rather than to another binary.
        return [override]

    candidates = [
        shutil.which("opencode"),
        os.path.expanduser("~/.local/share/mise/shims/opencode"),
        os.path.expanduser("~/.local/share/mise/installs/opencode/latest/node_modules/.bin/opencode"),
    ]
    result = []
    for path in candidates:
        if path and path not in result and os.path.isfile(path):
            result.append(path)
    return result


def from_stats(deadline=None):
    if deadline is None:
        deadline = time.monotonic() + GLOBAL_TIMEOUT
    days = str(date.today().day)
    seen = set()
    for binary in candidate_binaries():
        real = os.path.realpath(binary)
        if real in seen:
            continue
        seen.add(real)
        left = remaining_time(deadline)
        if left <= 0:
            return None
        output, reason = run_capped(
            [binary, "stats", "--json", "--days", days],
            min(STATS_TIMEOUT, left),
            STATS_CAP,
        )
        if reason == "timeout":
            # A hanging wrapper will hang its siblings too; stop here.
            return None
        if output is None:
            continue
        try:
            payload = json.loads(output.decode("utf-8"))
        except Exception:
            continue
        collected = parse_stats(payload)
        if collected is not None:
            return collected
    return None


def database_path():
    explicit = os.environ.get("OPENCODE_DB", "").strip()
    if explicit:
        return os.path.expanduser(explicit)
    data_home = os.environ.get("XDG_DATA_HOME", "").strip()
    base = data_home if data_home else os.path.expanduser("~/.local/share")
    return os.path.join(base, "opencode", "opencode.db")


def open_database(deadline=None):
    path = database_path()
    if not os.path.isfile(path):
        return None
    timeout = 3.0
    if deadline is not None:
        left = remaining_time(deadline)
        if left <= 0:
            return None
        timeout = min(3.0, left)
    try:
        con = sqlite3.connect("file:" + path + "?mode=ro", uri=True, timeout=timeout)
        con.execute("PRAGMA query_only = ON")
        return con
    except Exception:
        return None


def models_from_database(con, table, start):
    if "model" not in {row[1] for row in con.execute("PRAGMA table_info(%s)" % table)}:
        return []
    try:
        rows = con.execute(
            "SELECT CASE WHEN length(CAST(model AS BLOB)) <= ? THEN model END,"
            " COALESCE(SUM(cost), 0),"
            " COALESCE(SUM(tokens_input), 0), COALESCE(SUM(tokens_output), 0),"
            " COALESCE(SUM(tokens_reasoning), 0), COALESCE(SUM(tokens_cache_read), 0),"
            " COALESCE(SUM(tokens_cache_write), 0), COUNT(*)"
            " FROM %s WHERE time_created >= ?"
            " GROUP BY CASE WHEN length(CAST(model AS BLOB)) <= ? THEN model END"
            " ORDER BY SUM(cost) DESC LIMIT ?" % table,
            (MODEL_RAW_CAP, start, MODEL_RAW_CAP, MAX_MODELS),
        ).fetchall()
    except Exception:
        return []

    groups = {}
    for row in rows:
        model_id, provider, variant = parse_model_value(row[0])
        key = (model_id, provider, variant)
        group = groups.get(key)
        if group is None:
            group = {
                "id": model_id,
                "provider": provider,
                "variant": variant,
                "steps": 0,
                "requests": 0,
                "cost": 0.0,
                "tokens": token_dict(0, 0, 0, 0, 0),
            }
            groups[key] = group
        group["cost"] += as_cost(row[1])
        counts = [int(value or 0) for value in row[2:7]]
        group["tokens"] = token_dict(
            group["tokens"]["input"] + counts[0],
            group["tokens"]["output"] + counts[1],
            group["tokens"]["reasoning"] + counts[2],
            group["tokens"]["cacheRead"] + counts[3],
            group["tokens"]["cacheWrite"] + counts[4],
        )
        group["steps"] += int(row[7] or 0)
        group["requests"] = group["steps"]

    # The SQL LIMIT bounds the grouped rows. We deliberately do not report a
    # modelsTotal: parsed model keys can merge raw rows, so any cheap count
    # would be a guess. The panel falls back to the list length instead.
    return sort_models(list(groups.values()))


def from_database(deadline=None):
    if deadline is None:
        deadline = time.monotonic() + GLOBAL_TIMEOUT
    if remaining_time(deadline) <= 0:
        return None
    start = month_start_ms()
    con = open_database(deadline)
    if con is None:
        return None
    try:
        con.set_progress_handler(
            lambda: 1 if time.monotonic() >= deadline else 0,
            1000,
        )
        needed = {
            "time_created",
            "cost",
            "tokens_input",
            "tokens_output",
            "tokens_reasoning",
            "tokens_cache_read",
            "tokens_cache_write",
        }
        for table in ("session_v2", "session"):
            if remaining_time(deadline) <= 0:
                return None
            try:
                columns = {row[1] for row in con.execute("PRAGMA table_info(%s)" % table)}
            except Exception:
                if remaining_time(deadline) <= 0:
                    return None
                continue
            if not needed.issubset(columns):
                continue
            try:
                row = con.execute(
                    "SELECT COUNT(*), COALESCE(SUM(cost), 0),"
                    " COALESCE(SUM(tokens_input), 0), COALESCE(SUM(tokens_output), 0),"
                    " COALESCE(SUM(tokens_reasoning), 0), COALESCE(SUM(tokens_cache_read), 0),"
                    " COALESCE(SUM(tokens_cache_write), 0)"
                    " FROM %s WHERE time_created >= ?" % table,
                    (start,),
                ).fetchone()
            except Exception:
                if remaining_time(deadline) <= 0:
                    return None
                continue
            if not row:
                continue
            if int(row[0]) == 0:
                # An empty newer table must not hide rows in the older one.
                continue
            cost = float(row[1] or 0)
            counts = [int(value or 0) for value in row[2:7]]
            month_tokens = token_dict(*counts)
            model_rows = models_from_database(con, table, start)
            other = other_models_group(cost, month_tokens, int(row[0]), model_rows)
            if other is not None:
                model_rows.append(other)
            collected = {
                "month": {
                    "label": month_label(),
                    "cost": cost,
                    "requests": int(row[0]),
                    "asOf": utc_now_iso(),
                    "tokens": month_tokens,
                },
                "models": model_rows,
            }
            if other is not None:
                collected["modelsTotal"] = len(model_rows)
            if remaining_time(deadline) <= 0:
                collected["modelsError"] = DEADLINE_ERROR
            return collected
        if remaining_time(deadline) <= 0:
            return None
        # Neither table had rows, but both were readable: a real zero month.
        return {"month": empty_month(month_label()), "models": []}
    finally:
        try:
            con.close()
        except Exception:
            pass


def json_key(blob):
    if isinstance(blob, dict):
        value = blob.get("key")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def read_small_regular_file(path, cap):
    """Read a small regular JSON file without opening FIFOs or devices.

    os.stat follows symlinks on purpose (dotfile managers use them), but the
    opened fd must still be the same regular inode and under the byte cap.
    """
    info = os.stat(path)
    if not stat.S_ISREG(info.st_mode) or info.st_size > cap:
        raise ValueError("not a small regular file")
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or opened.st_size > cap:
            raise ValueError("not a small regular file")
        if opened.st_dev != info.st_dev or opened.st_ino != info.st_ino:
            raise ValueError("file changed before open")
        chunks = []
        total = 0
        while True:
            left = cap + 1 - total
            if left <= 0:
                raise ValueError("file too large")
            chunk = os.read(fd, left)
            if not chunk:
                break
            total += len(chunk)
            if total > cap:
                raise ValueError("file too large")
            chunks.append(chunk)
    finally:
        os.close(fd)
    data = json.loads(b"".join(chunks).decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


def credential_db_token(deadline):
    con = open_database(deadline)
    if con is None:
        return None
    try:
        con.set_progress_handler(
            lambda: 1 if time.monotonic() >= deadline else 0,
            1000,
        )
        row = con.execute(
            "SELECT value FROM credential"
            " WHERE integration_id = 'opencode' AND active = 1"
            " AND length(CAST(value AS BLOB)) <= ?"
            " ORDER BY time_updated DESC LIMIT 1",
            (AUTH_CAP,),
        ).fetchone()
        if row and isinstance(row[0], str) and len(row[0]) <= AUTH_CAP:
            return row[0]
    except Exception:
        return None
    finally:
        try:
            con.close()
        except Exception:
            pass
    return None


def credential_tokens(deadline=None):
    if deadline is None:
        deadline = time.monotonic() + CREDENTIAL_TIMEOUT
    cred_deadline = min(deadline, time.monotonic() + CREDENTIAL_TIMEOUT)
    tokens = []

    for name in ("OPENCODE_API_KEY", "OPENCODE_GO_API_KEY"):
        value = os.environ.get(name, "").strip()
        if value:
            tokens.append(value)

    # The credential table carries the key new sessions actually use; an old
    # inactive key in auth.json may still be there and answer 401.
    left = remaining_time(cred_deadline)
    if left > 0:
        try:
            raw = run_bounded(lambda: credential_db_token(cred_deadline), left)
        except Exception:
            raw = None
        if isinstance(raw, str) and len(raw) <= AUTH_CAP:
            try:
                token = json_key(json.loads(raw))
            except Exception:
                token = None
            if token:
                tokens.append(token)

    auth_path = os.path.expanduser("~/.local/share/opencode/auth.json")
    left = remaining_time(cred_deadline)
    if left > 0:
        try:
            auth = run_bounded(
                lambda: read_small_regular_file(auth_path, AUTH_CAP),
                min(1.0, left),
            )
        except Exception:
            auth = None
        entry = auth.get("opencode") if isinstance(auth, dict) else None
        if isinstance(entry, dict):
            for name in ("key", "access"):
                value = entry.get(name)
                if isinstance(value, str) and value.strip():
                    tokens.append(value.strip())
                    break

    unique = []
    for token in tokens:
        if token not in unique:
            unique.append(token)
    return unique


def parse_reset(value):
    if not isinstance(value, str) or value.strip() == "":
        return False
    try:
        datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return True
    except Exception:
        return False


def fetch_go(token, deadline=None):
    if not allowed_url(GO_URL):
        return None
    if deadline is None:
        deadline = time.monotonic() + GO_TIMEOUT
    budget = stage_budget(deadline, GO_TIMEOUT)
    stage_end = time.monotonic() + budget
    request = urllib.request.Request(
        GO_URL,
        headers={
            "Authorization": "Bearer " + token,
            "User-Agent": "omarchy-opencode-expense/1.0",
            "Accept": "application/json",
        },
    )
    def fetch():
        with OPENER.open(request, timeout=budget) as response:
            return read_capped(response, GO_CAP, stage_end)

    body = run_bounded(fetch, budget)
    try:
        payload = json.loads(body)
    except Exception:
        return None
    usage = payload.get("usage") if isinstance(payload, dict) else None
    if not isinstance(usage, dict):
        return None

    limits = []
    for key, label in WINDOW_LABELS:
        entry = usage.get(key)
        if not isinstance(entry, dict):
            return None
        status = entry.get("status")
        if status not in ("ok", "rate-limited"):
            return None
        percent = entry.get("percent")
        if isinstance(percent, bool) or not isinstance(percent, (int, float)):
            return None
        percent = float(percent)
        if not math.isfinite(percent):
            return None
        percent = max(0.0, min(100.0, percent))
        if percent == int(percent):
            percent = int(percent)
        else:
            percent = round(percent, 2)
        resets_at = entry.get("resetsAt", "")
        if not isinstance(resets_at, str):
            return None
        if resets_at != "" and not parse_reset(resets_at):
            return None
        limits.append(
            {
                "id": key,
                "label": label,
                "percent": percent,
                "status": status,
                "resetsAt": resets_at,
            }
        )
    return {"limits": limits}


def choose_budget(payload):
    if not isinstance(payload, list):
        return None

    usable = []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        limit = entry.get("limitDollars")
        spent = entry.get("spentDollars")
        if isinstance(limit, bool) or not isinstance(limit, (int, float)):
            continue
        if isinstance(spent, bool) or not isinstance(spent, (int, float)):
            continue
        if not math.isfinite(float(limit)) or limit < 0:
            continue
        if not math.isfinite(float(spent)) or spent < 0:
            continue
        usable.append(entry)
    if not usable:
        return None

    # One workspace-wide allowance speaks for the whole bill; a per-model or
    # per-vendor policy is only shown when it is all there is.
    def rank(entry):
        return (
            0 if entry.get("scope") == "combined" else 1,
            0 if entry.get("coverage") == "all" else 1,
            0 if entry.get("shared") is True else 1,
        )

    chosen = sorted(usable, key=rank)[0]
    limit = float(chosen["limitDollars"])
    spent = float(chosen["spentDollars"])
    resets_at = chosen.get("resetsAt")
    if not isinstance(resets_at, str):
        resets_at = ""
    return {
        "limit": limit,
        "spent": spent,
        "remaining": max(0.0, limit - spent),
        "resetsAt": cap_label(resets_at, META_FIELD_CAP),
        "scope": cap_label(chosen.get("scope"), META_FIELD_CAP),
        "per": cap_label(chosen.get("per"), META_FIELD_CAP),
        "coverage": cap_label(chosen.get("coverage"), META_FIELD_CAP),
        "models": [],
    }


def normalize_activity_budget(payload):
    if not isinstance(payload, dict):
        return None
    workspace = payload.get("workspace")
    if not isinstance(workspace, dict):
        return None
    limit = as_number(workspace.get("limitDollars"))
    spent = as_number(workspace.get("spentDollars"))
    if limit is None or spent is None:
        return None
    return {
        "limit": limit,
        "spent": spent,
        "remaining": max(0.0, limit - spent),
        "resetsAt": next_month_start_iso(),
        "scope": "workspace",
        "per": "",
        "coverage": "all",
        "models": [],
    }


def collect_budget(tokens, deadline=None):
    if not tokens:
        return None, ""
    if deadline is None:
        deadline = time.monotonic() + GLOBAL_TIMEOUT
    if remaining_time(deadline) <= 0:
        return None, DEADLINE_ERROR

    saw_valid_response = False

    payload = console_request(tokens, CONSOLE_BUDGET_URL, JSON_CAP, GO_TIMEOUT, True, deadline)
    if isinstance(payload, dict):
        saw_valid_response = True
        budget = normalize_activity_budget(payload)
        if budget is not None:
            return budget, ""

    if remaining_time(deadline) <= 0:
        return None, DEADLINE_ERROR

    # The older policy list carries resetsAt itself and answers when the
    # activity endpoint cannot.
    payload = console_request(tokens, BUDGET_URL, JSON_CAP, GO_TIMEOUT, True, deadline)
    if isinstance(payload, list):
        saw_valid_response = True
        budget = choose_budget(payload)
        if budget is not None:
            return budget, ""

    if remaining_time(deadline) <= 0:
        return None, DEADLINE_ERROR
    if saw_valid_response:
        # A valid answer with no budget: there is simply none set.
        return None, ""
    return None, "Budget unavailable"


def collect_go(tokens, deadline=None):
    if not tokens:
        return None, "No OpenCode Go key"
    if deadline is None:
        deadline = time.monotonic() + GLOBAL_TIMEOUT

    for token in tokens:
        if remaining_time(deadline) <= 0:
            return None, DEADLINE_ERROR
        try:
            usage = fetch_go(token, deadline)
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                # A stale source: let the next candidate answer once.
                continue
            return None, "Go limits unavailable"
        except Exception:
            if remaining_time(deadline) <= 0:
                return None, DEADLINE_ERROR
            return None, "Go limits unavailable"
        if usage is None:
            return None, "Go limits unavailable"
        return usage, ""
    if remaining_time(deadline) <= 0:
        return None, DEADLINE_ERROR
    return None, "Go limits unavailable"


def main():
    deadline = time.monotonic() + GLOBAL_TIMEOUT
    install_signal_handlers()

    # Snapshot local data before any risky network. The DB read is bounded and
    # gives the panel something real even if DNS or a stage stalls entirely.
    snapshot_deadline = min(deadline, time.monotonic() + 5.0)
    local_snapshot = None
    left = remaining_time(snapshot_deadline)
    if left > 0:
        try:
            local_snapshot = run_bounded(
                lambda: from_database(snapshot_deadline),
                left,
            )
        except Exception:
            local_snapshot = None

    tokens = credential_tokens(deadline)

    # Go limits first: the Console month and budget can each spend many
    # seconds, and must not starve them out of the shared deadline.
    go, go_error = collect_go(tokens, deadline)

    # The Console's own month is authoritative; the local files only stand in
    # when it cannot be reached at all. OPENCODE_EXPENSE_SOURCE=local is a
    # testing hook that skips the Console month.
    force_local = os.environ.get("OPENCODE_EXPENSE_SOURCE", "").strip().lower() == "local"
    collected = None
    if not force_local and remaining_time(deadline) > 0:
        collected = collect_console_month(tokens, deadline)
    source = "console" if collected is not None else "local"

    if collected is None:
        if month_has_data(local_snapshot):
            collected = local_snapshot
        else:
            if remaining_time(deadline) > 0:
                collected = from_stats(deadline)
            if collected is None:
                collected = local_snapshot
                if collected is None and remaining_time(deadline) > 0:
                    try:
                        collected = run_bounded(
                            lambda: from_database(deadline),
                            remaining_time(deadline),
                        )
                    except Exception:
                        collected = None

    models_error = ""
    if collected is not None:
        models_error = collected.get("modelsError", "")
    elif remaining_time(deadline) <= 0:
        models_error = DEADLINE_ERROR

    ok = collected is not None
    models_total = 0
    if collected is None:
        month = empty_month(month_label())
        models = []
    else:
        month = collected["month"]
        models = collected["models"]
        models_total = collected.get("modelsTotal", 0)

    budget, budget_error = collect_budget(tokens, deadline)

    payload = {
        "ok": ok,
        "updatedAt": int(time.time() * 1000),
        "source": source,
        "month": month,
        "models": models,
        "modelsError": models_error,
        "budget": budget,
        "budgetError": budget_error,
        "go": go,
        "goError": go_error,
    }
    if models_total > 0:
        payload["modelsTotal"] = models_total
    emit_text(bounded_report(payload))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Last resort: the required shape with an honest failure flag.
        try:
            emit(
                {
                    "ok": False,
                    "updatedAt": int(time.time() * 1000),
                    "source": "local",
                    "month": empty_month(month_label()),
                    "models": [],
                    "modelsError": "",
                    "budget": None,
                    "budgetError": "",
                    "go": None,
                    "goError": "Go limits unavailable",
                }
            )
        except Exception:
            pass
    finally:
        # Close the pipe after the JSON is flushed so StdioCollector sees EOF
        # even if an abandoned daemon worker keeps the process alive.
        try:
            sys.stdout.flush()
        except Exception:
            pass
        try:
            os.close(1)
        except Exception:
            pass
        try:
            sys.stdout = open(os.devnull, "w")
        except Exception:
            pass
