import asyncio
import unittest
from datetime import datetime, timezone, timedelta

from tests._astrbot_stub import (
    FakeContext,
    FakePlatform,
    install_stubs,
)

install_stubs()

from astrbot_plugin_jimi_hearthstone.hearthstone_data import CHINA_TIME
from astrbot_plugin_jimi_hearthstone.random_decks import (
    parse_random_deck_args,
)
from astrbot_plugin_jimi_hearthstone.schedule_utils import (
    next_scheduled_run,
    parse_schedule_times,
    parse_target_groups,
    resolve_group_umos,
)
from astrbot_plugin_jimi_hearthstone.settings import Settings


class TestRandomAndSchedule(unittest.TestCase):
    def test_parse_random_deck_args_order_free(self):
        q, err = parse_random_deck_args(["娱乐", "狂野", "术士", "7天"], "全部", 30)
        self.assertIsNone(err)
        self.assertIsNotNone(q)
        self.assertEqual(q.mode, "狂野")
        self.assertEqual(q.style, "娱乐")
        self.assertEqual(q.hero_class, "WARLOCK")
        self.assertEqual(q.days, 7)

        q2, err2 = parse_random_deck_args(["DH", "上分"], "全部", 30)
        self.assertIsNone(err2)
        self.assertEqual(q2.hero_class, "DEMONHUNTER")
        self.assertEqual(q2.style, "上分")

        _, err_bad = parse_random_deck_args(["不存在的参数"], "全部", 30)
        self.assertIsNotNone(err_bad)

    def test_parse_schedule_times_dedup_and_validate(self):
        valid, dupes, invalid = parse_schedule_times(
            ["20:00", "8:30", "08:30", "25:00", "12：15", "abc"]
        )
        self.assertEqual(valid, ("08:30", "12:15", "20:00"))
        self.assertEqual(dupes, ("08:30",))
        self.assertEqual(invalid, ("25:00", "abc"))

    def test_parse_target_groups_empty_and_dedup(self):
        self.assertEqual(parse_target_groups([]), ())
        self.assertEqual(
            parse_target_groups(["123456", 123456, "qq:GroupMessage:789", "  "]),
            ("123456", "qq:GroupMessage:789"),
        )

    def test_resolve_group_umos_empty_returns_none(self):
        platforms = [FakePlatform("qq_bot", "aiocqhttp")]
        self.assertEqual(resolve_group_umos((), "", platforms), [])
        self.assertEqual(
            resolve_group_umos(("111", "qq_bot:GroupMessage:222"), "", platforms),
            ["qq_bot:GroupMessage:111", "qq_bot:GroupMessage:222"],
        )

    def test_next_scheduled_run(self):
        now = datetime(2026, 12, 4, 10, 0, 0, tzinfo=CHINA_TIME)
        fired = {(now.date(), "10:00")}
        nxt = next_scheduled_run(("08:00", "10:00", "18:30"), now, fired)
        self.assertIsNotNone(nxt)
        dt, key = nxt
        self.assertEqual(key, (now.date(), "18:30"))
        self.assertEqual(dt.hour, 18)
        self.assertEqual(dt.minute, 30)

    def test_settings_defaults_and_v2_groups(self):
        s = Settings.from_config({})
        self.assertFalse(s.schedule_enabled)
        self.assertEqual(s.schedule_groups, ())
        self.assertTrue(s.pack_enabled)
        self.assertEqual(s.pack_cooldown_seconds, 5)
        self.assertTrue(s.yogg_enabled)
        self.assertEqual(s.yogg_default_spells, 10)
        self.assertTrue(s.diy_enabled)
        self.assertEqual(s.diy_cooldown_seconds, 15)
        self.assertTrue(s.tf_enabled)
        self.assertEqual(s.tf_vote_seconds, 25)
        self.assertTrue(s.roast_enabled)
        self.assertEqual(s.roast_cooldown_seconds, 15)

        s2 = Settings.from_config(
            {
                "pack_sim": {"enabled": False, "cooldown_seconds": 0},
                "yogg_cinema": {"enabled": True, "default_spells": 99},
                "true_false": {"vote_seconds": 5},
            }
        )
        self.assertFalse(s2.pack_enabled)
        self.assertEqual(s2.pack_cooldown_seconds, 0)
        self.assertEqual(s2.yogg_default_spells, 20)
        self.assertEqual(s2.tf_vote_seconds, 10)


if __name__ == "__main__":
    unittest.main()
