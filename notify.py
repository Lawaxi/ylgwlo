"""机器人主动私聊通知：出售成交、求购被回应、回应被接受 / 拒绝时，通知对应的主人。

交易操作在 WebUI 的 HTTP 线程里完成，而发消息要用 AstrBot 事件循环里的 bot，
所以这里把发送任务投递到事件循环里（不阻塞 HTTP 响应，发送失败只记日志）。
注意：OneBot 11 只能私聊好友，对方不是好友时发送会失败（日志里有提示）。
"""
import asyncio

from astrbot.api import logger


class Notifier:
    def __init__(self, names, enabled: bool = True):
        self.names = names            # MemberNames：提供 bot 和事件循环
        self.enabled = enabled

    def send(self, qq: str, text: str):
        if not self.enabled or not qq or not text:
            return
        bot = self.names.get_bot()
        loop = self.names.loop
        if bot is None or loop is None:
            logger.warning("【通知】还没有拿到 bot，无法发送私聊通知（请先让机器人收到一条消息）")
            return
        try:
            asyncio.run_coroutine_threadsafe(self._send(bot, qq, text), loop)
        except Exception as e:
            logger.warning(f"【通知】投递发送任务失败: {e}")

    @staticmethod
    async def _send(bot, qq: str, text: str):
        try:
            await bot.send_private_msg(user_id=int(qq), message=[{"type": "text", "data": {"text": text}}])
        except Exception as e:
            logger.warning(f"【通知】向 {qq} 发送私聊通知失败（对方可能不是好友）: {e}")
