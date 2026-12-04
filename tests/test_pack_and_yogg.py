import random
import tempfile
import unittest
from pathlib import Path

from tests._astrbot_stub import (
    At,
    FakeContext,
    FakeEvent,
    Image,
    Plain,
    collect_gen,
    install_stubs,
    make_test_jpeg,
    make_test_png,
    set_stub_data_dir,
)

install_stubs()

from astrbot_plugin_jimi_hearthstone.fun_store import PackPityStore, PityState
from astrbot_plugin_jimi_hearthstone.hearthstone_data import Card
from astrbot_plugin_jimi_hearthstone.main import JimiHearthstone
from astrbot_plugin_jimi_hearthstone.pack_render import (
    render_five_packs,
    render_single_pack,
)
from astrbot_plugin_jimi_hearthstone.pack_sim import (
    build_packable_pools,
    format_luck_report,
    open_packs,
    resolve_pack_selection,
)
from astrbot_plugin_jimi_hearthstone.yogg_render import (
    render_yogg_duel_report,
    render_yogg_solo_report,
)
from astrbot_plugin_jimi_hearthstone.yogg_sim import (
    _SideState,
    _YoggState,
    _cast_one_spell,
    collect_yogg_spells,
    extract_transform_outcome,
    infer_spell_target_scope,
    simulate_yogg_duel,
    simulate_yogg_solo,
)


def _mock_pack_catalog():
    catalog = {}
    dbf = 100
    for set_code in ("BE", "EXPERT1", "EMERALD_DREAM"):
        for rar, count in (("COMMON", 8), ("RARE", 5), ("EPIC", 4), ("LEGENDARY", 3)):
            for i in range(count):
                dbf += 1
                catalog[dbf] = Card(
                    dbf_id=dbf,
                    id=f"{set_code}_{rar}_{i}",
                    name=f"{set_code}{rar}卡{i}",
                    cost=(i % 7) + 1,
                    rarity=rar,
                    card_class="MAGE",
                    card_type="MINION",
                    card_set=set_code,
                    collectible=True,
                    attack=3,
                    health=4,
                    text="<b>战吼：</b>抽一张牌。",
                )
    return catalog


def _mock_spell_catalog():
    spells = [
        Card(id="SP_PYRO", dbf_id=1, name="炎爆术", cost=10, card_class="MAGE", rarity="EPIC", collectible=True, card_set="EXPERT1", card_type="SPELL", text="造成10点伤害。"),
        Card(id="SP_POLY", dbf_id=2, name="变形术", cost=4, card_class="MAGE", rarity="FREE", collectible=True, card_set="EXPERT1", card_type="SPELL", text="使一个随从变形成为1/1的绵羊。"),
        Card(id="SP_ASTRAL", dbf_id=3, name="星界沟通", cost=4, card_class="DRUID", rarity="EPIC", collectible=True, card_set="TGT", card_type="SPELL", text="获得十个法力水晶。弃掉你的手牌。"),
        Card(id="SP_TWIST", dbf_id=4, name="扭曲虚空", cost=8, card_class="WARLOCK", rarity="EPIC", collectible=True, card_set="EXPERT1", card_type="SPELL", text="消灭所有随从。"),
        Card(id="SP_HEAL", dbf_id=5, name="强效治疗药水", cost=4, card_class="PRIEST", rarity="RARE", collectible=True, card_set="GANGS", card_type="SPELL", text="为一名友方角色恢复12点生命值。"),
        Card(id="SP_ARMOR", dbf_id=6, name="盾牌格挡", cost=3, card_class="WARRIOR", rarity="COMMON", collectible=True, card_set="EXPERT1", card_type="SPELL", text="获得5点护甲值。抽一张牌。"),
        Card(id="SP_DRAW", dbf_id=7, name="疾跑", cost=5, card_class="ROGUE", rarity="COMMON", collectible=True, card_set="EXPERT1", card_type="SPELL", text="抽四张牌。"),
        Card(id="SP_AOE", dbf_id=8, name="烈焰风暴", cost=7, card_class="MAGE", rarity="COMMON", collectible=True, card_set="EXPERT1", card_type="SPELL", text="对所有敌方随从造成5点伤害。"),
        Card(id="SP_HELL", dbf_id=9, name="地狱烈焰", cost=4, card_class="WARLOCK", rarity="COMMON", collectible=True, card_set="EXPERT1", card_type="SPELL", text="对所有角色造成3点伤害。"),
        Card(id="SP_SECRET", dbf_id=10, name="法术反制", cost=3, card_class="MAGE", rarity="RARE", collectible=True, card_set="EXPERT1", card_type="SPELL", text="<b>奥秘：</b>反制对手施放的法术。", mechanics=("SECRET",)),
    ]
    return {c.dbf_id: c for c in spells}


class TestPackAndYogg(unittest.IsolatedAsyncioTestCase):
    def test_pack_blizzard_pity_guarantees(self):
        cat = _mock_pack_catalog()
        pools = build_packable_pools(cat)
        self.assertIn("BE", pools)
        self.assertIn("EXPERT1", pools)

        sel, err = resolve_pack_selection(["经典", "金包"], pools)
        self.assertIsNone(err)
        self.assertEqual(sel[0], "EXPERT1")
        self.assertTrue(sel[2])

        # 1. Every single pack guarantees 5 cards and at least 1 Rare+
        rng = random.Random(42)
        pity = PityState()
        first_ten_hit = False
        for _ in range(10):
            batch = open_packs(
                set_code="BE",
                set_name="黑暗帝国的统治",
                pool=pools["BE"],
                pity=pity,
                count=1,
                rng=rng,
            )
            pack = batch.packs[0]
            self.assertEqual(len(pack.cards), 5)
            self.assertTrue(any(c.rarity in {"RARE", "EPIC", "LEGENDARY"} for c in pack.cards))
            if pack.hit_legendary:
                first_ten_hit = True
            pity = batch.new_pity
        # 2. Guaranteed Legendary within first 10 packs
        self.assertTrue(first_ten_hit)
        self.assertTrue(pity.first_ten_done)

        # 3. 40-pack hard pity guarantee (at since_legendary == 39, next pack MUST be Legendary)
        hard_pity_state = PityState(total_opened=49, first_ten_done=True, since_legendary=39, since_epic=0)
        batch_hard = open_packs(
            set_code="BE",
            set_name="黑暗帝国的统治",
            pool=pools["BE"],
            pity=hard_pity_state,
            count=1,
            rng=random.Random(1),
        )
        self.assertTrue(batch_hard.packs[0].hit_legendary)
        self.assertTrue(batch_hard.packs[0].hit_pity_legendary)
        self.assertEqual(batch_hard.new_pity.since_legendary, 0)

        # 4. 10-pack Epic hard pity guarantee
        epic_pity_state = PityState(total_opened=20, first_ten_done=True, since_legendary=0, since_epic=9)
        batch_epic = open_packs(
            set_code="BE",
            set_name="黑暗帝国的统治",
            pool=pools["BE"],
            pity=epic_pity_state,
            count=1,
            rng=random.Random(2),
        )
        self.assertGreaterEqual(batch_epic.epics, 1)
        self.assertEqual(batch_epic.new_pity.since_epic, 0)

        # 5. Golden pack produces all golden/signature cards & distinct pity_key
        gold_batch = open_packs(
            set_code="BE",
            set_name="黑暗帝国的统治",
            pool=pools["BE"],
            pity=PityState(),
            count=5,
            is_golden_pack=True,
            rng=random.Random(7),
        )
        self.assertEqual(gold_batch.pity_key, "GOLD:BE")
        for p in gold_batch.packs:
            self.assertTrue(all(c.is_golden or c.is_signature for c in p.cards))

    def test_pack_render_single_and_five(self):
        cat = _mock_pack_catalog()
        pools = build_packable_pools(cat)
        sample_png = make_test_png((70, 110, 180), (256, 360))
        img_map = {c.id: sample_png for c in cat.values()}

        b1 = open_packs(
            set_code="BE",
            set_name="黑暗帝国的统治",
            pool=pools["BE"],
            pity=PityState(total_opened=9, first_ten_done=False, since_legendary=9),
            count=1,
            rng=random.Random(11),
        )
        png1 = render_single_pack("测试玩家", b1, img_map)
        self.assertTrue(png1.startswith(b"\x89PNG"))

        b5 = open_packs(
            set_code="EXPERT1",
            set_name="经典",
            pool=pools["EXPERT1"],
            pity=PityState(),
            count=5,
            is_golden_pack=True,
            rng=random.Random(22),
        )
        png5 = render_five_packs("测试玩家", b5, img_map)
        self.assertTrue(png5.startswith(b"\x89PNG"))

    async def test_pack_store_persistence_and_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            set_stub_data_dir(Path(tmp))
            store = PackPityStore(Path(tmp))
            await store.update_after_open(
                user_id="u100",
                display_name="欧皇一号",
                pity_key="BE",
                new_pity=PityState(total_opened=5, first_ten_done=True, since_legendary=2, since_epic=1),
                packs_opened=5,
                total_dust=1200,
                legendaries=1,
                golden_legendaries=0,
                signatures=0,
                epics=2,
                best_pack_dust=520,
            )
            # Reload from disk in fresh instance
            store2 = PackPityStore(Path(tmp))
            prof = await store2.get_profile("u100")
            self.assertIsNotNone(prof)
            self.assertEqual(prof.total_packs, 5)
            self.assertEqual(prof.legendaries, 1)
            report = format_luck_report(prof, "欧皇一号")
            self.assertIn("欧皇一号", report)
            self.assertIn("累计开包：5 包", report)

            # End-to-end plugin commands
            ctx = FakeContext()
            plugin = JimiHearthstone(ctx, {"pack_sim": {"enabled": True, "cooldown_seconds": 10}})
            cat = _mock_pack_catalog()
            sample_png = make_test_png((90, 120, 170), (256, 360))

            async def fake_cat(locale="zhCN"):
                return cat

            async def fake_img(cid, resolution=256):
                return sample_png

            plugin.data.catalog = fake_cat
            plugin.data.card_image = fake_img

            # Invalid arg should NOT trigger cooldown
            ev_bad = FakeEvent("/开包 不存在的扩展包", sender_id="u200", sender_name="小明")
            res_bad = await collect_gen(plugin.open_one_pack(ev_bad))
            self.assertIn("未找到扩展包", res_bad[0][1])

            # Valid /开包 succeeds
            ev_ok = FakeEvent("/开包 最新", sender_id="u200", sender_name="小明")
            res_ok = await collect_gen(plugin.open_one_pack(ev_ok))
            self.assertEqual(res_ok[0][0], "chain")
            self.assertIsInstance(res_ok[0][1][0], Image)

            # Immediate second call triggers cooldown
            ev_cd = FakeEvent("/五连抽", sender_id="u200", sender_name="小明")
            res_cd = await collect_gen(plugin.open_five_packs(ev_cd))
            self.assertIn("开包手速太快啦", res_cd[0][1])

            # /欧非鉴定 shows updated profile
            ev_rep = FakeEvent("/欧非鉴定", sender_id="u200", sender_name="小明")
            res_rep = await collect_gen(plugin.pack_luck_report(ev_rep))
            self.assertIn("累计开包：1 包", res_rep[0][1])

            await plugin.terminate()

    def test_yogg_targeting_scopes_and_dynamic_polymorph(self):
        # 1. Quests excluded from Yogg pool
        quest_card = Card(
            id="Q_1", dbf_id=901, name="开进码头", cost=1, card_class="WARRIOR",
            rarity="LEGENDARY", collectible=True, card_set="STORMWIND", card_type="SPELL",
            text="任务线：使用三张海盗牌。奖励：抽一张武器牌。", mechanics=("QUEST",),
        )
        cat = _mock_spell_catalog()
        cat[901] = quest_card
        self.assertNotIn(quest_card, collect_yogg_spells(cat))

        # 2. Target scope inference sanity checks
        self.assertEqual(infer_spell_target_scope("消灭一个敌方随从。"), "ENEMY_MINION")
        self.assertEqual(infer_spell_target_scope("对一个随从造成$25点伤害。"), "ANY_MINION")
        self.assertEqual(infer_spell_target_scope("对敌方英雄造成$5点伤害。"), "ENEMY_HERO")
        self.assertEqual(infer_spell_target_scope("为你的英雄恢复#8点生命值。"), "SELF_HERO")
        self.assertEqual(infer_spell_target_scope("对所有敌方随从造成$5点伤害。"), "AOE_ENEMY_MINIONS")
        self.assertEqual(infer_spell_target_scope("造成$6点伤害，分配到生命值最低的敌人身上。"), "RANDOM_ENEMIES")

        # 3. Enemy-only spells fizzle on empty enemy board and NEVER harm caster or Yogg
        assassinate = Card(
            id="SP_ASS", dbf_id=501, name="刺杀", cost=4, card_class="ROGUE",
            rarity="FREE", collectible=True, card_set="CORE", card_type="SPELL",
            text="消灭一个敌方随从。",
        )
        devolve = Card(
            id="SP_DEV", dbf_id=502, name="衰变", cost=2, card_class="SHAMAN",
            rarity="RARE", collectible=True, card_set="GANGS", card_type="SPELL",
            text="随机将所有\n敌方随从变形成为法力值消耗减少（1）点的随从。",
        )
        barrage = Card(
            id="SP_BAR", dbf_id=503, name="迅疾连射", cost=4, card_class="HUNTER",
            rarity="RARE", collectible=True, card_set="WW", card_type="SPELL",
            text="造成$6点伤害，分配到生命值最低的敌人身上。",
        )
        c_empty = _SideState("导演", hp=20, board=2, hand=5, deck=12)
        o_empty = _SideState("对手", hp=20, board=0, hand=5, deck=12)
        y_empty = _YoggState(alive=True, hp=5, max_hp=5)
        log_fizzle = _cast_one_spell(assassinate, c_empty, o_empty, y_empty, random.Random(1), "#1", 1)
        self.assertEqual(log_fizzle.tag, "目标落空")
        self.assertTrue(y_empty.alive)

        for sp in (assassinate, devolve, barrage):
            for seed in range(25):
                c = _SideState("导演", hp=20, board=2, hand=5, deck=12)
                o = _SideState("对手", hp=20, board=2, hand=5, deck=12)
                y = _YoggState(alive=True, hp=5, max_hp=5)
                _cast_one_spell(sp, c, o, y, random.Random(seed), "#1", 1)
                self.assertTrue(y.alive and y.hp == 5)
                self.assertEqual(c.hp, 20)

        # 4. Minion-only spell NEVER hits hero face; fixed hero spells always hit exact hero
        flame_lance = Card(
            id="SP_FL", dbf_id=504, name="炎枪术", cost=5, card_class="MAGE",
            rarity="COMMON", collectible=True, card_set="TGT", card_type="SPELL",
            text="对一个随从造成$25点伤害。",
        )
        mind_blast = Card(
            id="SP_MB", dbf_id=505, name="心灵震爆", cost=2, card_class="PRIEST",
            rarity="FREE", collectible=True, card_set="LEGACY", card_type="SPELL",
            text="对敌方英雄造成$5点伤害。",
        )
        raise_dead = Card(
            id="SP_RD", dbf_id=506, name="亡者复生", cost=0, card_class="WARLOCK",
            rarity="COMMON", collectible=True, card_set="SCH", card_type="SPELL",
            text="对你的英雄造成$3点伤害。将两个在本局对战中死亡的友方随从移回你的手牌。",
        )
        for seed in range(25):
            c = _SideState("导演", hp=20, board=2, hand=5, deck=12)
            o = _SideState("对手", hp=20, board=2, hand=5, deck=12)
            y = _YoggState(alive=True, hp=5, max_hp=5)
            _cast_one_spell(flame_lance, c, o, y, random.Random(seed), "#1", 1)
            self.assertEqual(c.hp, 20)
            self.assertEqual(o.hp, 20)

        c_mb, o_mb, y_mb = _SideState("导演", hp=20), _SideState("对手", hp=20), _YoggState()
        _cast_one_spell(mind_blast, c_mb, o_mb, y_mb, random.Random(1), "#1", 1)
        self.assertEqual((c_mb.hp, o_mb.hp), (20, 15))
        _cast_one_spell(raise_dead, c_mb, o_mb, y_mb, random.Random(1), "#2", 2)
        self.assertEqual((c_mb.hp, o_mb.hp), (17, 15))

        # 5. Friendly-only heal NEVER heals opponent
        greater_heal = cat[5]  # 强效治疗药水
        for seed in range(25):
            c = _SideState("导演", hp=15, board=2, hand=5, deck=12)
            o = _SideState("对手", hp=15, board=2, hand=5, deck=12)
            y = _YoggState(alive=True, hp=3, max_hp=5)
            _cast_one_spell(greater_heal, c, o, y, random.Random(seed), "#1", 1)
            self.assertEqual(o.hp, 15)

        # 6. Dynamic transform outcomes per actual card effect (NO hardcoded frog/sheep!)
        boar = Card(
            id="AT_005", dbf_id=507, name="变形术：野猪", cost=3, card_class="MAGE",
            rarity="RARE", collectible=True, card_set="TGT", card_type="SPELL",
            text="使一个随从变形成为一个4/2并具有冲锋的野猪。",
        )
        rag_tf = Card(
            id="ETC_362", dbf_id=508, name="跳吧，虫子！", cost=5, card_class="SHAMAN",
            rarity="EPIC", collectible=True, card_set="ETC", card_type="SPELL",
            text="将一个随从变形成为炎魔之王拉格纳罗斯。过载：（2）",
        )
        hex_card = Card(
            id="EX1_246", dbf_id=509, name="妖术", cost=3, card_class="SHAMAN",
            rarity="FREE", collectible=True, card_set="CORE", card_type="SPELL",
            text="使一个随从变形成为一只0/1并具有嘲讽的青蛙。",
        )
        murloc_plague = Card(
            id="ULD_172", dbf_id=510, name="鱼人之灾祸", cost=3, card_class="SHAMAN",
            rarity="EPIC", collectible=True, card_set="ULD", card_type="SPELL",
            text="随机将所有随从变形成为鱼人。",
        )
        poly_secret = Card(
            id="CFM_620", dbf_id=511, name="变形药水", cost=3, card_class="MAGE",
            rarity="RARE", collectible=True, card_set="GANGS", card_type="SPELL",
            text="<b>奥秘：</b>在你的对手使用一张随从牌后，将其变形成为1/1的绵羊。",
            mechanics=("SECRET",),
        )
        meta = Card(
            id="BT_429", dbf_id=512, name="恶魔变形", cost=4, card_class="DEMONHUNTER",
            rarity="LEGENDARY", collectible=True, card_set="BT", card_type="SPELL",
            text="将你的英雄技能替换为“造成5点伤害。”使用两次后，换回原技能。",
        )
        self.assertEqual(extract_transform_outcome(boar.name, boar.text), ("4/2并具有冲锋的野猪", True))
        self.assertEqual(extract_transform_outcome(rag_tf.name, rag_tf.text), ("炎魔之王拉格纳罗斯", True))
        self.assertEqual(extract_transform_outcome(hex_card.name, hex_card.text), ("0/1并具有嘲讽的青蛙", True))
        self.assertEqual(extract_transform_outcome(murloc_plague.name, murloc_plague.text), ("随机鱼人", True))
        self.assertEqual(extract_transform_outcome(meta.name, meta.text)[1], False)

        # Boar hitting solo Yogg mentions boar, NOT frog/sheep!
        c1, o1, y1 = _SideState("导演", board=1), _SideState("对手", board=0), _YoggState()
        log_boar = _cast_one_spell(boar, c1, o1, y1, random.Random(1), "#1", 1)
        self.assertFalse(y1.alive)
        self.assertIn("野猪", log_boar.summary)
        self.assertNotIn("青蛙", log_boar.summary)
        self.assertNotIn("绵羊", log_boar.summary)

        # Ragnaros transform mentions Ragnaros!
        c2, o2, y2 = _SideState("导演", board=1), _SideState("对手", board=0), _YoggState()
        log_rag = _cast_one_spell(rag_tf, c2, o2, y2, random.Random(1), "#1", 1)
        self.assertFalse(y2.alive)
        self.assertIn("炎魔之王拉格纳罗斯", log_rag.summary)

        # Secret with 变形 and hero-power 恶魔变形 NEVER kill Yogg
        c3, o3, y3 = _SideState("导演", board=1), _SideState("对手", board=0), _YoggState()
        log_sec = _cast_one_spell(poly_secret, c3, o3, y3, random.Random(1), "#1", 1)
        self.assertTrue(y3.alive)
        self.assertEqual(log_sec.tag, "挂奥秘")
        log_meta = _cast_one_spell(meta, c3, o3, y3, random.Random(1), "#2", 2)
        self.assertTrue(y3.alive)
        self.assertEqual(log_meta.tag, "强化技能")

        # 7. Real 5-HP Yogg tracking across two 3-damage spells (地狱烈焰 twice kills 5-HP Yogg!)
        hellfire = cat[9]
        r_hell = simulate_yogg_solo([hellfire], requested_spells=5, player_name="导演", rng=random.Random(1))
        self.assertTrue(r_hell.ended_early)
        self.assertEqual(r_hell.actual_spells, 2)
        self.assertIn("2/5", r_hell.logs[0].summary)
        self.assertEqual(r_hell.logs[1].tag, "清场退场")

    async def test_yogg_solo_duel_and_commands(self):
        cat = _mock_spell_catalog()
        spells = collect_yogg_spells(cat)
        self.assertEqual(len(spells), 10)

        # Test Astral Communion empties hand
        astral = [cat[3]]
        r_astral = simulate_yogg_solo(astral, requested_spells=1, player_name="德鲁伊", rng=random.Random(1))
        self.assertEqual(r_astral.hand_count, 0)
        self.assertEqual(r_astral.logs[0].tag, "星界清空")

        # Test Twisting Nether kills Yogg immediately (early exit)
        nether = [cat[4]]
        r_nether = simulate_yogg_solo(nether, requested_spells=10, player_name="术士", rng=random.Random(1))
        self.assertTrue(r_nether.ended_early)
        self.assertEqual(r_nether.actual_spells, 1)

        # Full mixed solo + render with spell tiles and white-letterboxed avatar
        solo = simulate_yogg_solo(spells, requested_spells=12, player_name="导演", rng=random.Random(42))
        self.assertTrue(all(log.spell_id for log in solo.logs))

        # Construct a 256x256 JPEG with 48px solid white left/right bars like HearthstoneJSON OG_134
        from io import BytesIO
        from PIL import Image as PILImage
        padded_art = PILImage.new("RGB", (256, 256), (255, 255, 255))
        padded_art.paste(PILImage.new("RGB", (160, 256), (30, 95, 55)), (48, 0))
        buf = BytesIO()
        padded_art.save(buf, format="JPEG", quality=92)
        yogg_art = buf.getvalue()

        tile_png = make_test_png((170, 75, 45), (256, 59))
        spell_tiles = {s.id: tile_png for s in spells}
        solo_png = render_yogg_solo_report(solo, yogg_art, spell_tiles=spell_tiles)
        self.assertTrue(solo_png.startswith(b"\x89PNG"))
        # Verify top-left avatar interior edge (pad+18+6, 38+48) is green, NOT white letterbox!
        with PILImage.open(BytesIO(solo_png)) as rendered:
            r_px, g_px, b_px = rendered.getpixel((26 + 18 + 6, 38 + 48))
            self.assertLess(r_px, 120)
            self.assertGreater(g_px, r_px)

        # Full PVP duel + render with spell tiles
        duel = simulate_yogg_duel(spells, "张三", "李四", rng=random.Random(99))
        self.assertIn(duel.winner, {"p1", "p2", "draw"})
        self.assertGreater(duel.total_spells, 0)
        self.assertTrue(all(log.spell_id for log in duel.logs))
        av1 = make_test_jpeg((140, 70, 70), (200, 200))
        av2 = make_test_jpeg((70, 90, 150), (200, 200))
        duel_png = render_yogg_duel_report(duel, av1, av2, spell_tiles=spell_tiles)
        self.assertTrue(duel_png.startswith(b"\x89PNG"))

        # End-to-end /下傻龙 and /傻龙决斗 with @ target skipping bot self ID
        with tempfile.TemporaryDirectory() as tmp:
            set_stub_data_dir(Path(tmp))
            ctx = FakeContext()
            plugin = JimiHearthstone(ctx, {"yogg_cinema": {"enabled": True, "cooldown_seconds": 0}})

            async def fake_cat(locale="zhCN"):
                return cat

            async def fake_art(cid, resolution=256):
                return yogg_art

            async def fake_tiles(ids):
                return {cid: tile_png for cid in ids}

            async def fake_avatar(qq):
                return av1 if qq else None

            plugin.data.catalog = fake_cat
            plugin.data.card_artwork = fake_art
            plugin.data.tiles = fake_tiles
            plugin.data.fetch_avatar = fake_avatar

            ev_solo = FakeEvent("/下傻龙 8", sender_id="u1", sender_name="张三")
            r_solo = await collect_gen(plugin.yogg_solo(ev_solo))
            self.assertEqual(r_solo[0][0], "chain")
            self.assertIsInstance(r_solo[0][1][0], Image)

            ev_duel = FakeEvent(
                "/傻龙决斗 @bot @李四",
                sender_id="u1",
                sender_name="张三",
                self_id="99999",
                components=[Plain("/傻龙决斗 "), At("99999", "机器人"), At("22222", "李四")],
            )
            r_duel = await collect_gen(plugin.yogg_duel(ev_duel))
            self.assertEqual(r_duel[0][0], "chain")
            self.assertIsInstance(r_duel[0][1][0], Image)

            # Self-duel rejected
            ev_self = FakeEvent(
                "/傻龙决斗 @张三",
                sender_id="u1",
                sender_name="张三",
                components=[Plain("/傻龙决斗 "), At("u1", "张三")],
            )
            r_self = await collect_gen(plugin.yogg_duel(ev_self))
            self.assertIn("不能跟自己决斗", r_self[0][1])

            await plugin.terminate()

    def test_yogg_targeting_scopes_and_dynamic_polymorph(self):
        # 1. Quests excluded from Yogg pool
        quest_card = Card(
            id="Q_1", dbf_id=901, name="开进码头", cost=1, card_class="WARRIOR",
            rarity="LEGENDARY", collectible=True, card_set="STORMWIND", card_type="SPELL",
            text="任务线：使用三张海盗牌。奖励：抽一张武器牌。", mechanics=("QUEST",),
        )
        cat = _mock_spell_catalog()
        cat[901] = quest_card
        self.assertNotIn(quest_card, collect_yogg_spells(cat))

        # 2. Target scope inference sanity checks
        self.assertEqual(infer_spell_target_scope("消灭一个敌方随从。"), "ENEMY_MINION")
        self.assertEqual(infer_spell_target_scope("对一个随从造成$25点伤害。"), "ANY_MINION")
        self.assertEqual(infer_spell_target_scope("对敌方英雄造成$5点伤害。"), "ENEMY_HERO")
        self.assertEqual(infer_spell_target_scope("为你的英雄恢复#8点生命值。"), "SELF_HERO")
        self.assertEqual(infer_spell_target_scope("对所有敌方随从造成$5点伤害。"), "AOE_ENEMY_MINIONS")
        self.assertEqual(infer_spell_target_scope("造成$6点伤害，分配到生命值最低的敌人身上。"), "RANDOM_ENEMIES")

        # 3. Enemy-only spells fizzle on empty enemy board and NEVER harm caster or Yogg
        assassinate = Card(
            id="SP_ASS", dbf_id=501, name="刺杀", cost=4, card_class="ROGUE",
            rarity="FREE", collectible=True, card_set="CORE", card_type="SPELL",
            text="消灭一个敌方随从。",
        )
        devolve = Card(
            id="SP_DEV", dbf_id=502, name="衰变", cost=2, card_class="SHAMAN",
            rarity="RARE", collectible=True, card_set="GANGS", card_type="SPELL",
            text="随机将所有\n敌方随从变形成为法力值消耗减少（1）点的随从。",
        )
        barrage = Card(
            id="SP_BAR", dbf_id=503, name="迅疾连射", cost=4, card_class="HUNTER",
            rarity="RARE", collectible=True, card_set="WW", card_type="SPELL",
            text="造成$6点伤害，分配到生命值最低的敌人身上。",
        )
        c_empty = _SideState("导演", hp=20, board=2, hand=5, deck=12)
        o_empty = _SideState("对手", hp=20, board=0, hand=5, deck=12)
        y_empty = _YoggState(alive=True, hp=5, max_hp=5)
        log_fizzle = _cast_one_spell(assassinate, c_empty, o_empty, y_empty, random.Random(1), "#1", 1)
        self.assertEqual(log_fizzle.tag, "目标落空")
        self.assertTrue(y_empty.alive)

        for sp in (assassinate, devolve, barrage):
            for seed in range(25):
                c = _SideState("导演", hp=20, board=2, hand=5, deck=12)
                o = _SideState("对手", hp=20, board=2, hand=5, deck=12)
                y = _YoggState(alive=True, hp=5, max_hp=5)
                _cast_one_spell(sp, c, o, y, random.Random(seed), "#1", 1)
                self.assertTrue(y.alive and y.hp == 5)
                self.assertEqual(c.hp, 20)

        # 4. Minion-only spell NEVER hits hero face; fixed hero spells always hit exact hero
        flame_lance = Card(
            id="SP_FL", dbf_id=504, name="炎枪术", cost=5, card_class="MAGE",
            rarity="COMMON", collectible=True, card_set="TGT", card_type="SPELL",
            text="对一个随从造成$25点伤害。",
        )
        mind_blast = Card(
            id="SP_MB", dbf_id=505, name="心灵震爆", cost=2, card_class="PRIEST",
            rarity="FREE", collectible=True, card_set="LEGACY", card_type="SPELL",
            text="对敌方英雄造成$5点伤害。",
        )
        raise_dead = Card(
            id="SP_RD", dbf_id=506, name="亡者复生", cost=0, card_class="WARLOCK",
            rarity="COMMON", collectible=True, card_set="SCH", card_type="SPELL",
            text="对你的英雄造成$3点伤害。将两个在本局对战中死亡的友方随从移回你的手牌。",
        )
        for seed in range(25):
            c = _SideState("导演", hp=20, board=2, hand=5, deck=12)
            o = _SideState("对手", hp=20, board=2, hand=5, deck=12)
            y = _YoggState(alive=True, hp=5, max_hp=5)
            _cast_one_spell(flame_lance, c, o, y, random.Random(seed), "#1", 1)
            self.assertEqual(c.hp, 20)
            self.assertEqual(o.hp, 20)

        c_mb, o_mb, y_mb = _SideState("导演", hp=20), _SideState("对手", hp=20), _YoggState()
        _cast_one_spell(mind_blast, c_mb, o_mb, y_mb, random.Random(1), "#1", 1)
        self.assertEqual((c_mb.hp, o_mb.hp), (20, 15))
        _cast_one_spell(raise_dead, c_mb, o_mb, y_mb, random.Random(1), "#2", 2)
        self.assertEqual((c_mb.hp, o_mb.hp), (17, 15))

        # 5. Friendly-only heal NEVER heals opponent
        greater_heal = cat[5]  # 强效治疗药水
        for seed in range(25):
            c = _SideState("导演", hp=15, board=2, hand=5, deck=12)
            o = _SideState("对手", hp=15, board=2, hand=5, deck=12)
            y = _YoggState(alive=True, hp=3, max_hp=5)
            _cast_one_spell(greater_heal, c, o, y, random.Random(seed), "#1", 1)
            self.assertEqual(o.hp, 15)

        # 6. Dynamic transform outcomes per actual card effect (NO hardcoded frog/sheep!)
        boar = Card(
            id="AT_005", dbf_id=507, name="变形术：野猪", cost=3, card_class="MAGE",
            rarity="RARE", collectible=True, card_set="TGT", card_type="SPELL",
            text="使一个随从变形成为一个4/2并具有冲锋的野猪。",
        )
        rag_tf = Card(
            id="ETC_362", dbf_id=508, name="跳吧，虫子！", cost=5, card_class="SHAMAN",
            rarity="EPIC", collectible=True, card_set="ETC", card_type="SPELL",
            text="将一个随从变形成为炎魔之王拉格纳罗斯。过载：（2）",
        )
        hex_card = Card(
            id="EX1_246", dbf_id=509, name="妖术", cost=3, card_class="SHAMAN",
            rarity="FREE", collectible=True, card_set="CORE", card_type="SPELL",
            text="使一个随从变形成为一只0/1并具有嘲讽的青蛙。",
        )
        murloc_plague = Card(
            id="ULD_172", dbf_id=510, name="鱼人之灾祸", cost=3, card_class="SHAMAN",
            rarity="EPIC", collectible=True, card_set="ULD", card_type="SPELL",
            text="随机将所有随从变形成为鱼人。",
        )
        poly_secret = Card(
            id="CFM_620", dbf_id=511, name="变形药水", cost=3, card_class="MAGE",
            rarity="RARE", collectible=True, card_set="GANGS", card_type="SPELL",
            text="<b>奥秘：</b>在你的对手使用一张随从牌后，将其变形成为1/1的绵羊。",
            mechanics=("SECRET",),
        )
        meta = Card(
            id="BT_429", dbf_id=512, name="恶魔变形", cost=4, card_class="DEMONHUNTER",
            rarity="LEGENDARY", collectible=True, card_set="BT", card_type="SPELL",
            text="将你的英雄技能替换为“造成5点伤害。”使用两次后，换回原技能。",
        )
        self.assertEqual(extract_transform_outcome(boar.name, boar.text), ("4/2并具有冲锋的野猪", True))
        self.assertEqual(extract_transform_outcome(rag_tf.name, rag_tf.text), ("炎魔之王拉格纳罗斯", True))
        self.assertEqual(extract_transform_outcome(hex_card.name, hex_card.text), ("0/1并具有嘲讽的青蛙", True))
        self.assertEqual(extract_transform_outcome(murloc_plague.name, murloc_plague.text), ("随机鱼人", True))
        self.assertEqual(extract_transform_outcome(meta.name, meta.text)[1], False)

        # Boar hitting solo Yogg mentions boar, NOT frog/sheep!
        c1, o1, y1 = _SideState("导演", board=1), _SideState("对手", board=0), _YoggState()
        log_boar = _cast_one_spell(boar, c1, o1, y1, random.Random(1), "#1", 1)
        self.assertFalse(y1.alive)
        self.assertIn("野猪", log_boar.summary)
        self.assertNotIn("青蛙", log_boar.summary)
        self.assertNotIn("绵羊", log_boar.summary)

        # Ragnaros transform mentions Ragnaros!
        c2, o2, y2 = _SideState("导演", board=1), _SideState("对手", board=0), _YoggState()
        log_rag = _cast_one_spell(rag_tf, c2, o2, y2, random.Random(1), "#1", 1)
        self.assertFalse(y2.alive)
        self.assertIn("炎魔之王拉格纳罗斯", log_rag.summary)

        # Secret with 变形 and hero-power 恶魔变形 NEVER kill Yogg
        c3, o3, y3 = _SideState("导演", board=1), _SideState("对手", board=0), _YoggState()
        log_sec = _cast_one_spell(poly_secret, c3, o3, y3, random.Random(1), "#1", 1)
        self.assertTrue(y3.alive)
        self.assertEqual(log_sec.tag, "挂奥秘")
        log_meta = _cast_one_spell(meta, c3, o3, y3, random.Random(1), "#2", 2)
        self.assertTrue(y3.alive)
        self.assertEqual(log_meta.tag, "强化技能")

        # 7. Real 5-HP Yogg tracking across two 3-damage spells (地狱烈焰 twice kills 5-HP Yogg!)
        hellfire = cat[9]
        r_hell = simulate_yogg_solo([hellfire], requested_spells=5, player_name="导演", rng=random.Random(1))
        self.assertTrue(r_hell.ended_early)
        self.assertEqual(r_hell.actual_spells, 2)
        self.assertIn("2/5", r_hell.logs[0].summary)
        self.assertEqual(r_hell.logs[1].tag, "清场退场")


if __name__ == "__main__":
    unittest.main()
