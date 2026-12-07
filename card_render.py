import asyncio
import base64
from collections import OrderedDict
from typing import Any, Dict, List, Optional

import requests
import astrbot.api.message_components as Comp
from astrbot.api import logger

# 没有获取到成员图片时使用的默认图片
DEFAULT_IMG = "data:image/svg+xml;utf8,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%20300%20400%22%3E%3Crect%20width%3D%22300%22%20height%3D%22400%22%20fill%3D%22%23d9dce3%22%2F%3E%3Ccircle%20cx%3D%22150%22%20cy%3D%22150%22%20r%3D%2258%22%20fill%3D%22%23aeb4c1%22%2F%3E%3Cpath%20d%3D%22M40%20400c0-82%2049-132%20110-132s110%2050%20110%20132z%22%20fill%3D%22%23aeb4c1%22%2F%3E%3C%2Fsvg%3E"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

# ---------- 版式参数（像素） ----------
CARD_W = 240       # 卡片外宽（含边框）
BORDER = 4         # 边框粗细
GAP = 16           # 卡片间距
PAD = 20           # 整张图外边距
TEXT_H = 76        # 卡片下方文字区高度（固定，两行文字）
RADIUS = 16        # 圆角
COLOR_NORMAL = "#c8ccd4"    # 灰色边框
COLOR_SELECTED = "#ff9800"  # 选中卡片的橙色边框

IMG_SIZE = CARD_W - BORDER * 2
CARD_H = BORDER * 2 + IMG_SIZE + TEXT_H
TOTAL_W = PAD * 2 + CARD_W * 3 + GAP * 2
TOTAL_H = PAD * 2 + CARD_H * 2 + GAP

# 首选：用 clip 把截图精确裁成内容大小；若渲染服务不支持则退回默认参数
RENDER_OPTIONS_LIST = [
    {"type": "png", "clip": {"x": 0, "y": 0, "width": TOTAL_W, "height": TOTAL_H}},
    None,
]

TEMPLATE = """
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; background: #ffffff; }
  body { font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", "WenQuanYi Micro Hei", sans-serif; }
  .grid {
    width: {{ total_w }}px;
    height: {{ total_h }}px;
    padding: {{ pad }}px;
    display: grid;
    grid-template-columns: repeat(3, {{ card_w }}px);
    grid-template-rows: repeat(2, {{ card_h }}px);
    gap: {{ gap }}px;
    background: #ffffff;
  }
  .card {
    width: {{ card_w }}px;
    height: {{ card_h }}px;
    border: {{ border }}px solid {{ color_normal }};
    border-radius: {{ radius }}px;
    overflow: hidden;
    background: #ffffff;
  }
  .card.selected { border-color: {{ color_selected }}; }
  .card img {
    display: block;
    width: 100%;
    aspect-ratio: 1 / 1;
    object-fit: cover;
  }
  .text {
    height: {{ text_h }}px;
    display: flex;
    flex-direction: column;
    justify-content: center;
    align-items: center;
    text-align: center;
  }
  .name {
    max-width: 100%;
    padding: 0 8px;
    font-size: 19px;
    font-weight: bold;
    color: #222222;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .sense {
    margin-top: 6px;
    font-size: 17px;
    color: #666666;
  }
  .card.selected .sense { color: {{ color_selected }}; font-weight: bold; }
</style>
</head>
<body>
  <div class="grid">
    {% for c in cards %}
    <div class="card{% if c.selected %} selected{% endif %}">
      <img src="{{ c.img }}">
      <div class="text">
        <div class="name">{{ c.name }}</div>
        <div class="sense">情愫 {{ c.sense }}%</div>
      </div>
    </div>
    {% endfor %}
  </div>
</body>
</html>
"""

_IMG_CACHE: "OrderedDict[str, str]" = OrderedDict()
_IMG_CACHE_MAX = 200
_MAX_IMG_BYTES = 3 * 1024 * 1024


def _sniff_mime(data: bytes, content_type: str) -> Optional[str]:
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data.startswith(b"GIF8"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct.startswith("image/"):
        return ct
    return None


async def _fetch_data_uri(url: str) -> str:
    """下载图片并转成 data URI，失败一律返回默认图片（这样渲染服务无需再访问外网图片）"""
    if not url:
        return DEFAULT_IMG
    cached = _IMG_CACHE.get(url)
    if cached:
        _IMG_CACHE.move_to_end(url)
        return cached
    try:
        resp = await asyncio.to_thread(requests.get, url, headers=HEADERS, timeout=5)
        if resp.status_code != 200:
            logger.info(f"【图片下载提示】状态码异常: {resp.status_code}，使用默认图片")
            return DEFAULT_IMG
        data = resp.content
        if not data or len(data) > _MAX_IMG_BYTES:
            return DEFAULT_IMG
        mime = _sniff_mime(data, resp.headers.get("Content-Type", ""))
        if not mime:
            logger.info("【图片下载提示】返回内容不是图片，使用默认图片")
            return DEFAULT_IMG
        uri = f"data:{mime};base64,{base64.b64encode(data).decode()}"
        _IMG_CACHE[url] = uri
        while len(_IMG_CACHE) > _IMG_CACHE_MAX:
            _IMG_CACHE.popitem(last=False)
        return uri
    except Exception as e:
        logger.info(f"【图片下载失败】: {e}，使用默认图片")
        return DEFAULT_IMG


async def render_cards(html_render, config, cards: List[Dict[str, Any]], selected: int):
    """
    把 6 张卡片绘制成 2 行 3 列的图片。
    cards: [{"star": 成员字典, "name": 显示名, "sense": 情愫值}, ...]
    selected: 被选中卡片的下标（0-5），其边框为橙色
    成功返回 Comp.Image，失败返回 None（调用方只发文字）
    """
    if html_render is None:
        return None

    urls = [config.get_image_url(c["star"]) for c in cards]
    uniq = list(dict.fromkeys(u for u in urls if u))
    uris = await asyncio.gather(*[_fetch_data_uri(u) for u in uniq])
    uri_map = dict(zip(uniq, uris))

    data = {
        "cards": [
            {
                "img": uri_map.get(u, DEFAULT_IMG) if u else DEFAULT_IMG,
                "name": c["name"],
                "sense": c["sense"],
                "selected": i == selected,
            }
            for i, (c, u) in enumerate(zip(cards, urls))
        ],
        "card_w": CARD_W, "card_h": CARD_H, "border": BORDER, "gap": GAP, "pad": PAD,
        "text_h": TEXT_H, "radius": RADIUS, "total_w": TOTAL_W, "total_h": TOTAL_H,
        "color_normal": COLOR_NORMAL, "color_selected": COLOR_SELECTED,
    }

    last_err = None
    for options in RENDER_OPTIONS_LIST:
        try:
            path = await html_render(TEMPLATE, data, return_url=False, options=options)
            if not path:
                continue
            path = str(path)
            if path.startswith("http://") or path.startswith("https://"):
                return Comp.Image.fromURL(path)
            return Comp.Image.fromFileSystem(path)
        except Exception as e:
            last_err = e
    logger.error(f"【卡片图生成失败】{last_err}")
    return None
