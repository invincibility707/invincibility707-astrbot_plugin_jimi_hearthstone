import asyncio
import json
import random
import tempfile
import unittest
from pathlib import Path

from tests._astrbot_stub import (
    At,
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

from astrbot_plugin_jimi_hearthstone.deck_roast import (
    audit_deck,
    format_deck_roast_message,
    generate_deck_roast,
)
from astrbot_plugin_jimi_hearthstone.diy_card import (
    generate_diy_card,
    generate_diy_review,
)
from astrbot_plugin_jimi_hearthstone.diy_render import (
    DiyCardReview,
    DiyCardSpec,
    render_diy_card,
)
from astrbot_plugin_jimi_hearthstone.fun_store import TrueFalseStore
from astrbot_plugin_jimi_hearthstone.hearthstone_data import Card, Deck
from astrbot_plugin_jimi_hearthstone.llm_helper import (
    call_llm_json,
    call_llm_text,
    parse_llm_json,
    strip_think_blocks,
)
from astrbot_plugin_jimi_hearthstone.main import JimiHearthstone, command_body
from astrbot_plugin_jimi_hearthstone.menu_render import (
    format_help_menu_text,
    render_help_menu,
)
from astrbot_plugin_jimi_hearthstone.settings import Settings
from astrbot_plugin_jimi_hearthstone.true_false import (
    generate_true_false_challenge,
    parse_tf_vote,
    select_obscure_candidates,
)


def _sample_catalog_for_v2():
    cards = [
        Card(id="HERO_07", dbf_id=893, name="古尔丹", cost=None, card_class="WARLOCK", rarity="FREE", collectible=True, card_set="CORE", card_type="HERO"),
        Card(id="LOE_011", dbf_id=1001, name="雷诺·杰克逊", cost=6, card_class="NEUTRAL", rarity="LEGENDARY", collectible=True, card_set="LOE", card_type="MINION", attack=4, health=6, text="<b>战吼：</b>牌库无重复则回满血。"),
        Card(id="REV_018", dbf_id=1002, name="雷纳索尔王子", cost=3, card_class="NEUTRAL", rarity="LEGENDARY", collectible=True, card_set="REVENDRETH", card_type="MINION", attack=3, health=4, text="对战开始时生命值与牌库上限变为40。"),
        Card(id="CFM_790", dbf_id=1003, name="卑劣的脏鼠", cost=2, card_class="NEUTRAL", rarity="EPIC", collectible=True, card_set="GANGS", card_type="MINION", attack=2, health=6, text="<b>嘲讽，战吼：</b>使对手召唤手牌中一个随机随从。"),
        Card(id="SW_072", dbf_id=1004, name="锈烂蝰蛇", cost=3, card_class="NEUTRAL", rarity="COMMON", collectible=True, card_set="STORMWIND", card_type="MINION", attack=3, health=4, text="<b>可交易，战吼：</b>摧毁对手的武器。"),
        Card(id="FP1_030", dbf_id=1005, name="洛欧塞布", cost=5, card_class="NEUTRAL", rarity="LEGENDARY", collectible=True, card_set="NAXX", card_type="MINION", attack=5, health=5, text="<b>战吼：</b>下回合敌方法术法力值消耗增加（5）点。"),
        Card(id="OBSCURE_1", dbf_id=1006, name="奇怪的沼泽水母", cost=4, card_class="WARLOCK", rarity="EPIC", collectible=True, card_set="THE_SUNKEN_CITY", card_type="MINION", attack=3, health=5, text="<b>战吼：</b>抽两张牌，并将其中法力值消耗最低的牌置入牌库底。", races=("BEAST",)),
        Card(id="OBSCURE_2", dbf_id=1007, name="时空扭曲工匠", cost=5, card_class="MAGE", rarity="RARE", collectible=True, card_set="TITANS", card_type="MINION", attack=4, health=5, text="<b>战吼：</b>如果你在本回合施放过法术，随机造成4点伤害。", races=("MECH",)),
    ]
    # Add 25 singletons for highlander audit test
    for i in range(25):
        cards.append(
            Card(
                id=f"FILL_{i}",
                dbf_id=2000 + i,
                name=f"填位单卡{i}",
                cost=(i % 7) + 1,
                card_class="WARLOCK",
                rarity="COMMON" if i % 3 else "RARE",
                collectible=True,
                card_set="TITANS",
                card_type="MINION",
                attack=2,
                health=3,
                text="<b>战吼：</b>使一个友方随从获得+1/+1。",
            )
        )
    return {c.dbf_id: c for c in cards}


class TestDiyTrueFalseRoast(unittest.IsolatedAsyncioTestCase):
    async def test_llm_helper_think_strip_and_no_429_fallback(self):
        raw = '<think>让我思考一下JSON格式...</think>\n```json\n{"name": "测试卡", "cost": 3}\n```\n附言'
        self.assertEqual(strip_think_blocks("<think>abc</think>hello"), "hello")
        parsed = parse_llm_json(raw)
        self.assertEqual(parsed, {"name": "测试卡", "cost": 3})

        # Simulate 429 error from llm_generate -> MUST NOT fall back to legacy text_chat!
        async def raise_429(**kwargs):
            raise RuntimeError("HTTP 429 Too Many Requests")

        ctx = FakeContext(provider_id="p1", llm_handler=raise_429)
        res = await call_llm_text(ctx, "umo:1", system_prompt="sys", user_prompt="usr", scene="测试")
        self.assertIsNone(res)
        self.assertEqual(len(ctx.llm_calls), 1)
        self.assertEqual(ctx.text_chat_calls, 0)

    async def test_diy_make_and_rate_with_llm_and_fallback(self):
        # 1. With LLM returning valid JSON wrapped in <think>
        async def ok_diy(**kwargs):
            payload = {
                "name": "伏笔之王小明",
                "card_class": "WARRIOR",
                "card_type": "MINION",
                "rarity": "LEGENDARY",
                "cost": 4,
                "attack": 7,
                "health": 7,
                "race": "海盗",
                "text": "**战吼：**错过本回合全部斩杀，并发送一句「打得不错」。",
                "flavor": "只要我投降够快，伏笔就追不上我。",
                "score": 5,
                "verdict_tag": "活不过首次热修",
                "comment": "4费7/7还自带节目效果？设计师喝了三斤假酒才敢印，营地全票5分立刻削弱！",
            }
            return FakeLLMResponse(completion_text=f"<think>构思中</think>{json.dumps(payload, ensure_ascii=False)}")

        ctx_llm = FakeContext(provider_id="p1", llm_handler=ok_diy)
        spec, used = await generate_diy_card(ctx_llm, "u:1", "小明", "每次打牌必伏笔")
        self.assertTrue(used)
        self.assertEqual(spec.name, "伏笔之王小明")
        self.assertEqual(spec.card_class, "WARRIOR")

        art = make_test_jpeg((130, 80, 50), (256, 256))
        png_card = render_diy_card(spec, art, header_badge="炉石 DIY 造卡工坊")
        self.assertTrue(png_card.startswith(b"\x89PNG"))

        spec_r, review, used_r = await generate_diy_review(ctx_llm, "u:1", "3费 4/5 战士随从 战吼抽两张")
        self.assertTrue(used_r)
        self.assertEqual(review.score, 5)
        png_rev = render_diy_card(spec_r, art, review=review, header_badge="1 分卡打脸评测")
        self.assertTrue(png_rev.startswith(b"\x89PNG"))

        # 2. Without LLM (provider_id=None) -> deterministic fallback works cleanly
        ctx_no_llm = FakeContext(provider_id=None)
        fb_spec, fb_used = await generate_diy_card(ctx_no_llm, "u:1", "小王", "保底40尘非酋")
        self.assertFalse(fb_used)
        self.assertIn("保底", fb_spec.name)

        fb_r_spec, fb_rev, fb_r_used = await generate_diy_review(
            ctx_no_llm, "u:1", "3费 4/5 战吼：抽两张牌，冲锋"
        )
        self.assertFalse(fb_r_used)
        self.assertEqual(fb_rev.score, 5)

    async def test_true_false_full_lifecycle_and_independent_store(self):
        self.assertIs(parse_tf_vote("真"), True)
        self.assertIs(parse_tf_vote("一眼假！"), False)
        self.assertIsNone(parse_tf_vote("今晚吃啥"))

        cat = _sample_catalog_for_v2()
        obscure = select_obscure_candidates(cat)
        self.assertGreaterEqual(len(obscure), 2)

        # Rule fallback tamper guarantees fake card differs from real card
        ctx_no_llm = FakeContext(provider_id=None)
        donor = cat[1006]
        fake_ch = await generate_true_false_challenge(
            ctx_no_llm, "u:1", donor, is_real=False, rng=random.Random(3)
        )
        self.assertFalse(fake_ch.is_real)
        real_ch = await generate_true_false_challenge(
            ctx_no_llm, "u:1", donor, is_real=True, rng=random.Random(3)
        )
        self.assertTrue(real_ch.is_real)
        self.assertNotEqual(fake_ch.display_spec, real_ch.display_spec)

        # End-to-end /真假卡 -> silent votes -> /开奖 -> TrueFalseStore persistence
        with tempfile.TemporaryDirectory() as tmp:
            set_stub_data_dir(Path(tmp))
            plugin = JimiHearthstone(
                ctx_no_llm,
                {"true_false": {"enabled": True, "vote_seconds": 30, "cooldown_seconds": 0}},
            )

            async def fake_cat(locale="zhCN"):
                return cat

            async def fake_art(cid, resolution=512):
                return make_test_jpeg((80, 130, 140), (512, 512))

            async def fake_img(cid, resolution=512):
                return make_test_png((80, 130, 140), (256, 360))

            plugin.data.catalog = fake_cat
            plugin.data.card_artwork = fake_art
            plugin.data.card_image = fake_img

            ev_start = FakeEvent("/真假卡", group_id="9001", sender_id="u1", sender_name="房主")
            r_start = await collect_gen(plugin.start_true_false(ev_start))
            self.assertEqual(r_start[0][0], "chain")
            self.assertIsInstance(r_start[0][1][1], Image)

            tf_session = next(iter(plugin._tf_sessions.values()))
            correct_word = "真" if tf_session.challenge.is_real else "假"
            wrong_word = "假" if tf_session.challenge.is_real else "真"

            # Silent votes stop event and produce no spam reply
            ev_v1 = FakeEvent(correct_word, group_id="9001", sender_id="u1", sender_name="火眼玩家")
            ev_v2 = FakeEvent(wrong_word, group_id="9001", sender_id="u2", sender_name="翻车玩家")
            self.assertEqual(await collect_gen(plugin.on_guess_message(ev_v1)), [])
            self.assertEqual(await collect_gen(plugin.on_guess_message(ev_v2)), [])
            self.assertTrue(ev_v1.stopped)
            self.assertTrue(ev_v2.stopped)

            # Non-starter blocked from settling within 8 seconds
            ev_early = FakeEvent("/开奖", group_id="9001", sender_id="u2", sender_name="翻车玩家")
            r_early = await collect_gen(plugin.settle_true_false_now(ev_early))
            self.assertIn("不到 8 秒", r_early[0][1])

            # Starter settles immediately
            ev_open = FakeEvent("/开奖", group_id="9001", sender_id="u1", sender_name="房主")
            r_open = await collect_gen(plugin.settle_true_false_now(ev_open))
            self.assertEqual(r_open[0][0], "chain")
            reveal_text = r_open[0][1][0].text
            self.assertIn("答案揭晓", reveal_text)
            self.assertIn("火眼玩家", reveal_text)
            self.assertIn("翻车玩家", reveal_text)

            # Verify TrueFalseStore persisted independently (NOT in guess leaderboard)
            top_tf = await plugin._tf_store.top_players("9001")
            self.assertEqual(len(top_tf), 2)
            self.assertEqual(top_tf[0].name, "火眼玩家")
            self.assertEqual(top_tf[0].correct, 1)
            self.assertEqual(await plugin._guess_store.top_players("9001"), [])

            await plugin.terminate()

    async def test_deck_roast_audit_and_menu_render(self):
        cat = _sample_catalog_for_v2()
        cards_list = [(1001, 1), (1002, 1), (1003, 1), (1004, 1), (1005, 1)] + [
            (2000 + i, 1) for i in range(25)
        ]
        deck = Deck(
            title="宇宙针对术",
            cards=cards_list,
            heroes=[893],
            format="狂野",
            sideboards=[(1004, 1, 1001)],
        )
        audit = audit_deck(deck, cat)
        self.assertEqual(audit.main_count, 30)
        self.assertEqual(audit.sideboard_count, 1)
        self.assertTrue(audit.is_highlander)
        self.assertTrue(audit.is_renathal)
        self.assertEqual(audit.legendary_count, 3)
        self.assertEqual(audit.epic_count, 1)
        self.assertIn("老雷诺", audit.tech_cards)
        self.assertIn("脏鼠", audit.tech_cards)
        self.assertIn("蛇软", audit.tech_cards)
        self.assertIn("塞布", audit.tech_cards)
        self.assertGreater(audit.total_dust, 5000)

        # Deterministic roast fallback & formatting
        ctx_no_llm = FakeContext(provider_id=None)
        roast_text, used_llm = await generate_deck_roast(ctx_no_llm, "u:1", audit)
        self.assertFalse(used_llm)
        msg = format_deck_roast_message(audit, roast_text)
        self.assertIn("宇宙针对术", msg)
        self.assertIn("40王子/宇宙", msg)

        # /炉石 menu card render + text fallback + disabled module badge
        s_partial = Settings.from_config({"pack_sim": {"enabled": False}})
        menu_png = render_help_menu(s_partial)
        self.assertTrue(menu_png.startswith(b"\x89PNG"))
        menu_txt = format_help_menu_text(s_partial)
        self.assertIn("/开包 [系列/最新/经典/金包] [已关]", menu_txt)
        self.assertNotIn("/下傻龙 [法术数] [已关]", menu_txt)

    async def test_disabled_switches_and_terminate_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            set_stub_data_dir(Path(tmp))
            ctx = FakeContext()
            plugin = JimiHearthstone(
                ctx,
                {
                    "pack_sim": {"enabled": False},
                    "yogg_cinema": {"enabled": False},
                    "diy_workshop": {"enabled": False},
                    "true_false": {"enabled": False},
                    "deck_roast": {"enabled": False},
                },
            )
            self.assertIn("已", (await collect_gen(plugin.open_one_pack(FakeEvent("/开包"))))[0][1])
            self.assertIn("已", (await collect_gen(plugin.yogg_solo(FakeEvent("/下傻龙"))))[0][1])
            self.assertIn("已", (await collect_gen(plugin.diy_make_card(FakeEvent("/造卡 梗"))))[0][1])
            self.assertIn("已", (await collect_gen(plugin.diy_rate_card(FakeEvent("/评卡 1费1/1"))))[0][1])
            self.assertIn("已", (await collect_gen(plugin.start_true_false(FakeEvent("/真假卡"))))[0][1])
            self.assertIn("已", (await collect_gen(plugin.roast_deck_cmd(FakeEvent("/锐评卡组 ABC"))))[0][1])

            # /炉石 still works and returns menu PNG
            help_res = await collect_gen(plugin.hearthstone_help(FakeEvent("/炉石")))
            self.assertEqual(help_res[0][0], "chain")
            self.assertIsInstance(help_res[0][1][0], Image)

            await plugin.terminate()
            self.assertTrue(plugin._terminated)
            self.assertEqual(len(plugin._cooldowns), 0)

    async def test_diy_and_roast_commands_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            set_stub_data_dir(Path(tmp))
            cat = _sample_catalog_for_v2()
            ctx = FakeContext(provider_id=None)
            plugin = JimiHearthstone(
                ctx,
                {
                    "diy_workshop": {"enabled": True, "cooldown_seconds": 0},
                    "deck_roast": {"enabled": True, "cooldown_seconds": 0},
                },
            )
            art = make_test_jpeg((150, 90, 50), (256, 256))

            async def fake_cat(locale="zhCN"):
                return cat

            async def fake_art(cid, resolution=512):
                return art

            async def fake_avatar(qq):
                return art if qq == "33333" else None

            plugin.data.catalog = fake_cat
            plugin.data.card_artwork = fake_art
            plugin.data.fetch_avatar = fake_avatar

            # /造卡 with @mention skipping bot self-id -> renders DIY card PNG
            ev_diy = FakeEvent(
                "/造卡 @机器人 @群友A 每次打牌必伏笔",
                sender_id="u1",
                sender_name="发起人",
                self_id="99999",
                components=[Plain("/造卡 "), At("99999", "机器人"), At("33333", "群友A"), Plain(" 每次打牌必伏笔")],
            )
            r_diy = await collect_gen(plugin.diy_make_card(ev_diy))
            self.assertEqual(r_diy[0][0], "chain")
            self.assertIsInstance(r_diy[0][1][0], Image)

            # /造卡 with avatar unavailable falls back to class artwork cleanly
            ev_diy_fb = FakeEvent("/造卡 保底40尘非酋", sender_id="44444", sender_name="路人甲")
            r_diy_fb = await collect_gen(plugin.diy_make_card(ev_diy_fb))
            self.assertEqual(r_diy_fb[0][0], "chain")
            self.assertIsInstance(r_diy_fb[0][1][0], Image)

            # /评卡 end-to-end renders review panel PNG
            ev_rate = FakeEvent("/评卡 3费 4/5 战士随从 战吼：抽两张牌", sender_id="u1", sender_name="发起人")
            r_rate = await collect_gen(plugin.diy_rate_card(ev_rate))
            self.assertEqual(r_rate[0][0], "chain")
            self.assertIsInstance(r_rate[0][1][0], Image)

            # /锐评卡组 with invalid code rejects cleanly
            ev_bad_deck = FakeEvent("/锐评卡组 NOT_A_DECK_CODE", sender_id="u1", sender_name="发起人")
            r_bad_deck = await collect_gen(plugin.roast_deck_cmd(ev_bad_deck))
            self.assertIn("无法识别卡组代码", r_bad_deck[0][1])

            await plugin.terminate()

    def test_hs_fonts_and_deck_mana_crystal_render(self):
        from PIL import Image as PILImage
        from astrbot_plugin_jimi_hearthstone.hs_fonts import (
            draw_hs_stat_number,
            load_belwe_font,
            load_body_font,
            load_mana_crystal,
            load_title_font,
            trim_artwork_letterbox,
        )
        from astrbot_plugin_jimi_hearthstone.render import render_deck

        self.assertIsNotNone(load_mana_crystal((46, 48)))
        self.assertEqual(load_belwe_font(32).getname()[0], "Belwe Bd BT")
        self.assertEqual(load_title_font(30).getname()[0], "AR LisuGB")
        self.assertEqual(load_body_font(24).getname()[0], "BlizzardGlobal")

        # Letterbox trimming removes white side strips cleanly
        padded = PILImage.new("RGB", (256, 256), (255, 255, 255))
        padded.paste(PILImage.new("RGB", (160, 256), (40, 80, 120)), (48, 0))
        trimmed = trim_artwork_letterbox(padded)
        self.assertLess(trimmed.width, 180)

        # 4x supersampled float-stroke numeral rendering (1/2/3 digits + clipped edge safety)
        canvas = PILImage.new("RGBA", (140, 140), (180, 140, 30, 255))
        draw_hs_stat_number(
            canvas,
            70,
            70,
            3,
            size=104,
            stroke_width=3.25,
            supersample=4,
            soft_shadow=True,
            soft_shadow_alpha=95,
            soft_shadow_radius=1.2,
            shadow_offset=(0, 1),
        )
        # Confirm both bright white glyph interior and dark black outline pixels exist
        pixels = list(canvas.getdata())
        self.assertTrue(any(r > 240 and g > 240 and b > 240 for r, g, b, _ in pixels))
        self.assertTrue(any(r < 25 and g < 25 and b < 25 for r, g, b, _ in pixels))

        # 2-digit and 3-digit scaling + out-of-bounds edge safety never crash
        tiny = PILImage.new("RGBA", (60, 56), (37, 34, 32, 255))
        draw_hs_stat_number(tiny, 29, 28, 10, size=38, stroke_width=1.75, supersample=4, soft_shadow=True)
        draw_hs_stat_number(tiny, 2, 2, 100, size=38, stroke_width=1.75, supersample=4, soft_shadow=True)
        self.assertEqual(tiny.size, (60, 56))

        cat = _sample_catalog_for_v2()
        deck = Deck(
            title="法力水晶测试卡组",
            cards=[(1001, 1), (1002, 1), (1003, 2), (1004, 2)],
            heroes=[893],
            format="狂野",
            sideboards=[(1005, 1, 1001)],
        )
        png = render_deck(deck, cat, {})
        self.assertTrue(png.startswith(b"\x89PNG"))

    async def test_command_aliases_registration_uniqueness_and_usage(self):
        # 1. Verify expected aliases on all query & help commands
        self.assertEqual(JimiHearthstone.hearthstone_help._cmd_name, "炉石")
        self.assertEqual(set(JimiHearthstone.hearthstone_help._cmd_aliases), {"炉石帮助", "炉石菜单"})
        self.assertEqual(JimiHearthstone.deck_image._cmd_name, "炉石卡组")
        self.assertEqual(set(JimiHearthstone.deck_image._cmd_aliases), {"查卡组", "看卡组", "解析卡组"})
        self.assertEqual(JimiHearthstone.card_image._cmd_name, "炉石单卡")
        self.assertEqual(set(JimiHearthstone.card_image._cmd_aliases), {"查卡", "查单卡", "单卡", "搜卡"})
        self.assertEqual(JimiHearthstone.recent_decks._cmd_name, "炉石卡组榜")
        self.assertEqual(set(JimiHearthstone.recent_decks._cmd_aliases), {"卡组榜", "查卡组榜"})

        # 2. Assert global uniqueness across ALL command names and aliases (zero collisions)
        seen = {}
        for attr_name in dir(JimiHearthstone):
            member = getattr(JimiHearthstone, attr_name)
            cmd_name = getattr(member, "_cmd_name", None)
            if not cmd_name:
                continue
            for token in (cmd_name, *getattr(member, "_cmd_aliases", ())):
                self.assertNotIn(
                    token,
                    seen,
                    f"Command/alias collision: '{token}' used by both {seen.get(token)} and {attr_name}",
                )
                seen[token] = attr_name
        self.assertGreaterEqual(len(seen), 35)

        # 3. Verify command_body extraction & end-to-end execution with new aliases
        self.assertEqual(command_body(FakeEvent("/查卡 雷诺·杰克逊")), "雷诺·杰克逊")
        self.assertEqual(command_body(FakeEvent("/查单卡 Reno Jackson")), "Reno Jackson")
        self.assertEqual(command_body(FakeEvent("/查卡组 AAEBAf0GAA==")), "AAEBAf0GAA==")
        self.assertEqual(
            command_body(FakeEvent("/查卡组\n### 术士\nAAEBAf0GAA==")),
            "### 术士\nAAEBAf0GAA==",
        )

        # Empty-arg usage hints & menu text include primary short aliases and synced version
        menu_txt = format_help_menu_text(Settings.from_config({}))
        self.assertIn("v2.0.4", menu_txt)
        self.assertIn("/查卡", menu_txt)
        self.assertIn("/查卡组", menu_txt)
        self.assertIn("/卡组榜", menu_txt)

        with tempfile.TemporaryDirectory() as tmp:
            set_stub_data_dir(Path(tmp))
            cat = _sample_catalog_for_v2()
            plugin = JimiHearthstone(FakeContext(), {})
            card_png = make_test_png((70, 120, 180), (256, 360))

            async def fake_cat(locale="zhCN"):
                return cat

            async def fake_img(cid, resolution=512):
                return card_png

            plugin.data.catalog = fake_cat
            plugin.data.card_image = fake_img

            r_empty_card = await collect_gen(plugin.card_image(FakeEvent("/查卡")))
            self.assertIn("/查卡", r_empty_card[0][1])

            r_empty_deck = await collect_gen(plugin.deck_image(FakeEvent("/查卡组")))
            self.assertIn("/查卡组", r_empty_deck[0][1])

            r_card = await collect_gen(plugin.card_image(FakeEvent("/查单卡 雷诺·杰克逊")))
            self.assertEqual(r_card[0][0], "chain")
            self.assertIsInstance(r_card[0][1][0], Image)

            await plugin.terminate()


if __name__ == "__main__":
    unittest.main()
