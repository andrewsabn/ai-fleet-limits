from .model import HOUR, number, window_rules


def window_history(snapshots, window):
    return [(snapshot["observed_at"], snapshot["windows"][window])
            for snapshot in snapshots if window in snapshot["windows"]]


def cycle(points, rules, jump_threshold):
    resets = []
    start = 0
    for index in range(1, len(points)):
        previous_at, previous = points[index - 1]
        observed_at, current = points[index]
        old, new = previous.resets_at, current.resets_at
        jump = current.remaining - previous.remaining > jump_threshold
        passed = (rules.get("trust_hint", True) and not rules.get("rolling", False)
                  and old is not None and new is not None
                  and previous_at < old <= observed_at < new)
        if jump or passed:
            resets.append({
                "reset_at": old if passed else observed_at,
                "detected_at": observed_at,
                "wasted": previous.remaining,
                "reason": "jump+passed" if jump and passed else ("jump" if jump else "passed"),
            })
            start = index
    return resets, points[start:]


def wasted(store, config, now, days=14, all_windows=False):
    earliest = now - days * 24 * HOUR
    result = []
    for provider, snapshots in store.history(now).items():
        for name in sorted({name for s in snapshots for name in s["windows"]}):
            rules = window_rules(config, provider, name)
            if all_windows or rules.get("weekly", False):
                points = window_history(snapshots, name)
                resets, _ = cycle(points, rules, config["thresholds"]["reset_jump"])
                result.extend(dict(event, provider=provider, window=name)
                              for event in resets if earliest <= event["reset_at"])
    return sorted(result, key=lambda event: (event["reset_at"], event["provider"], event["window"]))


def pace_for(points, thresholds, now):
    cutoff = now - thresholds["pace_hours"] * HOUR
    recent = [(at, window) for at, window in points if at >= cutoff]
    if len(recent) < 2:
        return None
    first_at, first = recent[0]
    last_at, last = recent[-1]
    hours = (last_at - first_at) / HOUR
    if hours < thresholds["pace_min_hours"]:
        return None
    return max(0, (first.remaining - last.remaining) / hours)


def deadline_for(window, rules, resets):
    if rules.get("trust_hint", True) and window.resets_at is not None:
        return window.resets_at, "provider"
    if resets and rules.get("period_hours") and not rules.get("rolling", False):
        return resets[-1]["reset_at"] + rules["period_hours"] * HOUR, "history"
    return None, None


def make_plan(history, config, now):
    thresholds = config["thresholds"]
    target_min, target_max = thresholds["target_min"], thresholds["target_max"]
    target = (target_min + target_max) / 2
    result = []
    for provider, settings in config["providers"].items():
        snapshots = history.get(provider)
        if not snapshots:
            result.append({"provider": provider, "window": None,
                           "advice": "unknown" if settings.get("enabled", True) else "disabled"})
            continue
        current = snapshots[-1]
        fresh = now - current["observed_at"] <= thresholds["max_age_hours"] * HOUR
        short_blocked = any(
            not window_rules(config, provider, name).get("weekly", False)
            and window.remaining <= thresholds["floor"]
            for name, window in current["windows"].items()
        )
        rows = []
        for name, window in sorted(current["windows"].items()):
            rules = window_rules(config, provider, name)
            weekly = rules.get("weekly", False)
            points = window_history(snapshots, name)
            resets, period = cycle(points, rules, thresholds["reset_jump"])
            deadline, source = deadline_for(window, rules, resets)
            hours = None if deadline is None else (deadline - now) / HOUR
            pace = pace_for(period, thresholds, now) if fresh else None
            needed = forecast = None
            if weekly and hours is not None and hours > 0 and fresh:
                needed = max(0, (window.remaining - target) / hours)
                if pace is not None:
                    forecast = round(window.remaining - pace * hours, 8)
            rows.append({
                "provider": provider, "window": name, "weekly": weekly,
                "remaining": window.remaining, "deadline": deadline, "deadline_source": source,
                "hours": hours, "pace": pace, "needed": needed, "forecast": forecast,
                "source": current["source"],
            })
        if not settings.get("enabled", True):
            override = "disabled"
        elif not fresh:
            override = "stale"
        elif current["blocked"] or short_blocked or any(
            row["remaining"] == 0 or (row["hours"] is not None and row["hours"] <= 0)
            for row in rows
        ):
            override = "wait"
        else:
            override = None
        for row in rows:
            forecast = row["forecast"]
            if override:
                advice = override
            elif not row["weekly"]:
                advice = "available"
            elif forecast is None:
                advice = "unknown"
            elif forecast < target_min:
                advice = "conserve"
            elif forecast <= target_max:
                advice = "on-target"
            else:
                advice = "spend"
            result.append(dict(row, advice=advice))
        if not rows:
            result.append({"provider": provider, "window": None, "advice": override or "unknown"})
    return result


def plan(store, config, now):
    return make_plan(store.history(now), config, now)


def alerts(store, config, now):
    result = []
    thresholds = config["thresholds"]
    for row in plan(store, config, now):
        if not row.get("weekly") or row["advice"] in {"disabled", "stale"}:
            continue
        hours = row["hours"]
        if hours is None or hours <= 0:
            continue
        balance = row["remaining"] if row["forecast"] is None else row["forecast"]
        if hours <= thresholds["alert_hours"]:
            if balance > thresholds["alert_leftover"]:
                result.append(("expiry", dict(row, alert_balance=balance)))
        elif any(hours <= tier["hours"] and balance > tier["leftover"] for tier in thresholds["signals"]):
            result.append(("signal", dict(row, alert_balance=balance)))
    events = [e for e in wasted(store, config, now)
              if config["providers"].get(e["provider"], {}).get("enabled", False)]
    result.extend(("wasted", event) for event in store.new_waste(events))
    return result


def expand(config, candidates):
    roles = config.get("roles", {})
    return [worker for name in candidates
            for worker in (roles[name].get("workers", []) if name in roles else [name])]


def pick(store, config, now, candidates, cost):
    cost = number(cost)
    if not 0 <= cost <= 100:
        raise ValueError("estimated cost is outside 0–100")
    rows = plan(store, config, now)
    weights = config["weights"]
    floor = config["thresholds"]["floor"]
    ranked = []
    for rank, name in enumerate(dict.fromkeys(expand(config, candidates))):
        worker = config.get("workers", {}).get(name, {"provider": name})
        if not worker.get("enabled", True):
            continue
        windows = [row for row in rows if row["provider"] == worker["provider"] and row["window"]]
        if not windows or any(
            row["advice"] in {"disabled", "stale", "wait"} or row["remaining"] - cost <= floor
            for row in windows
        ):
            continue
        weekly = [row for row in windows if row["weekly"]]
        room = min(row["remaining"] if row["forecast"] is None else row["forecast"]
                   for row in weekly or windows)
        score = weights["base"] - weights["rank_penalty"] * rank + weights["headroom"] * room
        if any(row["advice"] == "conserve" for row in weekly):
            score -= weights["conserve_penalty"]
        ranked.append((name, score))
    return sorted(ranked, key=lambda item: item[1], reverse=True)
