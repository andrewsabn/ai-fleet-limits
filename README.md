# ai-fleet-limits

[Русский](README.ru.md)

**Large-scale development can run on AI subscriptions if you manage the models and their limits.**

ai-fleet-limits tracks quota for AI agent subscriptions and comes with a method for running a fleet of agents on them. You decide which workers qualify for a task and who reviews their work. The utility shows how much quota each pool has left and when to spend it.

**Author** FlyOptima

## What it gives you

- A local SQLite history of hourly quota readings from several subscriptions. Resets are detected by the jump in remaining quota, and quota left at a reset is recorded as wasted.
- A weekly plan per pool: required and actual pace, the forecast balance at the reset and advice to spend, stay on target or conserve.
- Early signals to start loading a pool 36 and 24 hours before the weekly reset, and an alert in the last six hours.
- A ranked choice of workers for a role by quota and preference weights, printed with the role's effort level and controller.
- [The operating method](docs/method.md): roles instead of model names, executor and controller pairs from different providers, a limit on review rounds, effort by task risk and the handling of resets.

## Article and results

Article: [100 billion tokens on Codex alone: how to extend a large platform on subscriptions](https://sabynin.com/en/blog/ai-fleet-limits-subscriptions-2026/) ([in Russian](https://sabynin.com/blog/ai-fleet-limits-subscriptions-2026/))

Two weeks of measurements: a lower bound from one machine, executor plus controller subscriptions: about 98% of input tokens are re-reads of the project context (cache), model output is about 0.2%; the same work at API prices would cost about 34 times the two subscriptions (about 29 times all subscriptions).

## Run the synthetic week

Python 3.10 or later, standard library only. Run the commands from the repository root.

```sh
python3 -m fleet_limits --db demo.sqlite3 --import examples/week.jsonl
python3 -m fleet_limits --db demo.sqlite3 --at 2030-01-07T10:00:00Z --plan
python3 -m fleet_limits --db demo.sqlite3 --at 2030-01-07T10:00:00Z --wasted
python3 -m fleet_limits --db demo.sqlite3 --at 2030-01-07T10:00:00Z --alerts
python3 -m fleet_limits --db demo.sqlite3 --at 2030-01-06T12:00:00Z --alerts
python3 -m fleet_limits --db demo.sqlite3 --at 2030-01-07T10:00:00Z --pick executor --cost 2
```

The fifth command replays the alerts a day earlier and shows the early signals. See the [recorded example output](docs/example.md). Use `--lang ru` for Russian report text. The example, reports, history import and tests run offline.

## Configure the fleet

Set providers, workers, roles, windows, thresholds and weights in [fleet.json](fleet.json). The example defines five roles: `lead`, `executor`, `controller`, `researcher` and `bulk` for repetitive mechanical work. Each role has an `effort` level (`low`, `medium`, `high` or `xhigh`), a `controller` role that reviews its work and an ordered list of `workers`. A worker is an entry under `workers` or a provider ID. `--pick` accepts role names as well as worker names. The repository names no models. Keep model identifiers in your runner, so that replacing a retired model changes one line. Early signal tiers sit in `thresholds.signals`.

## Connect your sources

`--capture` reads one JSON response from standard input. `--collect` contacts or reads only the sources you name. Collect once per hour and review `--alerts` after the measurement. See [adapter setup and data formats](docs/sources.md) and the [operating method](docs/method.md).

**Unofficial and version-dependent sources can break when a provider updates its software. Use agent modes that bypass confirmation at your own risk.** The monitor reports and recommends. Give agents their permissions through the environment that runs them.

## Verify locally

```sh
python3 -m unittest discover -s tests
python3 tests/mutations.py
```

[Task and acceptance record](docs/task-0001.md)

[MIT license](LICENSE)
