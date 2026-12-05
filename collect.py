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
import sqlite3
import subprocess
import sys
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
READ_CHUNK = 65536
MAX_MODELS = 200
MAX_CSV_ROWS = 50000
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
    if parsed.scheme != "https":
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


def read_capped(response, cap, deadline):
    """Read a response in chunks, never past the byte cap or the deadline."""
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


def socket_timeout(total_timeout):
    """No single read may block far past the overall deadline."""
    return min(2.0, max(0.1, float(total_timeout)))


def kill_process(process):
    try:
        process.kill()
    except Exception:
        pass
    try:
        process.wait(timeout=3)
    except Exception:
        pass


def run_capped(command, timeout, cap):
    """Run a command with capped stdout and a hard deadline.

    Returns the captured bytes, or None on timeout, overflow, or failure.
    stderr is discarded because no caller reads it.
    """
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return None

    deadline = time.monotonic() + timeout
    selector = selectors.DefaultSelector()
    chunks = []
    total = 0
    failed = False
    try:
        selector.register(process.stdout, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                failed = True
                break
            if not selector.select(remaining):
                failed = True
                break
            chunk = os.read(process.stdout.fileno(), READ_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > cap:
                failed = True
                break
            chunks.append(chunk)
    except Exception:
        failed = True
    finally:
        selector.close()

    if failed:
        kill_process(process)
        return None

    try:
        process.wait(timeout=max(0.1, deadline - time.monotonic()))
    except Exception:
        kill_process(process)
        return None
    if process.returncode != 0:
        return None
    return b"".join(chunks)


def month_start_ms():
    start = datetime.combine(date.today().replace(day=1), dtime.min)
    return int(start.astimezone().timestamp() * 1000)


def month_label():
    today = date.today()
    return "%s %d" % (calendar.month_name[today.month], today.year)


def emit(payload):
    sys.stdout.write(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n")
    sys.stdout.flush()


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


def normalize_model(entry):
    if not isinstance(entry, dict):
        return None
    model = entry.get("model")
    if not isinstance(model, dict):
        model = {}

    model_id = model.get("id")
    model_id = model_id.strip() if isinstance(model_id, str) else ""
    provider = model.get("providerID")
    provider = provider.strip() if isinstance(provider, str) else ""
    variant = model.get("variant")
    variant = variant.strip() if isinstance(variant, str) and variant.strip() else "default"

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
    data = raw
    if isinstance(raw, str):
        text = raw.strip()
        try:
            data = json.loads(text)
        except Exception:
            data = text

    if isinstance(data, dict):
        model_id = data.get("id")
        model_id = model_id.strip() if isinstance(model_id, str) else ""
        provider = data.get("providerID")
        if not isinstance(provider, str):
            provider = data.get("provider")
        provider = provider.strip() if isinstance(provider, str) else ""
        variant = data.get("variant")
        variant = variant.strip() if isinstance(variant, str) and variant.strip() else "default"
        return model_id if model_id else "unknown", provider, variant

    if isinstance(data, str) and data.strip():
        return data.strip(), "", "default"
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

    models = []
    raw_models = payload.get("models")
    if isinstance(raw_models, list):
        for entry in raw_models:
            if len(models) >= MAX_MODELS:
                break
            normalized = normalize_model(entry)
            if normalized is not None:
                models.append(normalized)

    requests = as_count(payload.get("steps"))
    if requests is None:
        requests = sum(item["requests"] for item in models)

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
        "models": sort_models(models),
    }
    if isinstance(raw_models, list) and len(raw_models) > len(models):
        collected["modelsTotal"] = len(raw_models)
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


def console_request(tokens, url, cap, timeout, as_json):
    """GET a Console endpoint with the first key that answers.

    A stale key gets the next one; any other failure stops. The request has a
    hard wall-clock deadline and a strict byte cap, so a slow or misbehaving
    endpoint cannot hold the collector or exhaust memory.
    """
    if not allowed_url(url):
        return None
    for token in tokens:
        deadline = time.monotonic() + timeout
        request = urllib.request.Request(
            url,
            headers={
                "Authorization": "Bearer " + token,
                "User-Agent": "omarchy-opencode-expense/1.0",
                "Accept": "application/json" if as_json else "text/csv, text/plain, */*",
            },
        )
        try:
            with OPENER.open(request, timeout=socket_timeout(timeout)) as response:
                body = read_capped(response, cap, deadline)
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

    as_of = payload.get("asOf") if isinstance(payload.get("asOf"), str) else ""
    starts_at = payload.get("startsAt") if isinstance(payload.get("startsAt"), str) else ""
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


def aggregate_console_csv(text, start_day):
    if not isinstance(text, str) or text.strip() == "":
        return None

    reader = csv.DictReader(io.StringIO(text))
    required = {
        "day", "provider", "model", "requests", "input_tokens", "output_tokens",
        "cache_read_tokens", "cache_write_5m_tokens", "cache_write_1h_tokens", "cost_usd",
    }
    if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
        return None

    groups = {}
    other = None
    all_keys = set()
    row_count = 0
    totals = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}
    for row in reader:
        row_count += 1
        if row_count > MAX_CSV_ROWS:
            break

        day = row.get("day") or ""
        if day < start_day:
            continue

        provider = row.get("provider") or ""
        model = row.get("model") or "unknown"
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

        key = (provider, model)
        all_keys.add(key)
        group = groups.get(key)
        if group is None:
            # Past the cap, fold the tail into one group so the totals stay
            # exact without materializing every model.
            if len(groups) >= MAX_MODELS - 1:
                group = other
                if group is None:
                    group = {
                        "id": "Other models",
                        "provider": "",
                        "variant": "",
                        "steps": 0,
                        "requests": 0,
                        "cost": 0.0,
                        "tokens": token_dict(0, 0, 0, 0, 0),
                    }
                    other = group
            else:
                group = {
                    "id": model,
                    "provider": provider,
                    "variant": "",
                    "steps": 0,
                    "requests": 0,
                    "cost": 0.0,
                    "tokens": token_dict(0, 0, 0, 0, 0),
                }
                groups[key] = group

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
        totals["input"] += counts[0]
        totals["output"] += counts[1]
        totals["cacheRead"] += counts[2]
        totals["cacheWrite"] += counts[3]

    models = list(groups.values())
    if other is not None:
        models.append(other)
    return sort_models(models), totals, len(all_keys)


def collect_console_month(tokens):
    if not tokens:
        return None

    payload = console_request(tokens, CONSOLE_USAGE_URL, JSON_CAP, GO_TIMEOUT, True)
    normalized = normalize_console_usage(payload)
    if normalized is None:
        return None
    month, start_day = normalized

    models = []
    models_total = 0
    models_error = ""
    text = console_request(tokens, CONSOLE_EXPORT_URL, CSV_CAP, CSV_TIMEOUT, False)
    aggregated = aggregate_console_csv(text, start_day) if text else None
    if aggregated is None:
        models_error = "Model breakdown unavailable"
    else:
        models, totals, models_total = aggregated
        month["tokens"]["input"] = totals["input"]
        month["tokens"]["output"] = totals["output"]
        month["tokens"]["reasoning"] = 0
        month["tokens"]["cacheRead"] = totals["cacheRead"]
        month["tokens"]["cacheWrite"] = totals["cacheWrite"]
        if month["tokens"]["total"] <= 0:
            month["tokens"]["total"] = (totals["input"] + totals["output"]
                                        + totals["cacheRead"] + totals["cacheWrite"])

    collected = {"month": month, "models": models, "modelsError": models_error}
    if models_total > len(models):
        collected["modelsTotal"] = models_total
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


def from_stats():
    days = str(date.today().day)
    for binary in candidate_binaries():
        output = run_capped(
            [binary, "stats", "--json", "--days", days],
            STATS_TIMEOUT,
            STATS_CAP,
        )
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


def open_database():
    path = database_path()
    if not os.path.isfile(path):
        return None
    try:
        con = sqlite3.connect("file:" + path + "?mode=ro", uri=True, timeout=3)
        con.execute("PRAGMA query_only = ON")
        return con
    except Exception:
        return None


def models_from_database(con, table, start):
    if "model" not in {row[1] for row in con.execute("PRAGMA table_info(%s)" % table)}:
        return [], None
    try:
        rows = con.execute(
            "SELECT model, COALESCE(SUM(cost), 0),"
            " COALESCE(SUM(tokens_input), 0), COALESCE(SUM(tokens_output), 0),"
            " COALESCE(SUM(tokens_reasoning), 0), COALESCE(SUM(tokens_cache_read), 0),"
            " COALESCE(SUM(tokens_cache_write), 0), COUNT(*)"
            " FROM %s WHERE time_created >= ? GROUP BY model"
            " ORDER BY SUM(cost) DESC LIMIT ?" % table,
            (start, MAX_MODELS),
        ).fetchall()
    except Exception:
        return [], None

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

    models = sort_models(list(groups.values()))
    models_total = None
    if len(rows) >= MAX_MODELS:
        try:
            models_total = int(con.execute(
                "SELECT COUNT(DISTINCT model) FROM %s WHERE time_created >= ?" % table,
                (start,),
            ).fetchone()[0])
        except Exception:
            models_total = None
    return models, models_total


def from_database():
    start = month_start_ms()
    con = open_database()
    if con is None:
        return None
    try:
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
            try:
                columns = {row[1] for row in con.execute("PRAGMA table_info(%s)" % table)}
            except Exception:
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
                continue
            if not row:
                continue
            if int(row[0]) == 0:
                # An empty newer table must not hide rows in the older one.
                continue
            cost = float(row[1] or 0)
            counts = [int(value or 0) for value in row[2:7]]
            model_rows, models_total = models_from_database(con, table, start)
            collected = {
                "month": {
                    "label": month_label(),
                    "cost": cost,
                    "requests": sum(item["requests"] for item in model_rows),
                    "asOf": utc_now_iso(),
                    "tokens": token_dict(*counts),
                },
                "models": model_rows,
            }
            if models_total is not None and models_total > len(model_rows):
                collected["modelsTotal"] = models_total
            return collected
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


def credential_tokens():
    tokens = []

    for name in ("OPENCODE_API_KEY", "OPENCODE_GO_API_KEY"):
        value = os.environ.get(name, "").strip()
        if value:
            tokens.append(value)

    # The credential table carries the key new sessions actually use; an old
    # inactive key in auth.json may still be there and answer 401.
    con = open_database()
    if con is not None:
        try:
            row = con.execute(
                "SELECT value FROM credential"
                " WHERE integration_id = 'opencode' AND active = 1"
                " ORDER BY time_updated DESC LIMIT 1"
            ).fetchone()
            if row and row[0]:
                try:
                    token = json_key(json.loads(row[0]))
                except Exception:
                    token = None
                if token:
                    tokens.append(token)
        except Exception:
            pass
        finally:
            try:
                con.close()
            except Exception:
                pass

    auth_path = os.path.expanduser("~/.local/share/opencode/auth.json")
    try:
        with open(auth_path, "r", encoding="utf-8") as handle:
            auth = json.load(handle)
        entry = auth.get("opencode")
        if isinstance(entry, dict):
            for name in ("key", "access"):
                value = entry.get(name)
                if isinstance(value, str) and value.strip():
                    tokens.append(value.strip())
                    break
    except Exception:
        pass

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


def fetch_go(token):
    if not allowed_url(GO_URL):
        return None
    deadline = time.monotonic() + GO_TIMEOUT
    request = urllib.request.Request(
        GO_URL,
        headers={
            "Authorization": "Bearer " + token,
            "User-Agent": "omarchy-opencode-expense/1.0",
            "Accept": "application/json",
        },
    )
    with OPENER.open(request, timeout=socket_timeout(GO_TIMEOUT)) as response:
        body = read_capped(response, GO_CAP, deadline)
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
    models = chosen.get("models")
    if not isinstance(models, list):
        models = []

    return {
        "limit": limit,
        "spent": spent,
        "remaining": max(0.0, limit - spent),
        "resetsAt": resets_at,
        "scope": chosen.get("scope") if isinstance(chosen.get("scope"), str) else "",
        "per": chosen.get("per") if isinstance(chosen.get("per"), str) else "",
        "coverage": chosen.get("coverage") if isinstance(chosen.get("coverage"), str) else "",
        "models": models,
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


def collect_budget(tokens):
    if not tokens:
        return None, ""

    saw_valid_response = False

    payload = console_request(tokens, CONSOLE_BUDGET_URL, JSON_CAP, GO_TIMEOUT, True)
    if isinstance(payload, dict):
        saw_valid_response = True
        budget = normalize_activity_budget(payload)
        if budget is not None:
            return budget, ""

    # The older policy list carries resetsAt itself and answers when the
    # activity endpoint cannot.
    payload = console_request(tokens, BUDGET_URL, JSON_CAP, GO_TIMEOUT, True)
    if isinstance(payload, list):
        saw_valid_response = True
        budget = choose_budget(payload)
        if budget is not None:
            return budget, ""

    if saw_valid_response:
        # A valid answer with no budget: there is simply none set.
        return None, ""
    return None, "Budget unavailable"


def collect_go(tokens):
    if not tokens:
        return None, "No OpenCode Go key"

    for token in tokens:
        try:
            usage = fetch_go(token)
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                # A stale source: let the next candidate answer once.
                continue
            return None, "Go limits unavailable"
        except Exception:
            return None, "Go limits unavailable"
        if usage is None:
            return None, "Go limits unavailable"
        return usage, ""

    return None, "Go limits unavailable"


def main():
    tokens = credential_tokens()

    # The Console's own month is authoritative; the local files only stand in
    # when it cannot be reached at all. OPENCODE_EXPENSE_SOURCE=local is a
    # testing hook that skips the Console month.
    force_local = os.environ.get("OPENCODE_EXPENSE_SOURCE", "").strip().lower() == "local"
    collected = None if force_local else collect_console_month(tokens)
    source = "console"
    models_error = ""
    if collected is not None:
        models_error = collected.get("modelsError", "")
    else:
        source = "local"
        collected = from_stats()
        if collected is None:
            collected = from_database()

    ok = collected is not None
    models_total = 0
    if collected is None:
        month = empty_month(month_label())
        models = []
    else:
        month = collected["month"]
        models = collected["models"]
        models_total = collected.get("modelsTotal", 0)

    budget, budget_error = collect_budget(tokens)
    go, go_error = collect_go(tokens)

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
    if models_total > len(models):
        payload["modelsTotal"] = models_total
    emit(payload)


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
            sys.exit(0)
