"""兑换 WebUI：金币 / 抽奖次数 / 卡牌兑换。

- 纯标准库 HTTP 服务（线程），不引入额外依赖
- 无登录界面：用户私聊机器人「兑换」，机器人发送带 token 的链接
- token 仅保存在内存中，机器人（进程）不重启则始终有效
"""
import json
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

from .database import RedeemBlocked

WEB_DIR = Path(__file__).parent / "web"
STATIC_FILES = {
    "primogem.webp": "Item_Primogem.webp",
    "fate.webp": "Item_Intertwined_Fate.webp",
}
KINDS = ("48", "idol")  # 卡牌类型：48 / 地偶
IMAGE_API = "https://www.snh48.com/images/member/zp_{}.jpg"
IMAGE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Referer": "https://www.snh48.com/",
}
MAX_REDEEM_PER_REQUEST = 500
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


class WebUI:
    def __init__(self, db, host: str = "0.0.0.0", port: int = 5052, root: str = "",
                 entry_cost: int = 20, threshold: int = 80, catalog=None, star_catalog=None):
        self.db = db
        self.host = host
        self.port = int(port)
        self.root = (root or "").strip().rstrip("/") or f"http://localhost:{self.port}"
        self.entry_cost = int(entry_cost)
        self.threshold = int(threshold)
        self.catalog = catalog  # 地偶图鉴（IdolCatalog），可为 None
        self.star_catalog = star_catalog  # 48 图鉴（StarCatalog），可为 None
        self.tokens = TokenStore()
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
        self._thread.start()
        logger.info(f"【兑换WebUI】已启动 {self.host}:{self.port}，链接前缀 {self.root}")
        return True

    def stop(self):
        if self._server:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception as e:
                logger.error(f"【兑换WebUI】停止失败：{e}")
            self._server = None

    def make_link(self, user_id: int) -> str:
        return f"{self.root}/w/{self.tokens.issue(user_id)}"

    # ---------------- 业务 ----------------

    def build_state(self, user_id: int) -> Optional[Dict[str, Any]]:
        user = self.db.get_user(user_id)
        if not user:
            return None
        cards = self.db.get_unredeemed_cards(user_id)
        return {
            "ok": True,
            "uid": f"{int(user['id']):05d}",
            "coins": fmt_coins(user["coins"]),
            "entries": int(user["entries"]),
            "entry_cost": self.entry_cost,
            "threshold": self.threshold,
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

        # ---- routes ----
        def do_GET(self):
            try:
                parts = [p for p in urlsplit(self.path).path.split("/") if p]
                if len(parts) == 2 and parts[0] == "w":
                    if self._user_from_token(parts[1]) is None:
                        try:
                            page = (WEB_DIR / "invalid.html").read_bytes()
                        except OSError:
                            return self._text(404, "链接无效或已失效，请重新私聊机器人获取")
                        return self._send(404, page, "text/html; charset=utf-8", {"Cache-Control": "no-store"})
                    html = (WEB_DIR / "index.html").read_bytes()
                    return self._send(200, html, "text/html; charset=utf-8", {"Cache-Control": "no-store"})
                if len(parts) == 3 and parts[0] == "api" and parts[2] == "state":
                    uid = self._user_from_token(parts[1])
                    if uid is None:
                        return self._json(404, {"ok": False, "invalid": True, "error": "链接无效或已失效"})
                    state = webui.build_state(uid)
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
                if len(parts) == 2 and parts[0] == "static" and parts[1] in STATIC_FILES:
                    data = (WEB_DIR / STATIC_FILES[parts[1]]).read_bytes()
                    return self._send(200, data, "image/webp", {"Cache-Control": "public, max-age=86400"})
                if len(parts) == 2 and parts[0] == "img" and parts[1].isdigit() and len(parts[1]) <= 12:
                    img = webui.fetch_image(parts[1])
                    if img is None:
                        return self._text(404, "no image")
                    return self._send(200, img[0], img[1], {"Cache-Control": "public, max-age=86400"})
                self._text(404, "Not Found")
            except Exception as e:
                logger.error(f"【兑换WebUI】GET 处理错误: {e}", exc_info=True)
                self._json(500, {"ok": False, "error": "服务器错误"})

        def do_POST(self):
            try:
                parts = [p for p in urlsplit(self.path).path.split("/") if p]
                if len(parts) != 3 or parts[0] != "api" or parts[2] not in ("entry", "redeem", "lock"):
                    return self._text(404, "Not Found")
                uid = self._user_from_token(parts[1])
                if uid is None:
                    return self._json(404, {"ok": False, "invalid": True, "error": "链接无效或已失效"})
                length = int(self.headers.get("Content-Length") or 0)
                if length > 64 * 1024:
                    return self._json(413, {"ok": False, "error": "请求过大"})
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                except (ValueError, UnicodeDecodeError):
                    return self._json(400, {"ok": False, "error": "参数错误"})
                body = body if isinstance(body, dict) else {}
                if parts[2] == "entry":
                    code, data = webui.exchange_entry(uid)
                elif parts[2] == "lock":
                    code, data = webui.set_lock(uid, body)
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
