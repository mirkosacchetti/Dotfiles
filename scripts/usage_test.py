#!/usr/bin/python3
"""Tests of the AI Providers Meter; no provider is asked: usage_test.py"""

import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

# no __pycache__ beside the scripts
sys.dont_write_bytecode = True

import usage
import usage_anthropic
from usage_lib import Answer, Credential, Failed, Limit, Record, collect, sample

NOW = 1_800_000_000
HOUR, DAY = 3600, 86400


class Asked:
    """A provider that counts how often it is asked."""

    ID, NAME = "test", "Test"

    def __init__(self):
        self.times, self.failure, self.cred = 0, None, Credential(found=True, who="me", plan="Pro")

    def credential(self):
        return self.cred

    def ask(self, _):
        self.times += 1
        if self.failure:
            raise self.failure
        return Answer([Limit("Weekly", 10.0 + self.times, length=7 * DAY)])


class Limits(unittest.TestCase):
    def setUp(self):
        cache = tempfile.TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        for patch in (mock.patch.dict(os.environ, XDG_CACHE_HOME=cache.name), mock.patch.object(time, "time", lambda: self.now)):
            patch.start()
            self.addCleanup(patch.stop)
        self.now, self.provider = NOW, Asked()

    def open(self, after=0, force=False):
        self.now += after
        return collect(self.provider, force)

    def test_an_answer_stands_ten_minutes(self):
        self.open()
        self.assertEqual(self.open(599).limits[0].percent, 11)
        self.assertEqual(self.provider.times, 1)
        self.assertEqual(self.open(1).limits[0].percent, 12)

    def test_a_refusal_stands_ten_minutes_and_still_says_why(self):
        self.open()
        self.provider.failure = Failed("asked too often, later", "limited")
        self.open(HOUR)
        record = self.open(300)
        self.assertEqual(self.provider.times, 2)
        self.assertEqual((record.stale, record.status, record.fetched), (True, "asked too often, later", NOW))
        self.provider.failure = None
        record = self.open(300)
        self.assertEqual((self.provider.times, record.stale, record.status), (3, False, ""))

    def test_a_failure_with_nothing_kept_stands_ten_minutes(self):
        self.provider.failure = Failed("not reachable", "unreachable")
        self.open()
        self.assertEqual((self.open(60).status, self.provider.times), ("not reachable", 1))

    def test_no_subscription_stands_ten_minutes(self):
        self.open()
        self.provider.failure = Failed("no plan", "none")
        self.open(HOUR)
        record = self.open(60)
        self.assertEqual((self.provider.times, record.subscribed, record.status), (2, False, "no plan"))

    def test_by_hand_asks_at_once(self):
        self.provider.failure = Failed("no", "limited")
        self.open()
        self.open(1, force=True)
        self.assertEqual(self.provider.times, 2)

    def test_a_paused_sign_in_is_no_ask(self):
        self.provider.cred.paused = "expired"
        self.assertEqual(self.open().status, "expired")
        self.provider.cred.paused = ""
        self.open(1)
        self.assertEqual(self.provider.times, 1)

    def test_a_clock_set_back_does_not_hold_the_limit(self):
        self.open()
        self.open(-HOUR)
        self.assertEqual(self.provider.times, 2)


class Pace(unittest.TestCase):
    def ends(self, length, *points, left=0.6):
        """When a limit ends, in hours from now; `points` are
        (hours ago, percent), `left` what is to come of the window."""
        again = datetime.fromtimestamp(NOW + length * left, timezone.utc).isoformat()
        samples = [sample(NOW - ago * HOUR, [Limit("L", used, again, length=length)]) for ago, used in points]
        at = usage.ends_at(Limit("L", points[-1][1], again, length=length), samples, datetime.fromtimestamp(NOW).astimezone())
        return at and round((at.timestamp() - NOW) / HOUR, 2)

    def test_a_week_measured_a_day_ago(self):
        self.assertEqual(self.ends(7 * DAY, (24, 50), (0, 70)), 36)

    def test_a_week_opened_twice_within_the_hour(self):
        self.assertIsNone(self.ends(7 * DAY, (1, 60), (0, 70)))

    def test_a_week_last_opened_too_long_ago(self):
        self.assertIsNone(self.ends(7 * DAY, (60, 20), (0, 80)))

    def test_an_old_sample_is_passed_over_for_a_newer_one(self):
        self.assertEqual(self.ends(7 * DAY, (60, 20), (12, 60), (0, 80)), 12)

    def test_a_session_opened_once(self):
        self.assertIsNone(self.ends(5 * HOUR, (0, 80), left=0.2))

    def test_a_session_measured_half_an_hour_ago(self):
        self.assertEqual(self.ends(5 * HOUR, (0.5, 60), (0, 80)), 0.5)

    def test_a_session_just_begun_counts_from_its_beginning(self):
        again = datetime.fromtimestamp(NOW + 4.5 * HOUR, timezone.utc).isoformat()
        limit = Limit("L", 50.0, again, length=5 * HOUR)
        at = usage.ends_at(limit, [sample(NOW, [limit])], datetime.fromtimestamp(NOW).astimezone())
        self.assertEqual(at.timestamp() - NOW, HOUR / 2)

    def test_a_measure_too_old_gives_no_pace(self):
        self.assertIsNone(self.ends(5 * HOUR, (1, 30), (0.5, 40)))


class Rows(unittest.TestCase):
    def test_a_provider_that_cannot_be_asked_says_its_plan_and_since_when(self):
        record = Record("kimi", "Kimi", plan="Pro", limits=[Limit("L", 40, "", length=DAY)], fetched=NOW, stale=True, status="later")
        now = datetime.fromtimestamp(NOW).astimezone()
        heading, limit = usage.rows_of(record, now)
        self.assertEqual((heading["title"], heading["plan"], heading["class"]), ("Kimi", "Pro", "provider"))
        self.assertEqual(heading["detail"], f"as of {now:%H:%M} (later)")
        self.assertEqual(limit["cells"][0]["percent"], 40)

    def test_credit_note_appears_in_cell_label_while_sample_keeps_limit_label(self):
        now = datetime.fromtimestamp(NOW, timezone.utc)
        resets = datetime.fromtimestamp(NOW + 10 * DAY, timezone.utc).isoformat()
        limit = Limit("Extra usage", 50.0, resets, used="$150 of $300", note="$150 left", length=30 * DAY, amount=150.0, cap=300.0)
        past = Limit("Extra usage", 25.0, resets, used="$75 of $300", note="$225 left", length=30 * DAY, amount=75.0, cap=300.0)
        record = Record("anthropic", "Anthropic", configured=True, plan="Max 20x", limits=[limit], fetched=NOW, samples=[sample(NOW - DAY, [past])])
        _, row = usage.rows_of(record, now.astimezone())
        self.assertEqual(row["cells"][0]["label"], "Extra usage · $150 left")
        self.assertTrue(row["cells"][0]["until"])


class AnthropicCredits(unittest.TestCase):
    def test_prepaid_balance_is_shown_on_active_extra_usage(self):
        now = datetime(2026, 12, 31, 17, 0, tzinfo=timezone.utc)
        payload = {
            "seven_day": {"utilization": 100.0, "resets_at": "2027-01-01T04:00:00+00:00"},
            "extra_usage": {
                "is_enabled": True,
                "monthly_limit": 30000,
                "used_credits": 25302.0,
                "utilization": 84.34,
                "currency": "USD",
                "decimal_places": 2,
            },
            "spend": {
                "balance": {"amount_minor": 4250, "currency": "USD", "exponent": 2},
                "used": {"amount_minor": 25302, "currency": "USD", "exponent": 2},
                "limit": {"amount_minor": 30000, "currency": "USD", "exponent": 2},
            },
        }
        limits = usage_anthropic.limits_of(payload, now)
        extra = next(l for l in limits if l.label == "Extra usage")
        self.assertEqual(extra.used, "$253.02 of $300")
        self.assertEqual(extra.note, "$42.50 left")
        self.assertEqual(usage_anthropic.credits_summary(payload, limits), "")

    def test_postpaid_monthly_cap_shows_remaining_cap(self):
        now = datetime(2026, 12, 31, 17, 0, tzinfo=timezone.utc)
        payload = {
            "extra_usage": {
                "is_enabled": True,
                "monthly_limit": 30000,
                "used_credits": 25302.0,
                "utilization": 84.34,
                "currency": "USD",
                "decimal_places": 2,
            },
            "spend": {"balance": None},
        }
        limits = usage_anthropic.limits_of(payload, now)
        self.assertEqual(limits[0].note, "$46.98 left")

    def test_prepaid_balance_without_active_cap_appears_in_summary(self):
        now = datetime(2026, 12, 31, 17, 0, tzinfo=timezone.utc)
        payload = {
            "seven_day": {"utilization": 100.0, "resets_at": "2027-01-01T04:00:00+00:00"},
            "extra_usage": {"is_enabled": False, "user_disabled": True, "currency": "USD", "decimal_places": 2},
            "spend": {"balance": {"amount_minor": 5000, "currency": "USD", "exponent": 2}},
        }
        limits = usage_anthropic.limits_of(payload, now)
        self.assertEqual([l.label for l in limits], ["Weekly"])
        self.assertEqual(usage_anthropic.credits_summary(payload, limits), "Usage credits · $50 left")

    def test_out_of_credits_emits_no_remaining_credit(self):
        now = datetime(2026, 12, 31, 17, 0, tzinfo=timezone.utc)
        payload = {
            "seven_day": {"utilization": 100.0, "resets_at": "2027-01-01T04:00:00+00:00"},
            "extra_usage": {
                "is_enabled": False,
                "monthly_limit": 30000,
                "used_credits": 25302.0,
                "utilization": 84.34,
                "currency": "USD",
                "decimal_places": 2,
                "disabled_reason": "out_of_credits",
                "credits_can_pay": "no",
            },
            "spend": {"enabled": False, "disabled_reason": "out_of_credits", "balance": None},
        }
        limits = usage_anthropic.limits_of(payload, now)
        self.assertEqual([l.label for l in limits], ["Weekly"])
        self.assertEqual(usage_anthropic.credits_summary(payload, limits), "")

    def test_nested_credits_balance_shape_and_spend_only_fallback(self):
        now = datetime(2026, 12, 31, 17, 0, tzinfo=timezone.utc)
        payload = {
            "spend": {
                "enabled": True,
                "percent": 40,
                "used": {"amount_minor": 4000, "currency": "USD", "exponent": 2},
                "limit": {"amount_minor": 10000, "currency": "USD", "exponent": 2},
                "balance": {"money": None, "credits": {"amount_minor": 6000, "exponent": 2}},
            },
        }
        limits = usage_anthropic.limits_of(payload, now)
        self.assertEqual(len(limits), 1)
        self.assertEqual((limits[0].label, limits[0].percent, limits[0].note), ("Extra usage", 40.0, "$60 left"))
        self.assertEqual(usage_anthropic.credits_summary(payload, limits), "")


if __name__ == "__main__":
    unittest.main()
