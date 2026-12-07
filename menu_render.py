from io import BytesIO
from typing import List, Tuple

from PIL import Image, ImageDraw, ImageFont

from .render import fit_text, font_path
from .settings import Settings

_MENU_VERSION = "v2.0.4"


def _menu_sections(settings: Settings) -> List[Tuple[str, str, List[Tuple[str, str]]]]:
    pack_tag = "" if settings.pack_enabled else " [已关]"
    yogg_tag = "" if settings.yogg_enabled else " [已关]"
    guess_tag = "" if settings.guess_enabled else " [已关]"
    tf_tag = "" if settings.tf_enabled else " [已关]"
    diy_tag = "" if settings.diy_enabled else " [已关]"
    roast_tag = "" if settings.roast_enabled else " [已关]"

    return [
        (
            "查询与卡组工具",
            "#84c3ff",
            [
                ("/炉石卡组 · /查卡组 <代码>", "卡组代码转高清长图（含备牌）"),
                ("/炉石单卡 · /查卡 <卡名>", "查中/英文单卡与衍生卡图（支持 /查单卡）"),
                ("/炉石卡组榜 · /卡组榜 [赛制]", "查近期标准/狂野传说卡组榜"),
                ("/随机卡组 [赛制/风格/职业]", "随机抽近期娱乐或上分卡组"),
            ],
        ),
        (
            "开包与傻龙娱乐",
            "#ffc178",
            [
                (f"/开包 [系列/最新/经典/金包]{pack_tag}", "复刻暴雪保底的 5 卡炫光图"),
                (f"/五连抽 [系列/金包]{pack_tag}", "单张 5×5 五连开包总览图"),
                (f"/欧非鉴定{pack_tag}", "查看个人累计出橙率与保底"),
                (f"/下傻龙 [法术数]{yogg_tag}", "尤格萨隆真实法术电影院"),
                (f"/傻龙决斗 @群友{yogg_tag}", "双人 30 血即时傻龙 PVP 战报"),
            ],
        ),
        (
            "群聊互动小游戏",
            "#dfa0ff",
            [
                (f"/猜卡 [卡池] [裁剪/马赛克/剪影]{guess_tag}", "发残图直接抢答，错 3 次出线索"),
                (f"/猜卡提示 · /不猜了{guess_tag}", "手动解锁线索或提前揭晓"),
                (f"/猜卡榜{guess_tag}", "查看本群残图猜卡 Top 10 图"),
                (f"/真假卡 · /开奖{tf_tag}", "25 秒限时辨别真假离谱炉石卡"),
            ],
        ),
        (
            "AI 造卡与毒舌锐评",
            "#7be0b0",
            [
                (f"/造卡 [@群友] <群梗>{diy_tag}", "用 QQ 头像生成仿真炉石卡"),
                (f"/评卡 <DIY 卡描述>{diy_tag}", "仿真出图 + 平衡设计师 1~5 分锐评"),
                (f"/锐评卡组 <卡组代码>{roast_tag}", "精确算尘价曲线针对卡 + 毒舌点评"),
            ],
        ),
    ]


def format_help_menu_text(settings: Settings) -> str:
    lines = [f"基米炉石传说助手 {_MENU_VERSION}"]
    for title, _, items in _menu_sections(settings):
        lines.append(f"\n【{title}】")
        for cmd, desc in items:
            lines.append(f"• {cmd}  {desc}")
    lines.append("\n示例：/开包 金包 · /下傻龙 12 · /造卡 @群友 每次必伏笔 · /真假卡")
    return "\n".join(lines)


def render_help_menu(settings: Settings, font_file: str = "") -> bytes:
    fp = font_path(font_file)
    title_font = ImageFont.truetype(fp, 36)
    sub_font = ImageFont.truetype(fp, 19)
    sec_font = ImageFont.truetype(fp, 24)
    cmd_font = ImageFont.truetype(fp, 19)
    desc_font = ImageFont.truetype(fp, 17)

    sections = _menu_sections(settings)
    width = 960
    pad = 28
    gap = 18
    col_w = (width - pad * 2 - gap) // 2
    header_h = 134

    row_pairs = [(sections[0], sections[1]), (sections[2], sections[3])]
    pair_heights = []
    for left_sec, right_sec in row_pairs:
        max_items = max(len(left_sec[2]), len(right_sec[2]))
        pair_heights.append(64 + max_items * 56 + 14)

    footer_h = 46
    height = header_h + sum(pair_heights) + gap * len(row_pairs) + footer_h + 18

    image = Image.new("RGB", (width, height), "#0f141d")
    draw = ImageDraw.Draw(image)

    # Header card
    draw.rounded_rectangle(
        (pad, 20, width - pad, header_h - 8),
        radius=16,
        fill="#151d2a",
        outline="#4c4034",
        width=2,
    )
    draw.line((pad + 22, 21, 300, 21), fill="#bc8956", width=2)
    draw.text((pad + 24, 34), "基米炉石传说助手", font=title_font, fill="#f7f0e6")
    draw.rounded_rectangle(
        (width - pad - 118, 36, width - pad - 22, 70),
        radius=10,
        fill="#2a2117",
        outline="#bc8956",
        width=1,
    )
    draw.text(
        (width - pad - 70, 53), _MENU_VERSION, font=sub_font, anchor="mm", fill="#ffc178"
    )
    draw.text(
        (pad + 24, 84),
        "卡组查询 · 模拟开包 · 尤格萨隆电影院 · 残图猜卡 · 真假炉石卡 · AI 造卡工坊",
        font=sub_font,
        fill="#b8c4d8",
    )

    y = header_h + 6
    for (left_sec, right_sec), card_h in zip(row_pairs, pair_heights):
        for col_idx, (sec_title, accent, items) in enumerate((left_sec, right_sec)):
            x = pad + col_idx * (col_w + gap)
            draw.rounded_rectangle(
                (x, y, x + col_w, y + card_h),
                radius=14,
                fill="#161c27",
                outline="#3c4454",
                width=1,
            )
            draw.line((x + 16, y + 1, x + col_w - 16, y + 1), fill=accent, width=2)
            draw.text(
                (x + 18, y + 16),
                fit_text(draw, sec_title, sec_font, col_w - 36),
                font=sec_font,
                fill=accent,
            )
            iy = y + 58
            for cmd, desc in items:
                draw.text(
                    (x + 18, iy),
                    fit_text(draw, cmd, cmd_font, col_w - 36),
                    font=cmd_font,
                    fill="#f5efe6",
                )
                draw.text(
                    (x + 18, iy + 25),
                    fit_text(draw, desc, desc_font, col_w - 36),
                    font=desc_font,
                    fill="#9aa8bf",
                )
                iy += 56
        y += card_h + gap

    draw.text(
        (pad, height - 34),
        "示例：/开包 金包 · /五连抽 经典 · /下傻龙 12 · /傻龙决斗 @群友 · /造卡 @群友 每次必伏笔 · /真假卡",
        font=desc_font,
        fill="#96a4bc",
    )
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
