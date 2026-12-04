import asyncio
import tempfile
import unittest
from pathlib import Path

from tests._astrbot_stub import (
    FakeContext,
    FakeEvent,
    FakeLLMResponse,
    Image,
    Plain,
    collect_gen,
    install_stubs,
    make_test_jpeg,
    make_test_png,
    set_stub_data_dir,
)

install_stubs()

from astrbot_plugin_jimi_hearthstone.guess_card import (
    build_guess_catalog_index,
    is_correct_guess,
    is_valid_guess_attempt,
    parse_guess_start_args,
    sanitize_llm_riddle,
)
from astrbot_plugin_jimi_hearthstone.guess_render import (
    render_distorted_artwork,
    render_guess_leaderboard,
)
from astrbot_plugin_jimi_hearthstone.guess_store import GuessLeaderboardStore
from astrbot_plugin_jimi_hearthstone.hearthstone_data import Card
from astrbot_plugin_jimi_hearthstone.main import JimiHearthstone


def _sample_catalog():
    return {
        1: Card(
            dbf_id=1,
            id="EX1_298",
            name="炎魔之王拉格纳罗斯",
            cost=8,
            rarity="LEGENDARY",
            card_class="NEUTRAL",
            card_type="MINION",
            card_set="EXPERT1",
            collectible=True,
            attack=8,
            health=8,
            text="无法攻击。在你的回合结束时，随机对一个敌人造成8点伤害。",
            flavor="炎魔之王是由黑铁矮人召唤出来的。",
            races=("ELEMENTAL",),
        ),
        2: Card(
            dbf_id=2,
            id="CS2_029",
            name="火球术",
            cost=4,
            rarity="FREE",
            card_class="MAGE",
            card_type="SPELL",
            card_set="CORE",
            collectible=True,
            text="造成6点伤害。",
            flavor="这个法术在烧烤派对上很有用。",
        ),
        3: Card(
            dbf_id=3,
            id="LOE_011",
            name="雷诺·杰克逊",
            cost=6,
            rarity="LEGENDARY",
            card_class="NEUTRAL",
            card_type="MINION",
            card_set="LOE",
            collectible=True,
            attack=4,
            health=6,
            text="<b>战吼：</b>如果你的牌库里没有相同的牌，则为你的英雄恢复所有生命值。",
            flavor="我们要发财了！",
            mechanics=("BATTLECRY",),
        ),
    }


class TestGuessCard(unittest.IsolatedAsyncioTestCase):
    def test_parse_args_and_matching(self):
        opts, err = parse_guess_start_args(["狂野", "马赛克"], "热门")
        self.assertIsNone(err)
        self.assertEqual(opts.pool, "狂野")
        self.assertEqual(opts.visual_mode, "mosaic")

        cat = _sample_catalog()
        idx = build_guess_catalog_index(
            cat,
            {
                1: Card(
                    id="EX1_298",
                    dbf_id=1,
                    name="Ragnaros the Firelord",
                    cost=8,
                    card_class="NEUTRAL",
                    rarity="LEGENDARY",
                    collectible=True,
                    card_set="EXPERT1",
                    card_type="MINION",
                )
            },
        )
        rag = cat[1]

        self.assertTrue(is_correct_guess("炎魔之王拉格纳罗斯", rag, "Ragnaros the Firelord", idx.unique_prefixes))
        self.assertTrue(is_correct_guess("大螺丝", rag, "Ragnaros the Firelord", idx.unique_prefixes))
        self.assertTrue(is_correct_guess("Ragnaros the Firelord", rag, "Ragnaros the Firelord", idx.unique_prefixes))
        self.assertFalse(is_correct_guess("火球术", rag, "Ragnaros the Firelord", idx.unique_prefixes))

        self.assertTrue(is_valid_guess_attempt("火球术", idx))
        self.assertTrue(is_valid_guess_attempt("猜 随便胡说", idx))
        self.assertFalse(is_valid_guess_attempt("猜不出来啊", idx))
        self.assertFalse(is_valid_guess_attempt("今晚吃什么", idx))

    def test_sanitize_llm_riddle_anti_leak(self):
        cat = _sample_catalog()
        rag = cat[1]
        self.assertIsNone(sanitize_llm_riddle("这张牌就是炎魔之王拉格纳罗斯，回合结束打8", rag, "Ragnaros"))
        good = sanitize_llm_riddle("回合结束随机糊脸八伤，自己站在场上却懒得动弹。", rag, "Ragnaros")
        self.assertIsNotNone(good)

    def test_distorted_artwork_and_leaderboard_render(self):
        raw_art = make_test_jpeg((200, 90, 40))
        for mode in ("crop", "mosaic", "silhouette"):
            for stage in (0, 1, 2):
                out = render_distorted_artwork(raw_art, mode, stage, (0.5, 0.5))
                self.assertTrue(out.startswith(b"\x89PNG"))

        lb = render_guess_leaderboard(
            "群号 10086",
            [(1, "老王", 24, 7, 3, 4), (2, "小李", 12, 4, 1, 2)],
        )
        self.assertTrue(lb.startswith(b"\x89PNG"))

    async def test_guess_flow_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            set_stub_data_dir(Path(tmp))
            ctx = FakeContext(provider_id=None)
            plugin = JimiHearthstone(
                ctx,
                {
                    "card_guess": {
                        "enabled": True,
                        "wrong_guesses_per_hint": 2,
                        "timeout_seconds": 60,
                        "use_llm_riddle": False,
                    }
                },
            )
            cat = _sample_catalog()

            async def fake_catalog(locale="zhCN"):
                return cat

            async def fake_artwork(cid, resolution=512):
                return make_test_jpeg((180, 100, 40))

            async def fake_card_img(cid, resolution=512):
                return make_test_png((100, 140, 200))

            plugin.data.catalog = fake_catalog
            plugin.data.card_artwork = fake_artwork
            plugin.data.card_image = fake_card_img

            start_ev = FakeEvent("/猜卡 全卡池 裁剪", group_id="8888", sender_id="u1", sender_name="小明")
            res = await collect_gen(plugin.start_guess_card(start_ev))
            self.assertEqual(len(res), 1)
            self.assertEqual(res[0][0], "chain")
            self.assertIsInstance(res[0][1][1], Image)

            # Determine active card
            session = next(iter(plugin._guess_sessions.values()))
            target_card = session.card
            wrong_card = next(c for c in cat.values() if c.id != target_card.id)

            # 1st wrong guess: silent
            ev_w1 = FakeEvent(wrong_card.name, group_id="8888", sender_id="u2", sender_name="小红")
            r1 = await collect_gen(plugin.on_guess_message(ev_w1))
            self.assertEqual(r1, [])

            # 2nd wrong guess: unlocks clue 1/3 and stops event
            ev_w2 = FakeEvent(wrong_card.name, group_id="8888", sender_id="u2", sender_name="小红")
            r2 = await collect_gen(plugin.on_guess_message(ev_w2))
            self.assertTrue(ev_w2.stopped)
            self.assertEqual(len(r2), 1)
            self.assertIn("解锁线索 1/3", r2[0][1][0].text)

            # Non-starter cannot skip within 20s
            ev_skip_fail = FakeEvent("/不猜了", group_id="8888", sender_id="u2", sender_name="小红")
            r_sf = await collect_gen(plugin.skip_guess_card(ev_skip_fail))
            self.assertIn("仅开局者或管理员可跳过", r_sf[0][1])

            # Correct guess wins +3 pts (stage 1) and records to group leaderboard
            ev_ok = FakeEvent(target_card.name, group_id="8888", sender_id="u2", sender_name="小红")
            r_ok = await collect_gen(plugin.on_guess_message(ev_ok))
            self.assertTrue(ev_ok.stopped)
            self.assertIn("抢答正确", r_ok[0][1][0].text)
            self.assertIn("+3 分", r_ok[0][1][0].text)

            # Check /猜卡榜 renders PNG
            ev_lb = FakeEvent("/猜卡榜", group_id="8888", sender_id="u1", sender_name="小明")
            r_lb = await collect_gen(plugin.guess_card_leaderboard(ev_lb))
            self.assertEqual(r_lb[0][0], "chain")
            self.assertIsInstance(r_lb[0][1][0], Image)

            await plugin.terminate()


if __name__ == "__main__":
    unittest.main()
