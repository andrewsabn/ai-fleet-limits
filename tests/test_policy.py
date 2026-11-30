import json
import tempfile
import unittest
from pathlib import Path

from fleet_limits.model import Store, load_config
from fleet_limits.policy import alerts, plan, pick, wasted

NOW = 2_000_000_000
HOUR = 3600


def reading(identifier, hour, remaining, due, *, short=None, blocked=False):
    times = lambda value: None if value is None else NOW + value * HOUR
    windows = {"7d": {"remaining": remaining, "resets_at": times(due)}}
    if short is not None:
        windows["5h"] = {"remaining": short, "resets_at": times(2)}
    return {"provider": identifier, "observed_at": times(hour), "windows": windows, "blocked": blocked}


class PolicyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / "test.sqlite3")
        self.addCleanup(self.store.close)
        self.config = load_config(Path(__file__).resolve().parents[1] / "fleet.json")
        self.config["providers"] = {
            name: {"adapter": "manual", "enabled": True}
            for name in ("first", "backup", "other")
        }

    def record(self, *samples):
        self.store.record(samples, self.config)

    def weekly(self):
        return {(row["provider"]): row for row in plan(self.store, self.config, NOW)
                if row["window"] == "7d"}

    def test_jump_before_hint_and_passed_deadline(self):
        self.record(reading("first", -3, 19, 40), reading("first", -2, 100, 120),
                    reading("backup", -3, 16, -2), reading("backup", -1, 12, 160))
        result = {event["provider"]: event for event in wasted(self.store, self.config, NOW)}
        self.assertEqual((result["first"]["reason"], result["first"]["wasted"]), ("jump", 19))
        self.assertEqual((result["backup"]["reason"], result["backup"]["wasted"]), ("passed", 16))
        self.assertEqual(result["backup"]["reset_at"], NOW - 2 * HOUR)

    def test_sliding_shift_is_not_reset(self):
        self.record(reading("first", -6, 100, 90), reading("first", -4, 99, 92),
                    reading("first", -2, 98, 94))
        self.assertEqual(wasted(self.store, self.config, NOW), [])

    def test_explicit_rolling_window_does_not_reset_when_hint_passes(self):
        self.config["providers"]["first"]["windows"] = {"7d": {"rolling": True}}
        self.record(reading("first", -3, 32, -2), reading("first", 0, 31, 4))
        self.assertEqual(wasted(self.store, self.config, NOW), [])

    def test_plan_targets_two_percent_and_covers_advice(self):
        self.record(reading("first", -2, 12, 6), reading("first", 0, 10, 6),
                    reading("backup", -2, 10, 6), reading("backup", 0, 8, 6),
                    reading("other", -2, 9, 6), reading("other", 0, 5, 6))
        rows = self.weekly()
        self.assertEqual(rows["first"]["forecast"], 4)
        self.assertEqual(rows["first"]["advice"], "spend")
        self.assertAlmostEqual(rows["first"]["needed"], 1.5)
        self.assertEqual(rows["backup"]["advice"], "on-target")
        self.assertEqual(rows["other"]["advice"], "conserve")

    def test_pace_uses_configured_six_hour_window(self):
        self.record(reading("first", -20, 90, 20), reading("first", -5, 50, 20),
                    reading("first", -1, 46, 20))
        self.assertAlmostEqual(self.weekly()["first"]["pace"], 1)

    def test_pace_starts_over_after_reset_and_uses_observed_cycle(self):
        self.config["providers"]["first"]["windows"] = {"7d": {"trust_hint": False}}
        self.record(reading("first", -3, 33, 99), reading("first", -2, 30, 99),
                    reading("first", -1, 100, 300))
        row = self.weekly()["first"]
        self.assertIsNone(row["pace"])
        self.assertEqual(row["deadline"], NOW + 167 * HOUR)
        self.assertEqual(row["deadline_source"], "history")

    def test_unknown_remaining_and_future_points_do_not_inflate_pace(self):
        self.record(reading("first", -4, 17, 7), reading("first", 0, 16, 7),
                    reading("first", 1, 3, 7))
        self.assertAlmostEqual(self.weekly()["first"]["pace"], 0.25)
        self.assertNotIn("missing", self.weekly())

    def test_alert_uses_horizon_and_marks_waste_once(self):
        self.record(reading("first", -3, 16, -2), reading("first", 0, 91, 6),
                    reading("backup", -2, 20, 7), reading("backup", 0, 19, 7),
                    reading("other", -2, 13, 6), reading("other", 0, 11, 6))
        first = alerts(self.store, self.config, NOW)
        self.assertEqual([(kind, row["provider"]) for kind, row in first],
                         [("expiry", "first"), ("signal", "backup"), ("wasted", "first")])
        self.assertEqual([kind for kind, _ in alerts(self.store, self.config, NOW)], ["expiry", "signal"])

    def test_early_signals_start_loading_before_the_alert_horizon(self):
        self.config["providers"].update({name: {"adapter": "manual", "enabled": True}
                                         for name in ("fourth", "fifth")})
        for name, due, left in (("first", 30, 20), ("backup", 30, 12), ("other", 20, 12),
                                ("fourth", 5, 6), ("fifth", 40, 50)):
            self.record(reading(name, -2, left, due), reading(name, -1, left, due))
        kinds = {row["provider"]: kind for kind, row in alerts(self.store, self.config, NOW)}
        self.assertEqual(kinds, {"first": "signal", "other": "signal", "fourth": "expiry"})
        self.config["thresholds"]["signals"] = [{"hours": 36, "leftover": 25}]
        kinds = {row["provider"]: kind for kind, row in alerts(self.store, self.config, NOW)}
        self.assertEqual(kinds, {"fourth": "expiry"})

    def load_changed(self, change):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fleet.json"
            body = json.loads((Path(__file__).resolve().parents[1] / "fleet.json").read_text())
            change(body)
            path.write_text(json.dumps(body))
            return load_config(path)

    def test_signal_tiers_default_when_config_omits_them(self):
        config = self.load_changed(lambda body: body["thresholds"].pop("signals"))
        self.assertEqual(config["thresholds"]["signals"],
                         [{"hours": 36, "leftover": 15}, {"hours": 24, "leftover": 10}])

    def test_roles_require_effort_another_controller_and_known_workers(self):
        roles = self.load_changed(lambda body: None)["roles"]
        self.assertEqual({name: role["effort"] for name, role in roles.items()},
                         {"lead": "xhigh", "executor": "high", "controller": "high",
                          "researcher": "medium", "bulk": "low"})
        broken = (("effort", "maximum"), ("controller", "executor"), ("controller", "owner"),
                  ("workers", ["missing"]))
        for field, value in broken:
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                self.load_changed(lambda body: body["roles"]["executor"].update({field: value}))

    def test_pick_expands_a_role_into_its_workers_in_order(self):
        self.config["roles"] = {
            "executor": {"effort": "high", "controller": "controller", "workers": ["backup", "first"]},
            "controller": {"effort": "medium", "controller": "executor", "workers": ["other"]},
        }
        self.record(reading("first", 0, 90, 8), reading("backup", 0, 30, 8), reading("other", 0, 60, 8))
        self.assertEqual([name for name, _ in pick(self.store, self.config, NOW, ["executor"], 1)],
                         ["first", "backup"])
        self.config["weights"]["headroom"] = 0
        self.assertEqual([name for name, _ in pick(self.store, self.config, NOW, ["controller", "executor"], 1)],
                         ["other", "backup", "first"])

    def test_pick_excludes_disabled_stale_blocked_and_short_windows(self):
        self.config["providers"]["backup"]["enabled"] = False
        self.record(reading("first", 0, 85, 8, short=5), reading("backup", 0, 87, 8),
                    reading("other", 0, 55, 8))
        self.assertEqual(self.weekly()["first"]["advice"], "wait")
        self.assertEqual(self.weekly()["backup"]["advice"], "disabled")
        self.assertEqual([name for name, _ in pick(self.store, self.config, NOW,
                                                  ["first", "backup", "other"], 1)], ["other"])
        self.record(reading("other", 0.5, 55, 8, blocked=True))
        self.assertEqual(pick(self.store, self.config, NOW + HOUR, ["other"], 1), [])
        self.assertEqual(pick(self.store, self.config, NOW + 10 * HOUR, ["first"], 0), [])

    def test_pick_weights_and_candidate_order_break_ties(self):
        self.record(reading("first", 0, 30, 8), reading("backup", 0, 90, 8))
        self.assertEqual(pick(self.store, self.config, NOW, ["first", "backup"], 1)[0][0], "backup")
        self.config["weights"]["headroom"] = 0
        self.config["weights"]["rank_penalty"] = 0
        self.assertEqual(pick(self.store, self.config, NOW, ["first", "backup"], 1)[0][0], "first")

    def test_worker_alias_shares_quota_and_can_be_disabled(self):
        self.config["workers"] = {
            "preferred": {"provider": "first", "enabled": False},
            "fallback": {"provider": "first", "enabled": True},
        }
        self.record(reading("first", 0, 30, 8))
        ranked = pick(self.store, self.config, NOW, ["preferred", "fallback"], 2)
        self.assertEqual([name for name, _ in ranked], ["fallback"])
        self.assertEqual(pick(self.store, self.config, NOW, ["fallback"], 25), [])

    def test_deadline_passage_requires_renewal_and_jump_is_strict(self):
        self.record(reading("first", -3, 20, -2), reading("first", 0, 23, -2))
        self.assertEqual(wasted(self.store, self.config, NOW), [])
        self.assertEqual(self.weekly()["first"]["advice"], "wait")
        self.assertEqual(pick(self.store, self.config, NOW, ["first"], 0), [])

    def test_import_is_idempotent_and_latest_complete_snapshot_wins(self):
        sample = reading("first", -2, 80, 8, short=4)
        self.record(sample, sample, reading("first", 0, 77, 8))
        self.assertEqual(len(self.store.history(NOW)["first"]), 2)
        self.assertEqual(pick(self.store, self.config, NOW, ["first"], 1)[0][0], "first")
