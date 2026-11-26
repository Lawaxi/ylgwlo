import asyncio
import json
import logging
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

from flask import Flask, Response, abort, render_template_string
from werkzeug.serving import make_server

from astrbot.api import logger

# 情愫排行榜只统计这个群
WEB_GROUP_ID = "817151561"

NAME_CACHE_FILE = "idol_nick_cache.json"
NAME_REFRESH_SECONDS = 600
QQ_AVATAR_URL = "https://q1.qlogo.cn/g?b=qq&nk={}&s=100"

DEFAULT_AVATAR_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="#ffe3ec"/><stop offset="1" stop-color="#e4e9ff"/></linearGradient></defs>
<rect width="200" height="200" fill="url(#g)"/>
<circle cx="100" cy="78" r="34" fill="#fff" opacity=".85"/>
<path d="M36 178c0-36 28-58 64-58s64 22 64 58z" fill="#fff" opacity=".85"/>
</svg>"""


class MemberInfo:
    """QQ 群成员昵称缓存：优先从 bot 拉群成员列表，同时记录群里发言者的昵称。"""

    def __init__(self, group_id: str, cache_file: str = NAME_CACHE_FILE):
        self.group_id = group_id
        self.cache_file = cache_file
        self.bot = None
        self.bot_getter = None  # 可选：无事件时从 AstrBot 平台实例获取 bot
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.names: Dict[str, str] = {}          # 通过 get_group_member_info 取得（群名片优先）
        self.sender_names: Dict[str, str] = {}   # 群里发言时记录的昵称，仅作兜底
        self._warn_at = 0.0
        self.fetched_at: Dict[str, float] = {}
        self._load()

    def _load(self):
        try:
            if Path(self.cache_file).exists():
                with open(self.cache_file, "r", encoding="utf-8") as f:
                    self.names = {str(k): str(v) for k, v in json.load(f).items()}
        except Exception as e:
            logger.error(f"读取昵称缓存失败: {e}")

    def _save(self):
        try:
            with open(self.cache_file, "w", encoding="utf-8") as f:
                json.dump(self.names, f, ensure_ascii=False)
        except Exception as e:
            logger.error(f"保存昵称缓存失败: {e}")

    def set_bot(self, bot, loop):
        if bot is not None:
            self.bot = bot
            self.loop = loop

    def note_sender(self, qq: str, name: str):
        """群里有人发言时顺手记录昵称（bot 拉不到时的兜底）"""
        if name:
            self.sender_names[str(qq)] = name

    def _get_bot(self):
        if self.bot is not None:
            return self.bot
        if self.bot_getter:
            try:
                bot = self.bot_getter()
                if bot is not None:
                    self.bot = bot
                return bot
            except Exception as e:
                logger.error(f"从平台获取 bot 失败: {e}")
        return None

    async def _fetch_one(self, qq: str):
        """与抽奖消息里一致：get_group_member_info，群名片优先，其次昵称"""
        try:
            info = await self.bot.get_group_member_info(
                group_id=int(self.group_id), user_id=int(qq)
            )
            return qq, (info.get("card") or info.get("nickname") or "")
        except Exception as e:
            logger.error(f"获取群成员 {qq} 信息失败: {e}")
            return qq, ""

    async def _fetch_many(self, qqs: List[str]):
        return await asyncio.gather(*(self._fetch_one(q) for q in qqs))

    def _refresh(self, qqs: List[str]):
        """只刷新过期（或没有缓存）的用户"""
        now = time.time()
        bot = self._get_bot()
        if bot is None or self.loop is None:
            if now - self._warn_at > 60:
                self._warn_at = now
                logger.warning("网站暂时无法获取群昵称：还没有拿到 bot，请先在群里发一条消息后刷新页面")
            return
        self.bot = bot
        stale = [q for q in qqs if now - self.fetched_at.get(q, 0) > NAME_REFRESH_SECONDS]
        if not stale:
            return
        try:
            fut = asyncio.run_coroutine_threadsafe(self._fetch_many(stale), self.loop)
            results = fut.result(timeout=15)
        except Exception as e:
            logger.error(f"获取群成员昵称失败: {e}")
            return
        changed = False
        for qq, name in results:
            if name:
                if self.names.get(qq) != name:
                    self.names[qq] = name
                    changed = True
                self.fetched_at[qq] = now
            else:
                # 失败后 1 分钟再重试
                self.fetched_at[qq] = now - NAME_REFRESH_SECONDS + 60
        if changed:
            self._save()

    def get_names(self, qqs: List[str]) -> Dict[str, str]:
        qqs = [str(q) for q in qqs]
        self._refresh(qqs)
        return {q: self.names.get(q) or self.sender_names.get(q) or q for q in qqs}


INDEX_TMPL = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>偶像列表</title>
<style>
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;background:#f5f6f8;color:#222}
.top{position:sticky;top:0;z-index:10;background:#fff;padding:10px 12px;box-shadow:0 1px 4px rgba(0,0,0,.1);display:flex;gap:10px;align-items:center}
.top input{flex:1;min-width:0;font-size:16px;padding:9px 16px;border:1px solid #ddd;border-radius:22px;outline:none}
.top input:focus{border-color:#ff7aa2}
.count{font-size:13px;color:#888;white-space:nowrap}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:12px;padding:12px}
.card{display:block;background:#fff;border-radius:10px;overflow:hidden;text-decoration:none;color:inherit;box-shadow:0 1px 3px rgba(0,0,0,.08)}
.card[hidden]{display:none}
.card img{display:block;width:100%;aspect-ratio:1/1;object-fit:cover;background:#eee}
.name{padding:6px 8px 9px;font-size:14px;line-height:1.35;word-break:break-all}
.gn{color:#999;font-size:12px}
.empty{text-align:center;color:#999;padding:60px 0}
@media (max-width:480px){.grid{grid-template-columns:repeat(auto-fill,minmax(100px,1fr));gap:8px;padding:8px}.name{font-size:13px}}
</style>
</head>
<body>
<div class="top">
  <input id="q" type="search" placeholder="搜索名字 / 团名" autocomplete="off" autofocus>
  <span class="count" id="count"></span>
</div>
<div class="grid" id="grid">
{% for s in stars %}<a class="card" href="idol/{{ s.id|urlencode }}" data-k="{{ (s.sn ~ ' ' ~ s.gn)|lower }}"><img src="{{ s.url }}" loading="lazy" alt="" onerror="this.onerror=null;this.src='default.svg'"><div class="name">{{ s.sn }}{% if s.gn %}<span class="gn"> ({{ s.gn }})</span>{% endif %}</div></a>
{% endfor %}
</div>
<div class="empty" id="empty" hidden>没有找到匹配的成员</div>
<script>
const input = document.getElementById('q');
const cards = Array.from(document.querySelectorAll('.card'));
const count = document.getElementById('count');
const empty = document.getElementById('empty');
let timer = null;
function apply() {
  const terms = input.value.trim().toLowerCase().split(/\\s+/).filter(Boolean);
  let n = 0;
  for (const c of cards) {
    const k = c.dataset.k;
    const ok = terms.every(t => k.includes(t));
    c.hidden = !ok;
    if (ok) n++;
  }
  count.textContent = (terms.length ? n + ' / ' : '共 ') + cards.length;
  empty.hidden = n > 0;
}
input.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(apply, 80); });
apply();
</script>
</body>
</html>
"""

IDOL_TMPL = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>{{ title }} - 情愫排行榜</title>
<style>
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;background:#f5f6f8;color:#222}
.wrap{max-width:640px;margin:0 auto;padding:12px}
.back{display:inline-block;margin:4px 0 12px;color:#ff5c8a;text-decoration:none;font-size:14px}
.head{display:flex;gap:16px;align-items:center;background:#fff;border-radius:12px;padding:14px;box-shadow:0 1px 3px rgba(0,0,0,.08)}
.head img{width:96px;height:96px;aspect-ratio:1/1;object-fit:cover;border-radius:10px;background:#eee;flex:none}
.head .n{font-size:20px;font-weight:600;word-break:break-all}
.head .g{color:#888;font-size:14px;margin-top:4px}
h2{font-size:16px;margin:18px 4px 8px}
.list{background:#fff;border-radius:12px;box-shadow:0 1px 3px rgba(0,0,0,.08);overflow:hidden}
.row{display:flex;align-items:center;gap:12px;padding:10px 14px;border-bottom:1px solid #f0f0f0}
.row:last-child{border-bottom:none}
.rk{width:28px;text-align:center;font-weight:600;color:#999;flex:none}
.r1 .rk{color:#f5a623}.r2 .rk{color:#9aa4b2}.r3 .rk{color:#c98b5b}
.row img{width:40px;height:40px;border-radius:50%;background:#eee;flex:none}
.who{flex:1;min-width:0}
.who .nm{font-size:15px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.who .sub{font-size:12px;color:#999}
.sense{font-weight:600;color:#ff5c8a;flex:none}
.none{padding:36px 0;text-align:center;color:#999}
</style>
</head>
<body>
<div class="wrap">
  <a class="back" href="../">← 返回</a>
  <div class="head">
    <img src="{{ url }}" alt="" onerror="this.onerror=null;this.src='../default.svg'">
    <div>
      <div class="n">{{ star.sn }}</div>
      {% if star.gn %}<div class="g">{{ star.gn }}</div>{% endif %}
    </div>
  </div>
  <h2>情愫排行榜</h2>
  <div class="list">
  {% if error %}
    <div class="none">{{ error }}</div>
  {% elif not rows %}
    <div class="none">还没有人抽到过 TA</div>
  {% else %}
    {% for r in rows %}
    <div class="row r{{ loop.index }}">
      <div class="rk">{{ loop.index }}</div>
      <img src="{{ r.avatar }}" alt="" loading="lazy">
      <div class="who"><div class="nm">{{ r.name }}</div><div class="sub">抽到 {{ r.count }} 次</div></div>
      <div class="sense">{{ r.sense }}%</div>
    </div>
    {% endfor %}
  {% endif %}
  </div>
</div>
</body>
</html>
"""


class WebServer:
    def __init__(self, config, db, plugin_cfg):
        self.config = config
        self.db = db
        self.cfg = plugin_cfg
        self.members = MemberInfo(WEB_GROUP_ID)
        self.app = self._create_app()
        self._server = None
        self._thread: Optional[threading.Thread] = None

    # ---------- Flask ----------

    def _create_app(self) -> Flask:
        app = Flask(__name__)
        app.config["JSON_AS_ASCII"] = False

        @app.route("/")
        def index():
            stars = []
            for s in self.config.get_star_data():
                stars.append({
                    "id": s.get("id", ""),
                    "sn": s.get("sn", ""),
                    "gn": s.get("gn", ""),
                    "url": self.config.get_image_url(s) or "default.svg",
                })
            return render_template_string(INDEX_TMPL, stars=stars)

        @app.route("/default.svg")
        def default_avatar():
            resp = Response(DEFAULT_AVATAR_SVG, mimetype="image/svg+xml")
            resp.headers["Cache-Control"] = "public, max-age=86400"
            return resp

        @app.route("/idol/<star_id>")
        def idol(star_id):
            star = self.config.get_star_by_id(star_id)
            if not star:
                abort(404)

            rows, error = [], ""
            try:
                records = self.db.get_member_leaderboard(WEB_GROUP_ID, star_id)
                names = self.members.get_names([r["qq"] for r in records])
                rows = [{
                    "avatar": QQ_AVATAR_URL.format(r["qq"]),
                    "name": names.get(str(r["qq"]), str(r["qq"])),
                    "sense": r["max_sense"],
                    "count": r["cnt"],
                } for r in records]
            except Exception as e:
                logger.error(f"获取情愫排行榜失败: {e}", exc_info=True)
                error = "排行榜暂时无法获取，请稍后再试"

            return render_template_string(
                IDOL_TMPL,
                star=star,
                title=self.config.get_display_name(star),
                url=self.config.get_image_url(star) or "../default.svg",
                rows=rows,
                error=error,
            )

        return app

    # ---------- 启停 ----------

    def start(self):
        if not self.cfg.get("web_enable", True):
            logger.info("网站已在配置中关闭")
            return
        host = str(self.cfg.get("web_host", "0.0.0.0") or "0.0.0.0")
        port = int(self.cfg.get("web_port", 5000) or 5000)
        logging.getLogger("werkzeug").setLevel(logging.WARNING)
        try:
            self._server = make_server(host, port, self.app, threaded=True)
        except OSError as e:
            logger.error(f"网站启动失败（端口 {port} 被占用？）: {e}")
            return
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="idol-web", daemon=True
        )
        self._thread.start()
        logger.info(f"偶像网站已启动: http://{host}:{port}")

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server = None
