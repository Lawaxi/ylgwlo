"""兑换 WebUI：金币 / 抽奖次数 / 卡牌兑换。

- 标准库 HTTP 服务（线程）
- 无登录界面：用户私聊机器人「兑换」，机器人发送带 token 的链接
- token 仅保存在内存中，机器人（进程）不重启则始终有效
"""
import json
from io import BytesIO
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta
import re
import secrets
import threading
import time
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

from astrbot.api import logger

from .games import GameManager, GameError, ImageUnavailable
from .rewards import RewardManager
from .up_recorder import UpRecorder, get_tz
from .database import (
    CARD_TYPES, KIND_OF_TYPE, ST_REQ_CANCEL, ST_REQ_DONE, ST_REQ_OPEN, MarketError, RedeemBlocked,
)

WEB_DIR = Path(__file__).parent / "web"
STATIC_FILES = {
    "primogem.webp": "Item_Primogem.webp",
    "fate.webp": "Item_Intertwined_Fate.webp",
}
SHARED_FILES = {
    f"{name}.{ext}": mime
    for name in ("base", "common", "index", "game", "reward", "detail", "request")
    for ext, mime in (("css", "text/css; charset=utf-8"), ("js", "application/javascript; charset=utf-8"))
}
KINDS = ("48", "idol")  # 卡牌类型：48 / 地偶
IMAGE_API = "https://www.snh48.com/images/member/zp_{}.jpg"
IMAGE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Referer": "https://www.snh48.com/",
}
MAX_REDEEM_PER_REQUEST = 500
AVATAR_URL = "https://q1.qlogo.cn/g?b=qq&nk={}&s=100"   # QQ 头像
MAX_PRICE = Decimal("99999999.9")
MARKET_ACTIONS = ("sell", "cancel_sell", "buy", "request", "cancel_request",
                  "respond", "cancel_response", "accept", "reject", "reprice", "reprice_request")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{16,128}$")


def fmt_coins(value) -> str:
    """金币统一显示一位小数"""
    return f"{Decimal(str(value)):.1f}"


class TokenStore:
    """token <-> 账号（users.id），内存保存；同一账号重复获取链接时复用同一个 token"""

    def __init__(self):
        self._lock = threading.Lock()
        self._by_token: Dict[str, int] = {}
        self._by_user: Dict[int, str] = {}

    def issue(self, user_id: int) -> str:
        with self._lock:
            token = self._by_user.get(user_id)
            if token is None:
                token = secrets.token_urlsafe(24)
                self._by_user[user_id] = token
                self._by_token[token] = user_id
            return token

    def resolve(self, token: str) -> Optional[int]:
        with self._lock:
            return self._by_token.get(token)


class AccountFeed:
    """只查正在看页面的账号。同一账号的多个窗口共用一次查询，不占用长时间数据库连接。"""

    INTERVAL = 2
    HEARTBEAT = 20

    def __init__(self, db, recorder, table, idol_table):
        self.db = db
        self.clock = recorder or UpRecorder(db, tz=get_tz("Asia/Shanghai"))
        table = str(table or "").strip() or "lottery_cooldown"
        idol_table = str(idol_table or "").strip() or table
        self.tables = {"48": table}
        if idol_table != table:
            self.tables["idol"] = idol_table
        for name in self.tables.values():
            if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", name):
                raise ValueError("冷却表名只能由 1 到 64 位字母、数字或下划线组成")
        self._retry = {}
        self._clients = Counter()
        self._states = {}
        self._changed = threading.Condition()
        self._wake = threading.Event()
        self._closed = False

    @staticmethod
    def _draw(row, now, start, end):
        # 与抽卡插件一致。重置后首抽仍可立刻再抽，额外抽奖次数不影响免费冷却。
        last = int(row["last_time"]) if row else 0
        due = last + 7200
        if not row or not int(row["first_used"]) or last < start or due <= now:
            return {"last_time": last, "until": 0, "reset": False}
        return {"last_time": last, "until": min(due, end), "reset": due > end}

    def _read(self, ids):
        marks = ",".join(["%s"] * len(ids))
        rows = {}
        with self.db._transaction() as cur:
            cur.execute(f"SELECT id, coins, entries FROM users WHERE id IN ({marks})", ids)
            users = cur.fetchall()
            for kind, table in self.tables.items():
                if time.monotonic() < self._retry.get(kind, 0):
                    continue
                try:
                    cur.execute(f"SELECT user_id, last_time, first_used FROM `{table}` "
                                f"WHERE user_id IN ({marks})", ids)
                    rows[kind] = {int(r["user_id"]): r for r in cur.fetchall()}
                except Exception as exc:
                    # 抽卡插件尚未建表时仍然更新余额，稍后再尝试读取冷却。
                    self._retry[kind] = time.monotonic() + 30
                    logger.warning(f"【兑换WebUI】无法读取冷却表 {table}，30 秒后重试：{exc}")

        now = time.time()
        day = datetime.fromtimestamp(now, self.clock.tz).date()
        start, end = self.clock.window(day)
        if now < start:
            start, end = self.clock.window(day - timedelta(days=1))
        states = {}
        for user in users:
            uid = int(user["id"])
            draws = {kind: self._draw(rows[kind].get(uid), now, start, end) if kind in rows else None
                     for kind in self.tables}
            states[uid] = {"coins": fmt_coins(user["coins"]), "entries": int(user["entries"]), "draws": draws}
        return states

    def run(self):
        while True:
            self._wake.clear()
            with self._changed:
                if self._closed:
                    return
                ids = tuple(self._clients)
            if not ids:
                self._wake.wait()
                continue
            try:
                states = self._read(ids)
            except Exception as exc:
                logger.warning(f"【兑换WebUI】账号同步失败：{exc}")
                self._wake.wait(5)
                continue
            with self._changed:
                changed = False
                for uid in ids:
                    data = states.get(uid) or {"invalid": True, "error": "账号不存在"}
                    if uid in self._clients and self._states.get(uid) != data:
                        self._states[uid] = data
                        changed = True
                if changed:
                    self._changed.notify_all()
            self._wake.wait(self.INTERVAL)

    def messages(self, uid):
        with self._changed:
            self._clients[uid] += 1
            if self._clients[uid] == 1:
                self._wake.set()
        previous = None
        try:
            while True:
                with self._changed:
                    self._changed.wait_for(lambda: self._closed or self._states.get(uid) != previous,
                                           timeout=self.HEARTBEAT)
                    if self._closed:
                        return
                    data = self._states.get(uid)
                # 在锁外写网络。时间戳只在发送时补上，倒计时不产生逐秒推送。
                if data == previous:
                    yield b": ping\n\n"
                    continue
                previous = data
                payload = dict(data, server_ms=int(time.time() * 1000))
                yield ("data: " + json.dumps(payload, separators=(",", ":")) + "\n\n").encode("utf-8")
                if data.get("invalid"):
                    return
        finally:
            with self._changed:
                self._clients[uid] -= 1
                if not self._clients[uid]:
                    del self._clients[uid]
                    self._states.pop(uid, None)

    def stop(self):
        with self._changed:
            self._closed = True
            self._changed.notify_all()
            self._wake.set()


class WebUI:
    def __init__(self, db, host: str = "0.0.0.0", port: int = 5052, root: str = "",
                 entry_cost: int = 20, threshold: int = 80, catalog=None, star_catalog=None, names=None, up_recorder=None, notifier=None,
                 disabled_games="", hilo_bets=None, hilo_limit=1000, keno_up_rate=6,
                 cooldown_table="lottery_cooldown", idol_cooldown_table=""):
        self.db = db
        self.host = host
        self.port = int(port)
        self.root = (root or "").strip().rstrip("/") or f"http://localhost:{self.port}"
        self.entry_cost = int(entry_cost)
        self.threshold = int(threshold)
        self.catalog = catalog  # 地偶图鉴（IdolCatalog），可为 None
        self.star_catalog = star_catalog  # 48 图鉴（StarCatalog），可为 None
        self.names = names  # 群成员昵称缓存（MemberNames），可为 None
        self.up_recorder = up_recorder  # 每日 UP 记录（UpRecorder），可为 None
        self.notifier = notifier  # 机器人私聊通知（Notifier），可为 None
        self.tokens = TokenStore()
        self.accounts = AccountFeed(db, up_recorder, cooldown_table, idol_cooldown_table)
        self.rewards = RewardManager(db, getattr(up_recorder, "tz", None))
        self.games = GameManager(db, disabled_games, hilo_bets, hilo_limit,
                                 card_info=self._card_info, star_catalog=star_catalog,
                                 up_recorder=up_recorder, keno_up_rate=keno_up_rate,
                                 member_loader=self._checked_member_id)
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._img_cache: Dict[str, Tuple[float, Optional[Tuple[bytes, str]]]] = {}
        self._img_lock = threading.Lock()

    # ---------------- 生命周期 ----------------

    def start(self) -> bool:
        try:
            self._server = _Server((self.host, self.port), _make_handler(self))
        except OSError as e:
            logger.error(f"【兑换WebUI】无法监听 {self.host}:{self.port}：{e}")
            self._server = None
            return False
        self._thread = threading.Thread(target=self._server.serve_forever, name="ylgwlo-webui", daemon=True)
        threading.Thread(target=self.accounts.run, name="ylgwlo-accounts", daemon=True).start()
        self._thread.start()
        logger.info(f"【兑换WebUI】已启动 {self.host}:{self.port}，链接前缀 {self.root}")
        return True

    def stop(self):
        if self._server:
            self.accounts.stop()
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception as e:
                logger.error(f"【兑换WebUI】停止失败：{e}")
            self._server = None

    def make_request_link(self, user_id: int, request_id: int) -> str:
        return f"{self.root}/r/{self.tokens.issue(user_id)}/{int(request_id)}"

    def make_link(self, user_id: int) -> str:
        return f"{self.root}/w/{self.tokens.issue(user_id)}"

    # ---------------- 业务 ----------------

    def build_state(self, user_id: int, lite: bool = False) -> Optional[Dict[str, Any]]:
        user = self.db.get_user(user_id)
        if not user:
            return None
        cards = [] if lite else self.db.get_unredeemed_cards(user_id)   # 游戏页不需要背包和求购提醒
        return {
            "ok": True,
            "games": self.games.listing(user_id),
            "nick": self._nicks(user["group_id"], [int(user["id"])]).get(int(user["id"]), ""),
            "coins": fmt_coins(user["coins"]),
            "entries": int(user["entries"]),
            "entry_cost": self.entry_cost,
            "threshold": self.threshold,
            "tax_rate": float(getattr(self.db, "tax_rate", 4)),
            "pending": [{"request_id": int(p["id"]), "name": self._card_info(p["card_type"], p["wife_id"])[0],
                         "count": int(p["cnt"])} for p in ([] if lite else self.db.get_pending_for_requester(user_id))],
            "cards": [
                {
                    "id": int(c["id"]),
                    "wife_id": str(c["wife_id"]),
                    "name": c["wife_name"],
                    "sense": int(c["sense"]),
                    "locked": int(c.get("locked") or 0),
                }
                for c in cards
            ],
        }

    def build_idol_view(self, user_id: int) -> Dict[str, Any]:
        """地偶页：全部地偶按 地区 -> 团 分类，并匹配该用户未兑换的抽卡记录"""
        if self.catalog is None:
            return {"ok": False, "error": "地偶功能未启用"}
        records = self.db.get_unredeemed_cards(user_id, "idol")
        view = self.catalog.view(records)
        view["threshold"] = self.threshold
        return view

    def build_star48_view(self, user_id: int, by: str) -> Dict[str, Any]:
        """48 图鉴：按期数 / 按团分类，并匹配该用户未兑换的抽卡记录"""
        if self.star_catalog is None:
            return {"ok": False, "error": "48 图鉴未启用"}
        records = self.db.get_unredeemed_cards(user_id, "48")
        view = self.star_catalog.view(records, by)
        view["threshold"] = self.threshold
        return view

    def exchange_entry(self, user_id: int) -> Tuple[int, Dict[str, Any]]:
        if not self.db.exchange_entry(user_id, self.entry_cost):
            return 400, {"ok": False, "error": f"金币不足，需要 {self.entry_cost} 金币"}
        return 200, self.build_state(user_id) or {"ok": True}

    def redeem(self, user_id: int, ids: Any, kind: str = "48") -> Tuple[int, Dict[str, Any]]:
        if kind not in KINDS:
            return 400, {"ok": False, "error": "参数错误"}
        if not isinstance(ids, list) or not ids:
            return 400, {"ok": False, "error": "未选择卡牌"}
        try:
            clean = [int(i) for i in ids if not isinstance(i, bool)]
        except (TypeError, ValueError):
            return 400, {"ok": False, "error": "参数错误"}
        if len(clean) > MAX_REDEEM_PER_REQUEST:
            return 400, {"ok": False, "error": f"一次最多兑换 {MAX_REDEEM_PER_REQUEST} 张"}
        try:
            count, gained = self.db.redeem_records(user_id, clean, kind)
        except RedeemBlocked:
            return 400, {"ok": False, "error": "所选卡牌中包含系统锁定、不可兑换的卡牌"}
        if count == 0:
            return 400, {"ok": False, "error": "所选卡牌不可兑换（可能已兑换）"}
        state = self.build_state(user_id) or {"ok": True}
        state["redeemed_count"] = count
        state["gained"] = fmt_coins(gained)
        return 200, state

    def set_lock(self, user_id: int, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """用户给自己的卡牌上锁 / 解锁；系统锁定（locked = 2）的不允许修改"""
        kind = str(body.get("kind", "48"))
        rid, lock = body.get("id"), body.get("lock")
        if kind not in KINDS or isinstance(rid, bool) or not isinstance(rid, int) or not isinstance(lock, bool):
            return 400, {"ok": False, "error": "参数错误"}
        status = self.db.set_lock(user_id, rid, lock, kind)
        if status == "system":
            return 403, {"ok": False, "error": "该卡牌被系统锁定，无法修改"}
        if status == "notfound":
            return 404, {"ok": False, "error": "卡牌不存在或已兑换"}
        return 200, {"ok": True, "locked": 1 if lock else 0}

    # ---------------- 市场 ----------------

    def _card_info(self, card_type: int, wife_id: str, fallback_name: Optional[str] = None) -> Tuple[str, str]:
        """成员名字与头像：地偶取 idol_schoid_json.json 的头像；48 的头像页面按成员 id 走 /img/"""
        name, img = fallback_name or str(wife_id), ""
        cat = self.catalog if int(card_type) == 1 else self.star_catalog
        m = cat.lookup(wife_id) if cat is not None else None
        if m:
            name = m.get("name") or name
            img = m.get("img", "") if int(card_type) == 1 else ""
        return name, img

    def _check_card_exists(self, kind: str, wife_id: str) -> bool:
        cat = self.catalog if kind == "idol" else self.star_catalog
        return cat is None or cat.lookup(wife_id) is not None

    @staticmethod
    def parse_price(value: Any) -> Decimal:
        """价格：大于 0、最多一位小数"""
        if isinstance(value, bool) or value is None:
            raise MarketError("请输入有效的价格")
        try:
            price = Decimal(str(value).strip())
        except Exception:
            raise MarketError("请输入有效的价格")
        if not price.is_finite() or price <= 0 or price > MAX_PRICE:
            raise MarketError("价格需大于 0")
        if price != price.quantize(Decimal("0.1")):
            raise MarketError("价格最多保留一位小数")
        return price.quantize(Decimal("0.1"))

    @staticmethod
    def _as_int(value: Any) -> int:
        if isinstance(value, bool):
            raise MarketError("参数错误")
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.isdigit() and len(value) < 12:
            return int(value)
        raise MarketError("参数错误")

    def _nicks(self, group_id, user_ids) -> Dict[int, str]:
        """账号 id -> 该群里的昵称（取不到时是 QQ 号）"""
        qq_map = self.db.get_qqs(user_ids)
        if not qq_map:
            return {}
        names = self.names.get_names(group_id, list(qq_map.values())) if self.names else {}
        return {uid: names.get(qq, qq) for uid, qq in qq_map.items()}

    def build_market(self, user_id: int) -> Dict[str, Any]:
        """当前群里所有「出售中」「求购中」的记录；各自保留 market_list 的挂单时间倒序，同秒按 id 倒序"""
        me = self.db.get_user(user_id)
        if not me:
            return {"ok": False, "error": "账号不存在"}
        data = self.db.market_list(str(me["group_id"]))
        nick = self._nicks(me["group_id"], {int(o["user_id"]) for o in data["sells"] + data["requests"]})
        sells, requests = [], []
        for o in data["sells"]:
            name, img = self._card_info(o["card_type"], o["wife_id"], o.get("wife_name"))
            sells.append({"id": int(o["id"]), "card_type": int(o["card_type"]), "wife_id": str(o["wife_id"]),
                          "name": name, "img": img, "timestamp": int(o["timestamp"]),
                          "sense": int(o["sense"]), "price": fmt_coins(o["price"]),
                          "user": nick.get(int(o["user_id"]), ""), "mine": int(o["user_id"]) == user_id})
        for o in data["requests"]:
            name, img = self._card_info(o["card_type"], o["wife_id"])
            requests.append({"id": int(o["id"]), "card_type": int(o["card_type"]), "wife_id": str(o["wife_id"]),
                             "name": name, "img": img, "timestamp": int(o["timestamp"]), "price": fmt_coins(o["price"]),
                             "user": nick.get(int(o["user_id"]), ""), "mine": int(o["user_id"]) == user_id})
        return {"ok": True, "threshold": self.threshold, "sells": sells, "requests": requests}

    def build_detail(self, user_id: int, card_type: Any, wife_id: Any) -> Tuple[int, Dict[str, Any]]:
        """卡牌详情页：成员信息 + 本群情愫排行榜（每张未兑换的卡一行，包括从市场购得的）"""
        try:
            card_type = int(card_type)
        except (TypeError, ValueError):
            return 400, {"ok": False, "error": "参数错误"}
        wid = str(wife_id or "").strip()
        if card_type not in KIND_OF_TYPE or not wid or len(wid) > 100:
            return 400, {"ok": False, "error": "参数错误"}
        me = self.db.get_user(user_id)
        if not me:
            return 404, {"ok": False, "error": "账号不存在"}
        kind = KIND_OF_TYPE[card_type]
        name, img = self._card_info(card_type, wid)
        cat = self.catalog if card_type == 1 else self.star_catalog
        meta = cat.meta(wid) if cat is not None else {}
        if card_type == 1:    # 地偶：地区、团体
            lines = [("地区", meta.get("region")), ("团体", meta.get("group"))]
        else:                 # 48：队伍、期数
            lines = [("队伍", meta.get("team")), ("期数", meta.get("period"))]
        rows = self.db.get_member_ranking(str(me["group_id"]), kind, wid)
        names = self.names.get_names(me["group_id"], sorted({str(r["qq"]) for r in rows})) if self.names and rows else {}
        return 200, {
            "ok": True, "threshold": self.threshold,
            "card": {"card_type": card_type, "wife_id": wid, "name": name, "img": img,
                     "lines": [{"lab": a, "val": b} for a, b in lines if b]},
            "rows": [{"nick": names.get(str(r["qq"]), str(r["qq"])), "sense": int(r["sense"]),
                      "mine": int(r["user_id"]) == user_id,
                      "avatar": AVATAR_URL.format(r["qq"]) if str(r["qq"]).isdigit() else ""} for r in rows],
        }

    UP_HISTORY_LIMIT = 90

    def _up_history(self, gid: str) -> List[Dict[str, Any]]:
        """历史 UP 池（48）：每天的 UP 成员，以及它在那一天（重置时间到次日重置时间）被本群抽到的次数
        （已兑换 / 上架的也算，市场交易所得不算），从近到远"""
        rec = self.up_recorder
        if rec is None:
            return []
        rows = self.db.get_up_history(gid, self.UP_HISTORY_LIMIT)
        if not rows:
            return []
        days = [r["day"] if isinstance(r["day"], date) else date.fromisoformat(str(r["day"])) for r in rows]
        windows = [rec.window(d) for d in days]
        by_wid: Dict[str, List[int]] = {}
        for x in self.db.get_draw_times(gid, {str(r["wife_id"]) for r in rows}, min(w[0] for w in windows)):
            by_wid.setdefault(str(x["wife_id"]), []).append(int(x["timestamp"]))
        out = []
        for r, d, (start, end) in zip(rows, days, windows):
            wid = str(r["wife_id"])
            m = self.star_catalog.lookup(wid) if self.star_catalog is not None else None
            out.append({"day": d.isoformat(), "wife_id": wid, "name": (m or {}).get("name") or wid,
                        "count": sum(1 for ts in by_wid.get(wid, []) if start <= ts < end)})
        return out

    def build_group(self, user_id: int) -> Dict[str, Any]:
        """群页面：本群所有账号的「带走偶像」数量排名（48 / 地偶各一份，前端切换）"""
        me = self.db.get_user(user_id)
        if not me:
            return {"ok": False, "error": "账号不存在"}
        gid = str(me["group_id"])
        rows = {kind: self.db.group_bring_counts(gid, kind, self.threshold) for kind in KINDS}
        qqs = sorted({str(r["qq"]) for lst in rows.values() for r in lst})
        names = self.names.get_names(gid, qqs) if self.names and qqs else {}
        kinds = {}
        for kind, lst in rows.items():
            kinds[kind] = [{
                "nick": names.get(str(r["qq"]), str(r["qq"])),
                "cnt": int(r["cnt"]),
                "mine": int(r["user_id"]) == user_id,
                "avatar": AVATAR_URL.format(r["qq"]) if str(r["qq"]).isdigit() else "",
            } for r in lst]
        return {"ok": True, "threshold": self.threshold, "kinds": kinds, "up_history": self._up_history(gid)}

    def build_request_view(self, user_id: int, request_id: int) -> Tuple[int, Dict[str, Any]]:
        """求购详情页：被求购的卡、求购者、价格，以及当前所有回应"""
        order = self.db.get_order(request_id)
        if not order or int(order["status"]) not in (ST_REQ_OPEN, ST_REQ_DONE, ST_REQ_CANCEL):
            return 404, {"ok": False, "error": "该求购不存在"}
        me = self.db.get_user(user_id)
        if not me or str(me["group_id"]) != str(order["group_id"]):
            return 403, {"ok": False, "error": "该求购不在您所在的群"}
        name, img = self._card_info(order["card_type"], order["wife_id"])
        status = {ST_REQ_OPEN: "open", ST_REQ_DONE: "done", ST_REQ_CANCEL: "cancelled"}[int(order["status"])]
        resp_rows = self.db.get_responses(request_id) if status == "open" else []
        nick = self._nicks(order["group_id"], {int(order["user_id"])} | {int(r["user_id"]) for r in resp_rows})
        responses = [{"id": int(r["id"]), "user": nick.get(int(r["user_id"]), ""), "mine": int(r["user_id"]) == user_id,
                      "sense": int(r["sense"])} for r in resp_rows]
        return 200, {
            "ok": True, "threshold": self.threshold,
            "tax_rate": float(getattr(self.db, "tax_rate", 4)),
            "request": {"id": int(order["id"]), "card_type": int(order["card_type"]), "wife_id": str(order["wife_id"]),
                        "name": name, "img": img, "price": fmt_coins(order["price"]), "status": status,
                        "user": nick.get(int(order["user_id"]), ""), "mine": int(order["user_id"]) == user_id},
            "responses": responses,
        }

    def build_request_cards(self, user_id: int, request_id: int) -> Tuple[int, Dict[str, Any]]:
        """回应求购时可选的卡：自己未兑换的同一成员的卡，情愫从高到低（不含系统锁定的）"""
        code, view = self.build_request_view(user_id, request_id)
        if code != 200:
            return code, view
        req = view["request"]
        cards = self.db.get_cards_by_wife(user_id, KIND_OF_TYPE[req["card_type"]], req["wife_id"])
        return 200, {"ok": True, "threshold": self.threshold, "request": req,
                     "cards": [{"id": int(c["id"]), "sense": int(c["sense"]), "locked": int(c["locked"])} for c in cards]}

    def market_action(self, user_id: int, action: str, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        result = None
        try:
            if action == "sell":
                kind = str(body.get("kind", ""))
                if kind not in KINDS:
                    raise MarketError("参数错误")
                self.db.sell_card(user_id, kind, self._as_int(body.get("id")), self.parse_price(body.get("price")))
            elif action == "request":
                kind, wid = str(body.get("kind", "")), str(body.get("wife_id", "")).strip()
                if kind not in KINDS or not wid or len(wid) > 100:
                    raise MarketError("参数错误")
                if not self._check_card_exists(kind, wid):
                    raise MarketError("没有这张卡牌")
                self.db.create_request(user_id, kind, wid, self.parse_price(body.get("price")))
            elif action == "respond":
                result = self.db.respond_request(user_id, self._as_int(body.get("id")), self._as_int(body.get("record_id")))
            elif action == "buy":
                seen = body.get("price")      # 买家看到的价格：与当前价格不一致（卖家刚改价）时拒绝
                result = self.db.buy_sale(user_id, self._as_int(body.get("id")),
                                          self.parse_price(seen) if seen not in (None, "") else None)
            elif action == "reprice":
                self.db.reprice_sale(user_id, self._as_int(body.get("id")), self.parse_price(body.get("price")))
            elif action == "reprice_request":
                self.db.reprice_request(user_id, self._as_int(body.get("id")), self.parse_price(body.get("price")))
            elif action in MARKET_ACTIONS:
                fn = {"cancel_sell": self.db.cancel_sell, "cancel_request": self.db.cancel_request,
                      "cancel_response": self.db.cancel_response, "accept": self.db.accept_response,
                      "reject": self.db.reject_response}[action]
                result = fn(user_id, self._as_int(body.get("id")))
            else:
                return 404, {"ok": False, "error": "Not Found"}
        except MarketError as e:
            return 400, {"ok": False, "error": str(e)}
        try:
            self._notify_after(action, result)
        except Exception as e:                      # 通知失败不影响交易结果
            logger.warning(f"【通知】处理失败: {e}")
        return 200, {"ok": True, "state": self.build_state(user_id)}

    # ---------------- 机器人主动通知 ----------------

    def _tax_text(self) -> str:
        return format(Decimal(str(getattr(self.db, "tax_rate", 4))).normalize(), "f")

    def _notify(self, user_id: int, text: str):
        qq = self.db.get_qqs([user_id]).get(int(user_id))
        if qq:
            self.notifier.send(qq, text)

    def _notify_after(self, action: str, r: Optional[Dict[str, Any]]):
        """出售成交、求购被回应、回应被同意 / 拒绝时，私聊通知对应的主人"""
        if not r or self.notifier is None:
            return
        name = self._card_info(r["card_type"], r["wife_id"])[0] if "card_type" in r else ""
        if action == "buy":
            self._notify(r["seller_id"], f"【卡牌市场】您出售的「{name}」（情愫 {r['sense']}%）已被购买，"
                                         f"扣除 {self._tax_text()}% 的税后获得 {fmt_coins(r['net'])} 金币。")
        elif action == "respond":
            self._notify(r["requester_id"], f"【卡牌市场】有人回应了您对「{name}」的求购（情愫 {r['sense']}%），"
                                            f"请前往处理：{self.make_request_link(r['requester_id'], r['request_id'])}")
        elif action == "accept":
            self._notify(r["responder_id"], f"【卡牌市场】您对「{name}」的回应已被同意，获得 {fmt_coins(r['net'])} 金币。")
        elif action == "reject":
            self._notify(r["responder_id"], f"【卡牌市场】您对「{name}」的回应被拒绝了，卡牌已退回您的背包。")
        if action in ("accept", "cancel_request"):  # 求购结束时，其余等待中的回应视为被拒绝
            why = "求购者选择了其他回应" if action == "accept" else "求购已被取消"
            for c in r.get("auto_rejected", []):
                self._notify(c["user_id"], f"【卡牌市场】您对「{name}」的回应被拒绝了（{why}），卡牌已退回您的背包。")

    @staticmethod
    def _hilo_image(wid: str) -> Optional[Tuple[bytes, str]]:
        """每次直接请求源站，不读写图鉴的内存缓存，不落盘。"""
        import requests
        max_size = 8 * 1024 * 1024
        try:
            with requests.get(IMAGE_API.format(wid), headers=IMAGE_HEADERS,
                              stream=True, timeout=(2, 3)) as response:
                mime = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
                if response.status_code != 200 or not mime.startswith("image/"):
                    return None
                if int(response.headers.get("Content-Length") or 0) > max_size:
                    return None
                with BytesIO() as buf:
                    for chunk in response.iter_content(65536):
                        if buf.tell() + len(chunk) > max_size:
                            return None
                        buf.write(chunk)
                    if buf.tell():
                        return buf.getvalue(), mime
        except (requests.RequestException, ValueError) as exc:
            logger.info(f"【Hi-Lo】成员 {wid} 取图失败: {exc}")
        return None

    def _checked_member_id(self) -> Optional[str]:
        """逐一验证，验证后只返回成员编号，图片不进入游戏状态。"""
        from PIL import Image
        if not self.star_catalog:
            return None
        for wid in self.star_catalog.member_candidates(5):
            result = self._hilo_image(wid)
            if not result:
                continue
            try:
                with BytesIO(result[0]) as buf, Image.open(buf) as image:
                    if min(image.size) < 48 or image.width * image.height > 20000000:
                        continue
                    image.load()
                return wid
            except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
                logger.info(f"【Hi-Lo】跳过损坏的图片 {wid}: {exc}")
        return None

    def fetch_image(self, wife_id: str) -> Optional[Tuple[bytes, str]]:
        """代理拉取成员照片（源站需要 Referer），带内存缓存；失败返回 None"""
        now = time.time()
        with self._img_lock:
            hit = self._img_cache.get(wife_id)
            if hit and (hit[1] is not None or now - hit[0] < 600):
                return hit[1]
        result: Optional[Tuple[bytes, str]] = None
        try:
            import requests
            resp = requests.get(IMAGE_API.format(wife_id), headers=IMAGE_HEADERS, timeout=5)
            ctype = resp.headers.get("Content-Type", "image/jpeg")
            if resp.status_code == 200 and ctype.startswith("image/") and resp.content:
                result = (resp.content, ctype)
        except Exception as e:
            logger.info(f"【兑换WebUI】成员照片获取失败 {wife_id}: {e}")
        with self._img_lock:
            if len(self._img_cache) >= 600:
                self._img_cache.clear()
            self._img_cache[wife_id] = (now, result)
        return result


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _make_handler(webui: WebUI):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ylgwlo"

        def log_message(self, fmt, *args):  # 静音默认访问日志
            pass

        # ---- helpers ----
        def _send(self, code: int, body: bytes, ctype: str, extra: Optional[Dict[str, str]] = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, data: Dict[str, Any]):
            self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8", {"Cache-Control": "no-store"})

        def _text(self, code: int, text: str):
            self._send(code, text.encode("utf-8"), "text/plain; charset=utf-8")

        def _user_from_token(self, token: str) -> Optional[int]:
            if not TOKEN_RE.match(token):
                return None
            return webui.tokens.resolve(token)

        def _invalid_page(self):
            try:
                page = (WEB_DIR / "invalid.html").read_bytes()
            except OSError:
                return self._text(404, "链接无效或已失效，请重新私聊机器人获取")
            return self._send(404, page, "text/html; charset=utf-8", {"Cache-Control": "no-store"})

        def _account_stream(self, uid):
            self.close_connection = True
            try:
                self.connection.settimeout(10)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-store, no-transform")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                if uid is None:
                    data = json.dumps({"invalid": True, "error": "链接无效或已失效"})
                    self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
                    return
                with closing(webui.accounts.messages(uid)) as messages:
                    for event in messages:
                        self.wfile.write(event)
                        self.wfile.flush()
            except OSError:
                pass  # 关闭标签页、切换页面或网络断开

        # ---- routes ----
        def do_GET(self):
            try:
                parts = [p for p in urlsplit(self.path).path.split("/") if p]
                if len(parts) == 4 and parts[0] == "d" and parts[2] in ("0", "1") and parts[3]:
                    if self._user_from_token(parts[1]) is None:
                        return self._invalid_page()
                    html = (WEB_DIR / "detail.html").read_bytes()
                    return self._send(200, html, "text/html; charset=utf-8", {"Cache-Control": "no-store"})
                if len(parts) == 3 and parts[0] == "r" and parts[2].isdigit():
                    if self._user_from_token(parts[1]) is None:
                        return self._invalid_page()
                    html = (WEB_DIR / "request.html").read_bytes()
                    return self._send(200, html, "text/html; charset=utf-8", {"Cache-Control": "no-store"})
                if len(parts) == 3 and parts[0] == "api" and parts[2] in ("market", "request", "request_cards", "group", "detail"):
                    uid = self._user_from_token(parts[1])
                    if uid is None:
                        return self._json(404, {"ok": False, "invalid": True, "error": "链接无效或已失效"})
                    if parts[2] == "market":
                        return self._json(200, webui.build_market(uid))
                    if parts[2] == "group":
                        return self._json(200, webui.build_group(uid))
                    if parts[2] == "detail":
                        q = parse_qs(urlsplit(self.path).query)
                        code, data = webui.build_detail(uid, (q.get("type") or [""])[0], (q.get("id") or [""])[0])
                        return self._json(code, data)
                    rid = (parse_qs(urlsplit(self.path).query).get("id") or [""])[0]
                    if not rid.isdigit() or len(rid) > 11:
                        return self._json(400, {"ok": False, "error": "参数错误"})
                    build = webui.build_request_view if parts[2] == "request" else webui.build_request_cards
                    code, data = build(uid, int(rid))
                    return self._json(code, data)
                if len(parts) == 2 and parts[0] in ("w", "g"):   # w=卡牌页，g=游戏页
                    if self._user_from_token(parts[1]) is None:
                        return self._invalid_page()
                    html = (WEB_DIR / ("index.html" if parts[0] == "w" else "game.html")).read_bytes()
                    return self._send(200, html, "text/html; charset=utf-8", {"Cache-Control": "no-store"})
                if len(parts) == 3 and parts[0] == "api" and parts[2] == "account":
                    return self._account_stream(self._user_from_token(parts[1]))
                if len(parts) == 3 and parts[0] == "api" and parts[2] == "state":
                    uid = self._user_from_token(parts[1])
                    if uid is None:
                        return self._json(404, {"ok": False, "invalid": True, "error": "链接无效或已失效"})
                    lite = parse_qs(urlsplit(self.path).query).get("lite") == ["1"]
                    state = webui.build_state(uid, lite)
                    if state is None:
                        return self._json(404, {"ok": False, "error": "账号不存在"})
                    return self._json(200, state)
                if len(parts) == 3 and parts[0] == "api" and parts[2] == "idol":
                    uid = self._user_from_token(parts[1])
                    if uid is None:
                        return self._json(404, {"ok": False, "invalid": True, "error": "链接无效或已失效"})
                    return self._json(200, webui.build_idol_view(uid))
                if len(parts) == 3 and parts[0] == "api" and parts[2] == "star48":
                    uid = self._user_from_token(parts[1])
                    if uid is None:
                        return self._json(404, {"ok": False, "invalid": True, "error": "链接无效或已失效"})
                    by = (parse_qs(urlsplit(self.path).query).get("by") or ["period"])[0]
                    return self._json(200, webui.build_star48_view(uid, by))
                if len(parts) == 2 and parts[0] == "reward":
                    if self._user_from_token(parts[1]) is None:
                        return self._invalid_page()
                    html = (WEB_DIR / "reward.html").read_bytes()
                    return self._send(200, html, "text/html; charset=utf-8", {"Cache-Control": "no-store"})
                if len(parts) == 3 and parts[0] == "api" and parts[2] == "rewards":
                    uid = self._user_from_token(parts[1])
                    if uid is None:
                        return self._json(404, {"ok": False, "invalid": True, "error": "链接无效或已失效"})
                    if not webui.db.rewards_ready:
                        return self._json(503, {"ok": False, "error": "奖励暂不可用，请联系管理员检查建表权限"})
                    return self._json(200, {"ok": True, "rewards": webui.rewards.listing(uid)})
                if len(parts) == 2 and parts[0] == "static" and parts[1] in SHARED_FILES:
                    data = (WEB_DIR / parts[1]).read_bytes()
                    return self._send(200, data, SHARED_FILES[parts[1]], {"Cache-Control": "no-cache"})
                if len(parts) == 2 and parts[0] == "static" and parts[1] in STATIC_FILES:
                    data = (WEB_DIR / STATIC_FILES[parts[1]]).read_bytes()
                    return self._send(200, data, "image/webp", {"Cache-Control": "public, max-age=86400"})
                if len(parts) == 2 and parts[0] == "img" and parts[1].isdigit() and len(parts[1]) <= 12:
                    hilo = parse_qs(urlsplit(self.path).query).get("hilo") == ["1"]
                    img = webui._hilo_image(parts[1]) if hilo else webui.fetch_image(parts[1])
                    if img is None:
                        return self._text(404, "no image")
                    cache = "private, max-age=86400" if hilo else "public, max-age=86400"
                    return self._send(200, img[0], img[1], {"Cache-Control": cache})
                self._text(404, "Not Found")
            except Exception as e:
                logger.error(f"【兑换WebUI】GET 处理错误: {e}", exc_info=True)
                self._json(500, {"ok": False, "error": "服务器错误"})

        def do_POST(self):
            try:
                parts = [p for p in urlsplit(self.path).path.split("/") if p]
                if len(parts) != 3 or parts[0] != "api" or parts[2] not in ("entry", "redeem", "lock", "game", "claim") + MARKET_ACTIONS:
                    return self._text(404, "Not Found")
                uid = self._user_from_token(parts[1])
                if uid is None:
                    return self._json(404, {"ok": False, "invalid": True, "error": "链接无效或已失效"})
                length = int(self.headers.get("Content-Length") or 0)
                if length < 0 or length > 64 * 1024:
                    return self._json(413, {"ok": False, "error": "请求过大"})
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                except (ValueError, UnicodeDecodeError):
                    return self._json(400, {"ok": False, "error": "参数错误"})
                body = body if isinstance(body, dict) else {}
                if parts[2] == "game":
                    if not webui.db.games_ready:
                        return self._json(503, {"ok": False, "error": "游戏暂不可用，请联系管理员检查建表权限"})
                    try:
                        code, data = 200, webui.games.handle(uid, body)
                    except ImageUnavailable as e:
                        code, data = 503, {"ok": False, "imageUnavailable": True, "error": str(e)}
                    except GameError as e:
                        code, data = 400, {"ok": False, "error": str(e)}
                elif parts[2] == "claim":
                    if not webui.db.rewards_ready:
                        return self._json(503, {"ok": False, "error": "奖励暂不可用"})
                    code, data = webui.rewards.claim(uid, str(body.get("type", "")))
                elif parts[2] == "entry":
                    code, data = webui.exchange_entry(uid)
                elif parts[2] == "lock":
                    code, data = webui.set_lock(uid, body)
                elif parts[2] in MARKET_ACTIONS:
                    code, data = webui.market_action(uid, parts[2], body)
                else:
                    code, data = webui.redeem(uid, body.get("ids"), str(body.get("kind", "48")))
                self._json(code, data)
            except Exception as e:
                logger.error(f"【兑换WebUI】POST 处理错误: {e}", exc_info=True)
                self._json(500, {"ok": False, "error": "服务器错误"})

    return Handler


class LoginFlow:
    """私聊「兑换」的账号选择流程"""

    PENDING_TTL = 300  # 秒

    def __init__(self, db, webui: WebUI):
        self.db = db
        self.webui = webui
        self._pending: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
        self._lock = threading.Lock()

    def start(self, qq: str) -> Tuple[str, Any]:
        """
        按 QQ 号检查系统中有几个账号（每个账号对应一个群）。返回:
          ("none", None)            无账号
          ("link", url)             只有一个账号，直接给链接
          ("choose", [账号, ...])    多个账号，需要用户回复序号选择
        """
        accounts = self.db.get_accounts_by_qq(qq)
        if not accounts:
            return "none", None
        if len(accounts) == 1:
            return "link", self.webui.make_link(int(accounts[0]["id"]))
        with self._lock:
            self._pending[qq] = (time.time(), accounts)
        return "choose", accounts

    def has_pending(self, qq: str) -> bool:
        with self._lock:
            item = self._pending.get(qq)
            if not item:
                return False
            if time.time() - item[0] > self.PENDING_TTL:
                self._pending.pop(qq, None)
                return False
            return True

    def choose(self, qq: str, text: str) -> Optional[Tuple[str, Any]]:
        """
        处理用户对选项的回复。
        返回 None 表示这条消息与选择无关；("link", url)；("invalid", 选项数)
        """
        if not self.has_pending(qq) or not text.isdigit():
            return None
        with self._lock:
            item = self._pending.get(qq)
            if not item:
                return None
            accounts = item[1]
            n = int(text)
            if 1 <= n <= len(accounts):
                self._pending.pop(qq, None)
                return "link", self.webui.make_link(int(accounts[n - 1]["id"]))
            return "invalid", len(accounts)
