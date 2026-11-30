import argparse
import json
import sqlite3
import sys
import time
from contextlib import closing, nullcontext

from . import adapters
from .model import Store, load_config, timestamp, utc
from .policy import alerts, pick, plan, wasted

WORDS = {
    "en": {
        "available": "available", "conserve": "conserve", "disabled": "disabled", "on-target": "on target",
        "spend": "spend", "stale": "stale reading", "unknown": "insufficient data", "wait": "wait for window",
        "remaining": "remaining", "deadline": "deadline", "history": "history", "provider": "reported",
        "actual": "actual", "needed": "needed", "forecast": "forecast", "reading_source": "source",
        "expiry": "ALERT", "wasted": "WASTED", "hours": "h", "recorded": "Snapshots added",
        "empty": "No results", "error": "Invalid input or local operation failed",
        "source_error": "Quota source unavailable", "score": "score",
        "jump": "jump", "passed": "deadline passed", "jump+passed": "jump and deadline passed",
        "signal": "SIGNAL", "start": "start loading", "effort": "effort", "controller": "controller",
    },
    "ru": {
        "available": "доступно", "conserve": "беречь", "disabled": "выключен", "on-target": "норма",
        "spend": "тратить", "stale": "устаревший замер", "unknown": "мало данных", "wait": "ждать окна",
        "remaining": "остаток", "deadline": "сброс", "history": "история", "provider": "показание",
        "actual": "факт", "needed": "нужно", "forecast": "прогноз", "reading_source": "источник",
        "expiry": "ТРЕВОГА", "wasted": "СГОРЕЛО", "hours": "ч", "recorded": "Добавлено замеров",
        "empty": "Нет результатов", "error": "Проверьте входные данные и доступ к локальным файлам",
        "source_error": "Источник замера недоступен", "score": "оценка",
        "jump": "скачок", "passed": "срок прошёл", "jump+passed": "скачок и проход срока",
        "signal": "СИГНАЛ", "start": "начать загрузку", "effort": "уровень", "controller": "контролёр",
    },
}


def format_plan(row, words):
    prefix = row["provider"]
    advice = words[row["advice"]]
    if not row["window"]:
        return f"{prefix} | {advice}"
    prefix += f' {row["window"]} {words["remaining"]}={row["remaining"]:.1f}%'
    if row["deadline"] is not None:
        prefix += f' {words["deadline"]}={utc(row["deadline"])} ({words[row["deadline_source"]]})'
    for field in ("actual", "needed", "forecast"):
        value = row["pace" if field == "actual" else field]
        if value is not None:
            unit = "%" if field == "forecast" else f'pp/{words["hours"]}' if words is WORDS["en"] else " п. п./ч"
            prefix += f" {words[field]}={value:.2f}{unit}"
    return f'{prefix} {words["reading_source"]}={row["source"]} | {advice}'


def format_waste(event, words):
    return (f'{utc(event["reset_at"])} {event["provider"]} {event["window"]} '
            f'{words["wasted"].lower()} {event["wasted"]:.1f}% ({words[event["reason"]]})')


def format_alert(kind, row, words):
    if kind == "wasted":
        return f'{words[kind]} | {format_waste(row, words)}'
    line = (f'{words[kind]} | {row["provider"]} {row["window"]} '
            f'{words["forecast"]}={row["alert_balance"]:.1f}% '
            f'{words["deadline"]}={utc(row["deadline"])} ({row["hours"]:.1f} {words["hours"]})')
    return f'{line} | {words["start"]}' if kind == "signal" else line


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m fleet_limits")
    parser.add_argument("--config", default="fleet.json")
    parser.add_argument("--db", default="fleet.sqlite3")
    parser.add_argument("--at", help="UTC or offset-aware ISO timestamp for replay")
    parser.add_argument("--lang", choices=WORDS, default="en")
    parser.add_argument("--cost", type=float, default=0, help="estimated task cost in percentage points")
    parser.add_argument("--all-windows", action="store_true", help="include all windows in --wasted")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--import", dest="import_path", metavar="JSONL", help="import normalized history ('-' for stdin)")
    action.add_argument("--capture", metavar="PROVIDER", help="read one provider-specific JSON export from stdin")
    action.add_argument("--collect", nargs="+", metavar="PROVIDER", help="collect from explicitly named providers")
    action.add_argument("--plan", action="store_true")
    action.add_argument("--wasted", type=int, nargs="?", const=14, metavar="DAYS")
    action.add_argument("--alerts", action="store_true")
    action.add_argument("--pick", nargs="+", metavar="CANDIDATE", help="worker, provider or role names")
    args = parser.parse_args(argv)
    words = WORDS[args.lang]
    try:
        now = time.time() if args.at is None else timestamp(args.at)
        config = load_config(args.config)
        with closing(Store(args.db)) as store:
            return run(args, words, now, config, store)
    except adapters.SOURCE_ERRORS + (sqlite3.Error,) as error:
        print(f'{words["error"]} ({type(error).__name__})', file=sys.stderr)
        return 2


def run(args, words, now, config, store):
    if args.import_path:
        reader = nullcontext(sys.stdin) if args.import_path == "-" else open(args.import_path, encoding="utf-8")
        with reader as handle:
            count = store.record((json.loads(line) for line in handle if line.strip()), config)
        print(f'{words["recorded"]} {count}')
        return 0
    if args.capture:
        sample = adapters.capture(args.capture, config["providers"][args.capture], json.load(sys.stdin), now)
        print(f'{words["recorded"]} {store.record([sample], config)}')
        return 0
    if args.collect:
        if args.at is not None:
            raise ValueError("live collection cannot be replayed")
        samples = []
        failures = 0
        for provider in dict.fromkeys(args.collect):
            try:
                samples.append(adapters.collect(provider, config["providers"][provider], time.time()))
            except adapters.SOURCE_ERRORS as error:
                failures += 1
                print(f'{words["source_error"]} ({type(error).__name__})', file=sys.stderr)
        print(f'{words["recorded"]} {store.record(samples, config)}')
        return 2 if failures else 0
    if args.plan:
        lines = [format_plan(row, words) for row in plan(store, config, now)]
    elif args.wasted is not None:
        if args.wasted <= 0:
            raise ValueError("days must be positive")
        lines = [format_waste(row, words) for row in wasted(store, config, now, args.wasted, args.all_windows)]
    elif args.alerts:
        lines = [format_alert(kind, row, words) for kind, row in alerts(store, config, now)]
    else:
        roles = config["roles"]
        for name in dict.fromkeys(args.pick):
            if name in roles:
                print(f'{name} {words["effort"]}={roles[name]["effort"]} '
                      f'{words["controller"]}={roles[name]["controller"]}')
        lines = [f'{worker} {words["score"]}={score:.2f}'
                 for worker, score in pick(store, config, now, args.pick, args.cost)]
    print("\n".join(lines) if lines else words["empty"])
    return 1 if args.pick and not lines else 0


if __name__ == "__main__":
    sys.exit(main())
