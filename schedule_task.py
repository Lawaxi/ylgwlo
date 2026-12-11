import asyncio
from datetime import datetime, time, tzinfo
from typing import Callable, Optional
import threading

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

from astrbot.api import logger


def parse_hhmm(value, default: time = time(8, 0)) -> time:
    """把 "8:00" / "08:00" / "8点" / "8:30:15" 解析为 time，失败返回默认值"""
    if isinstance(value, time):
        return value
    text = str(value or "").strip().replace("：", ":").replace("点", ":").replace("时", ":")
    text = text.rstrip(":").strip()
    if not text:
        return default
    try:
        parts = [int(p) for p in text.split(":") if p.strip() != ""]
        hour = parts[0]
        minute = parts[1] if len(parts) > 1 else 0
        second = parts[2] if len(parts) > 2 else 0
        return time(hour, minute, second)
    except (ValueError, IndexError):
        return default


def get_tz(name: str) -> Optional[tzinfo]:
    """获取时区，失败返回 None（使用系统本地时区）"""
    if not name or ZoneInfo is None:
        return None
    try:
        return ZoneInfo(name)
    except Exception:
        return None

class ScheduleTask:
    """定时任务管理"""
    
    def __init__(self, tz: Optional[tzinfo] = None):
        self.tasks: dict = {}
        self.running = False
        self.thread: Optional[threading.Thread] = None
        self.tz = tz

    def _now(self) -> datetime:
        return datetime.now(self.tz) if self.tz else datetime.now()
    
    def add_daily_task(self, task_name: str, task_func: Callable, run_time: time):
        """添加每日定时任务
        
        Args:
            task_name: 任务名称
            task_func: 异步执行函数
            run_time: 执行时间 (HH:MM)
        """
        now = self._now()
        # 若添加任务时今天的执行时间已过，视为今天已执行，避免启动/重载插件时立刻触发一次
        last_run = now if now.time() >= run_time else None
        self.tasks[task_name] = {
            'type': 'daily',
            'func': task_func,
            'time': run_time,
            'last_run': last_run
        }
    
    def add_interval_task(self, task_name: str, task_func: Callable, interval_seconds: int):
        """添加固定间隔任务
        
        Args:
            task_name: 任务名称
            task_func: 异步执行函数
            interval_seconds: 间隔秒数
        """
        self.tasks[task_name] = {
            'type': 'interval',
            'func': task_func,
            'interval': interval_seconds,
            'last_run': None
        }
    
    async def _check_and_run_tasks(self):
        """检查并执行任务"""
        now = self._now()
        
        for task_name, task_info in list(self.tasks.items()):
            try:
                if task_info['type'] == 'daily':
                    run_time = task_info['time']
                    current_time = now.time()
                    
                    if (current_time >= run_time and 
                        (task_info['last_run'] is None or 
                         task_info['last_run'].date() != now.date())):
                        
                        task_info['last_run'] = now  # 先记录，防止任务异常时每秒重复触发
                        await task_info['func']()
                        logger.info(f"Executed daily task: {task_name}")
                
                elif task_info['type'] == 'interval':
                    interval = task_info['interval']
                    last_run = task_info['last_run']
                    
                    if last_run is None:
                        await task_info['func']()
                        task_info['last_run'] = now
                        logger.info(f"Executed interval task: {task_name} (first run)")
                    else:
                        elapsed = (now - last_run).total_seconds()
                        if elapsed >= interval:
                            await task_info['func']()
                            task_info['last_run'] = now
                            logger.info(f"Executed interval task: {task_name}")
            
            except Exception as e:
                logger.error(f"Error executing task {task_name}: {e}", exc_info=True)
    
    async def start(self):
        """启动任务调度器"""
        self.running = True
        logger.info("Task scheduler started")
        
        while self.running:
            try:
                await self._check_and_run_tasks()
                await asyncio.sleep(1)
            except Exception as e:
                logger.error(f"Error in task scheduler: {e}", exc_info=True)
                await asyncio.sleep(1)
    
    def stop(self):
        """停止任务调度器"""
        self.running = False
        logger.info("Task scheduler stopped")

class WifeLotterySchedule:
    """老婆抽奖的定时任务管理"""
    
    def __init__(self, handler, reset_time: time = time(8, 0), tz: Optional[tzinfo] = None,
                 on_new_idols: Optional[Callable] = None):
        self.handler = handler
        self.on_new_idols = on_new_idols
        self.reset_time = reset_time
        self.scheduler = ScheduleTask(tz)
        self._setup_tasks()
    
    def _setup_tasks(self):
        """设置所有定时任务"""
        
        self.scheduler.add_daily_task(
            'reset_daily',
            self._reset_daily,
            self.reset_time
        )
        
        self.scheduler.add_daily_task(
            'check_new_idols',
            self._check_new_idols,
            self.reset_time
        )
        
        self.scheduler.add_interval_task(
            'check_lottery',
            self._check_lottery,
            7200  # 2小时
        )
    
    async def _reset_daily(self):
        """每日重置：清除每日第一标记，重置所有人的冷却，每人重置后可连抽两次"""
        try:
            await asyncio.to_thread(self.handler.reset_daily)
            logger.info(f"每日重置完成（重置时间 {self.reset_time.strftime('%H:%M')}）")
        except Exception as e:
            logger.error(f"Error in daily reset: {e}", exc_info=True)
    
    async def _check_new_idols(self):
        """每日再获取一次 catalog，把新增的团体/solo 追加到 json，并播报"""
        try:
            names = await asyncio.to_thread(self.handler.config.update_new_idols)
        except Exception as e:
            logger.error(f"Error in checking new idols: {e}", exc_info=True)
            return
        if names:
            logger.info(f"新增团体：{','.join(names)}")
            if self.on_new_idols:
                try:
                    await self.on_new_idols(names)
                except Exception as e:
                    logger.error(f"Error in new idols callback: {e}", exc_info=True)
    
    async def _check_lottery(self):
        """定期检查抽奖状态"""
        try:
            logger.debug("Lottery status check completed")
        except Exception as e:
            logger.error(f"Error in lottery check: {e}", exc_info=True)
    
    async def start(self):
        """启动定时任务"""
        await self.scheduler.start()
    
    def stop(self):
        """停止定时任务"""
        self.scheduler.stop()

"""
from wife_handler import WifeHandler
from schedule_task import WifeLotterySchedule

handler = WifeHandler(config, db)

schedule = WifeLotterySchedule(handler)

asyncio.create_task(schedule.start())
"""
