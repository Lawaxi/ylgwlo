"""QQ 群成员昵称缓存：群号 -> QQ 号 -> 昵称。

昵称与群有关（群名片优先），所以缓存先按群号分组，再按个人 QQ 号记录。
优先通过 bot 的 get_group_member_info 获取；群里有人发言时也顺手记录发言者昵称，作为 bot 拉不到时的兜底。
"""
import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from astrbot.api import logger

NAME_CACHE_FILE = "redeem_nick_cache.json"
NAME_REFRESH_SECONDS = 600
MAX_NAME_LEN = 64          # 昵称可能无限长：这里先截断，页面上再用省略号控制显示宽度


class MemberNames:
    def __init__(self, cache_file: str = NAME_CACHE_FILE):
        self.cache_file = cache_file
        self.bot = None
        self.bot_getter = None            # 可选：还没收到过消息时，从 AstrBot 平台实例获取 bot
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.names: Dict[str, Dict[str, str]] = {}          # 群号 -> QQ -> 昵称（get_group_member_info，群名片优先）
        self.sender_names: Dict[str, Dict[str, str]] = {}   # 群号 -> QQ -> 发言时记录的昵称，仅作兜底
        self.fetched_at: Dict[Tuple[str, str], float] = {}
        self._lock = threading.Lock()
        self._warn_at = 0.0
        self._load()

    # ---------------- 缓存文件 ----------------

    def _load(self):
        try:
            if Path(self.cache_file).exists():
                with open(self.cache_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                for gid, members in (data or {}).items():
                    if isinstance(members, dict):             # 旧格式（只按 QQ 记录）会被忽略
                        self.names[str(gid)] = {str(q): str(n) for q, n in members.items()}
        except Exception as e:
            logger.error(f"读取昵称缓存失败: {e}")

    def _save(self):
        try:
            with self._lock:
                snapshot = {g: dict(m) for g, m in self.names.items()}
            with open(self.cache_file, "w", encoding="utf-8") as f:
                json.dump(snapshot, f, ensure_ascii=False)
        except Exception as e:
            logger.error(f"保存昵称缓存失败: {e}")

    # ---------------- 来源：bot / 群消息 ----------------

    def set_bot(self, bot, loop):
        if bot is not None:
            self.bot = bot
        if loop is not None:
            self.loop = loop

    def note_sender(self, group_id, qq, name: str):
        """群里有人发言时顺手记录昵称（bot 拉不到时的兜底）"""
        if name:
            with self._lock:
                self.sender_names.setdefault(str(group_id), {})[str(qq)] = name

    def get_bot(self):
        return self._get_bot()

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

    async def _fetch_one(self, bot, group_id: str, qq: str):
        try:
            info = await bot.get_group_member_info(group_id=int(group_id), user_id=int(qq))
            return qq, (info.get("card") or info.get("nickname") or "")
        except Exception as e:
            logger.error(f"获取群 {group_id} 成员 {qq} 信息失败: {e}")
            return qq, ""

    async def _fetch_many(self, bot, group_id: str, qqs: List[str]):
        sem = asyncio.Semaphore(10)          # 群很大时不要一次性并发太多请求

        async def one(q):
            async with sem:
                return await self._fetch_one(bot, group_id, q)
        return await asyncio.gather(*(one(q) for q in qqs))

    # ---------------- 刷新 / 查询 ----------------

    def _refresh(self, group_id: str, qqs: List[str]):
        """只刷新过期（或没有缓存）的用户"""
        now = time.time()
        bot = self._get_bot()
        if bot is None or self.loop is None:
            if now - self._warn_at > 60:
                self._warn_at = now
                logger.warning("暂时无法获取群昵称：还没有拿到 bot，请先在群里发一条消息后刷新页面")
            return
        stale = [q for q in qqs if now - self.fetched_at.get((group_id, q), 0) > NAME_REFRESH_SECONDS]
        if not stale:
            return
        try:
            fut = asyncio.run_coroutine_threadsafe(self._fetch_many(bot, group_id, stale), self.loop)
            results = fut.result(timeout=30)
        except Exception as e:
            logger.error(f"获取群成员昵称失败: {e}")
            return
        changed = False
        with self._lock:
            group = self.names.setdefault(group_id, {})
            for qq, name in results:
                if name:
                    if group.get(qq) != name:
                        group[qq] = name
                        changed = True
                    self.fetched_at[(group_id, qq)] = now
                else:
                    # 失败后 1 分钟再重试
                    self.fetched_at[(group_id, qq)] = now - NAME_REFRESH_SECONDS + 60
        if changed:
            self._save()

    def get_names(self, group_id, qqs: List[str]) -> Dict[str, str]:
        """某个群里这些 QQ 号的昵称：群名片/昵称 -> 发言时记录的昵称 -> QQ 号"""
        gid = str(group_id)
        qqs = [str(q) for q in qqs]
        self._refresh(gid, qqs)
        with self._lock:
            cached = self.names.get(gid, {})
            seen = self.sender_names.get(gid, {})
            return {q: (cached.get(q) or seen.get(q) or q)[:MAX_NAME_LEN] for q in qqs}
