"""每日 UP 记录：ylgwlo 插件每天重置时间会重新抽取各群的 UP 成员并覆盖写入 up_members.json（{群号: 成员sid}），
昨天的内容随之消失。这里在重置时间之后 1 分钟读取该文件，把当天各群的 UP 成员存进 up_history 表（只记录日期）。
"""
import asyncio
import json
from datetime import date, datetime, time, timedelta, tzinfo
from pathlib import Path
from typing import Dict, Optional, Tuple

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

from astrbot.api import logger

DELAY_MINUTES = 1   # 比 ylgwlo 的重置时间晚 1 分钟读取，确保它已经抽好并写入文件


def parse_hhmm(value, default: time = time(8, 0)) -> time:
    """把 "8:00" / "08:00" / "8点" 解析为 time，失败返回默认值"""
    if isinstance(value, time):
        return value
    text = str(value or "").strip().replace("：", ":").replace("点", ":").replace("时", ":").rstrip(":").strip()
    if not text:
        return default
    try:
        parts = [int(p) for p in text.split(":") if p.strip() != ""]
        return time(parts[0], parts[1] if len(parts) > 1 else 0, parts[2] if len(parts) > 2 else 0)
    except (ValueError, IndexError):
        return default


def get_tz(name: str) -> Optional[tzinfo]:
    if not name or ZoneInfo is None:
        return None
    try:
        return ZoneInfo(name)
    except Exception:
        return None


class UpRecorder:
    def __init__(self, db, up_file: str = "up_members.json", reset_time: time = time(8, 0), tz: Optional[tzinfo] = None):
        self.db = db
        self.up_file = Path(up_file)
        self.reset_time = reset_time
        self.tz = tz

    def _now(self) -> datetime:
        return datetime.now(self.tz) if self.tz else datetime.now()

    def _combine(self, day: date, t: time) -> datetime:
        return datetime.combine(day, t, tzinfo=self.tz) if self.tz else datetime.combine(day, t)

    def window(self, day: date) -> Tuple[int, int]:
        """某天 UP 生效的时间范围 [当天重置时间, 次日重置时间)，返回 epoch 秒"""
        start = self._combine(day, self.reset_time)
        return int(start.timestamp()), int((start + timedelta(days=1)).timestamp())

    def _target(self, day: date) -> datetime:
        return self._combine(day, self.reset_time) + timedelta(minutes=DELAY_MINUTES)

    def _read_file(self) -> Dict[str, str]:
        try:
            with open(self.up_file, "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            logger.warning(f"【UP记录】找不到 {self.up_file}，请在配置里填写 ylgwlo 插件的 up_members.json 路径")
            return {}
        except Exception as e:
            logger.error(f"【UP记录】读取 {self.up_file} 失败: {e}")
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(g): str(s) for g, s in data.items() if str(g).strip() and str(s).strip()}

    def record_today(self, overwrite: bool) -> int:
        """读取 up_members.json，把今天各群的 UP 成员存进 up_history；overwrite=False 时已有的不覆盖"""
        ups = self._read_file()
        if not ups:
            return 0
        day = self._now().date()
        self.db.save_up_members(day, ups, overwrite)
        logger.info(f"【UP记录】已记录 {day} 的 UP 成员：{len(ups)} 个群")
        return len(ups)

    async def run(self):
        """启动时补录（程序在重置时间之后才启动、错过了当天的读取），之后每天在重置时间 + 1 分钟读取"""
        try:
            if self._now() >= self._target(self._now().date()):
                await asyncio.to_thread(self.record_today, False)
        except Exception as e:
            logger.error(f"【UP记录】启动补录失败: {e}", exc_info=True)
        while True:
            now = self._now()
            target = self._target(now.date())
            if target <= now:
                target += timedelta(days=1)
            await asyncio.sleep(max((target - self._now()).total_seconds(), 1))
            try:
                await asyncio.to_thread(self.record_today, True)
            except Exception as e:
                logger.error(f"【UP记录】记录失败: {e}", exc_info=True)
