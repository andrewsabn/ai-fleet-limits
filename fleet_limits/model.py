import json
import math
import re
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

HOUR = 3600
IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}\Z")
DEFAULT_SIGNALS = ({"hours": 36, "leftover": 15}, {"hours": 24, "leftover": 10})
EFFORTS = ("low", "medium", "high", "xhigh")


def timestamp(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if value.utcoffset() is None:
            raise ValueError("timestamp requires a timezone")
        value = value.timestamp()
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("invalid timestamp")
    datetime.fromtimestamp(value, timezone.utc)
    return float(value)


def utc(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def number(value):
    if isinstance(value, bool):
        raise ValueError("invalid number")
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("invalid number")
    return value


def identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError("invalid identifier")
    return value


def window_name(value):
    aliases = {"weekly": "7d", "five_hour": "5h", "seven_day": "7d"}
    return identifier(aliases.get(value, value))


@dataclass(frozen=True)
class Window:
    remaining: float
    resets_at: float | None = None

    def __post_init__(self):
        value = number(self.remaining)
        if not 0 <= value <= 100:
            raise ValueError("remaining percentage is outside 0–100")
        object.__setattr__(self, "remaining", value)
        if self.resets_at is not None:
            object.__setattr__(self, "resets_at", timestamp(self.resets_at))


def window_rules(config, provider, window):
    overrides = config["providers"].get(provider, {}).get("windows", {})
    return {**config["windows"].get(window, {}), **overrides.get(window, {})}


def load_config(path):
    with open(path, encoding="utf-8") as handle:
        config = json.load(handle)
    thresholds = config["thresholds"]
    for field in ("target_min", "target_max", "floor", "reset_jump", "alert_leftover"):
        thresholds[field] = number(thresholds[field])
        if not 0 <= thresholds[field] <= 100:
            raise ValueError("percentage threshold is outside 0–100")
    if thresholds["target_min"] > thresholds["target_max"]:
        raise ValueError("target bounds are reversed")
    for field in ("pace_hours", "pace_min_hours", "max_age_hours", "alert_hours"):
        thresholds[field] = number(thresholds[field])
        if thresholds[field] <= 0:
            raise ValueError("hour thresholds must be positive")
    if thresholds["pace_min_hours"] > thresholds["pace_hours"]:
        raise ValueError("minimum pace interval exceeds the lookback")
    signals = thresholds.setdefault("signals", [dict(tier) for tier in DEFAULT_SIGNALS])
    if not isinstance(signals, list):
        raise ValueError("signals must be a list")
    for tier in signals:
        tier["hours"], tier["leftover"] = number(tier["hours"]), number(tier["leftover"])
        if tier["hours"] <= 0 or not 0 <= tier["leftover"] <= 100:
            raise ValueError("signal tier requires positive hours and a 0–100 leftover")
    for field in ("base", "rank_penalty", "headroom", "conserve_penalty"):
        config["weights"][field] = number(config["weights"][field])
        if config["weights"][field] < 0:
            raise ValueError("weights must be nonnegative")
    for provider, settings in config["providers"].items():
        identifier(provider)
        identifier(settings["adapter"])
        if type(settings.get("enabled", True)) is not bool:
            raise ValueError("provider enabled must be boolean")
    for worker, settings in config.get("workers", {}).items():
        identifier(worker)
        if settings["provider"] not in config["providers"] or type(settings.get("enabled", True)) is not bool:
            raise ValueError("worker requires a configured provider and a boolean enabled flag")
    roles = config.setdefault("roles", {})
    known = set(config["providers"]) | set(config.get("workers", {}))
    for role, settings in roles.items():
        identifier(role)
        if role in known:
            raise ValueError("role names must differ from provider and worker names")
        if settings.get("effort") not in EFFORTS:
            raise ValueError("role effort must be low, medium, high or xhigh")
        if settings.get("controller") not in roles or settings["controller"] == role:
            raise ValueError("role controller must be another configured role")
        workers = settings.get("workers", [])
        if not isinstance(workers, list) or not set(workers) <= known:
            raise ValueError("role workers must be configured workers or providers")
    overrides = [config["windows"]]
    overrides.extend(p.get("windows", {}) for p in config["providers"].values())
    for settings in overrides:
        for window, rules in settings.items():
            if window_name(window) != window:
                raise ValueError("use canonical window names in configuration")
            if "period_hours" in rules:
                rules["period_hours"] = number(rules["period_hours"])
                if rules["period_hours"] <= 0:
                    raise ValueError("window period must be positive")
            if any(type(rules[key]) is not bool for key in ("weekly", "rolling", "trust_hint") if key in rules):
                raise ValueError("window flags must be boolean")
    return config


class Store:
    def __init__(self, path):
        self.conn = sqlite3.connect(path)
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS snapshots (
                provider TEXT NOT NULL,
                observed_at REAL NOT NULL,
                windows TEXT NOT NULL,
                blocked INTEGER NOT NULL,
                source TEXT NOT NULL,
                PRIMARY KEY (provider, observed_at)
            );
            CREATE TABLE IF NOT EXISTS waste_notices (
                provider TEXT NOT NULL,
                window TEXT NOT NULL,
                detected_at REAL NOT NULL,
                PRIMARY KEY (provider, window, detected_at)
            );
        """)

    def close(self):
        self.conn.close()

    def record(self, samples, config):
        rows = []
        for sample in samples:
            provider = identifier(sample["provider"])
            if provider not in config["providers"]:
                raise ValueError("snapshot provider is not configured")
            observed_at = timestamp(sample["observed_at"])
            blocked = sample.get("blocked", False)
            if type(blocked) is not bool:
                raise ValueError("blocked must be boolean")
            windows = {}
            for name, value in sample["windows"].items():
                name = window_name(name)
                if name in windows:
                    raise ValueError("duplicate window")
                windows[name] = asdict(value if isinstance(value, Window) else Window(**value))
            if not windows and not blocked:
                raise ValueError("snapshot has no quota windows")
            rows.append((provider, observed_at, json.dumps(windows), blocked,
                         identifier(sample.get("source", "manual"))))
        with self.conn:
            cursor = self.conn.executemany("INSERT OR IGNORE INTO snapshots VALUES (?, ?, ?, ?, ?)", rows)
            return cursor.rowcount

    def history(self, now):
        result = {}
        for provider, observed_at, windows, blocked, source in self.conn.execute(
            "SELECT * FROM snapshots WHERE observed_at <= ? ORDER BY provider, observed_at", (now,)
        ):
            result.setdefault(provider, []).append({
                "observed_at": observed_at,
                "windows": {name: Window(**value) for name, value in json.loads(windows).items()},
                "blocked": bool(blocked),
                "source": source,
            })
        return result

    def new_waste(self, events):
        new = []
        with self.conn:
            for event in events:
                key = (event["provider"], event["window"], event["detected_at"])
                cursor = self.conn.execute("INSERT OR IGNORE INTO waste_notices VALUES (?, ?, ?)", key)
                if cursor.rowcount:
                    new.append(event)
        return new
