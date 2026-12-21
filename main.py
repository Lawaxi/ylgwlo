import asyncio
from pathlib import Path

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star

from .database import Database
from .idol_data import IdolCatalog
from .names import MemberNames
from .notify import Notifier
from .up_recorder import UpRecorder, get_tz, parse_hhmm
from .star48_data import StarCatalog
from .webui import LoginFlow, WebUI


class YlgwloRedeemPlugin(Star):
    """ylgwlo 兑换插件：私聊「兑换」获取带 token 的链接 -> WebUI 兑换抽奖次数 / 卡牌换金币"""

    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.cfg = config

        raw_cmds = str(config.get("redeem", "兑换"))
        self.commands = [c.strip() for c in raw_cmds.split(",") if c.strip()] or ["兑换"]

        self.db = Database({
            "host": config.get("db_host"),
            "port": config.get("db_port"),
            "user": config.get("db_user"),
            "password": config.get("db_password"),
            "database": config.get("db_name"),
            "tax_rate": config.get("tax_rate", 4),
        })

        # 群成员昵称缓存：bot 和事件循环从收到的消息里记下；还没收到过消息时从平台实例里取 bot
        self.names = MemberNames()
        self.names.bot_getter = self._platform_bot
        try:
            self.names.loop = asyncio.get_running_loop()
        except RuntimeError:
            pass

        self.up_recorder = UpRecorder(
            self.db, "up_members.json",
            parse_hhmm(config.get("reset_time", "08:00")),
            get_tz(str(config.get("reset_timezone", "Asia/Shanghai") or "").strip()),
        )
        self._up_task = None
        try:
            self._up_task = asyncio.create_task(self.up_recorder.run())
        except RuntimeError:
            logger.error("【UP记录】没有运行中的事件循环，无法启动每日记录任务")

        self.webui = None
        self.login = None
        if config.get("web_enable", True):
            web_root = str(config.get("web_root", "") or "").strip()
            try:
                amounts = str(config.get("hilo_bets", "10,20,50")).replace("，", ",").split(",")
                hilo_bets = sorted(set(int(x.strip()) for x in amounts))
                if not 1 <= len(hilo_bets) <= 4 or not 10 <= hilo_bets[0] <= hilo_bets[-1] <= 999:
                    raise ValueError
            except (TypeError, ValueError):
                logger.warning("【游戏】Hi-Lo 注额配置无效，使用 10、20、50 金币")
                hilo_bets = None
            try:
                hilo_limit = int(config.get("hilo_limit", 1000))
                if not 2 * max(hilo_bets or [50]) <= hilo_limit <= 999999:
                    raise ValueError
            except (TypeError, ValueError):
                hilo_limit = max(1000, 2 * max(hilo_bets or [50]))
                logger.warning(f"【游戏】领取上限配置无效，使用 {hilo_limit} 金币")
            self.webui = WebUI(
                self.db,
                host=str(config.get("web_host", "0.0.0.0") or "0.0.0.0"),
                port=int(config.get("web_port", 5052) or 5052),
                root=web_root,
                entry_cost=int(config.get("entry_cost", 20) or 20),
                threshold=int(config.get("bring_threshold", 80)),
                catalog=IdolCatalog(str(config.get("idol_data_file", "idol_schoid_json.json") or "idol_schoid_json.json")),
                star_catalog=StarCatalog(str(config.get("star_data_file", "star_data.json") or "star_data.json")),
                names=self.names,
                up_recorder=self.up_recorder,
                cooldown_table=config.get("cooldown_table", "lottery_cooldown"),
                idol_cooldown_table=config.get("idol_cooldown_table", ""),
                keno_up_rate=config.get("keno_up_rate", 6),
                disabled_games=config.get("disabled_games", ""),
                hilo_bets=hilo_bets,
                hilo_limit=hilo_limit,
                notifier=Notifier(self.names, bool(config.get("notify_enable", True))),
            )
            if self.webui.start():
                self.login = LoginFlow(self.db, self.webui)
                if not web_root:
                    logger.warning("【兑换WebUI】未配置 web_root，发送的链接将以 http://localhost:端口 开头，外部无法访问")
            else:
                self.webui = None

    # ---------------- 工具 ----------------

    def _platform_bot(self):
        """还没收到过任何消息时，从平台实例里取 aiocqhttp 的 bot"""
        try:
            for inst in list(getattr(self.context.platform_manager, "platform_insts", None) or []):
                if getattr(inst.meta(), "name", "") == "aiocqhttp" and hasattr(inst, "get_client"):
                    return inst.get_client()
        except Exception:
            pass
        return None

    def _remember(self, event: AstrMessageEvent):
        """记住 bot / 事件循环；群里有人发言时记录他的昵称（取不到群名片时的兜底）"""
        try:
            bot = getattr(event, "bot", None)
            if bot is not None:
                self.names.set_bot(bot, asyncio.get_running_loop())
            gid = event.get_group_id()
            if gid:
                self.names.note_sender(gid, event.get_sender_id(), event.get_sender_name())
        except Exception:
            pass

    @staticmethod
    def _private_source_group(event: AstrMessageEvent) -> str:
        """群临时会话事件里的来源群号，取不到返回空串"""
        raw = getattr(event.message_obj, "raw_message", None)
        gid = ""
        if isinstance(raw, dict):
            sender = raw.get("sender")
            gid = raw.get("group_id") or (sender.get("group_id") if isinstance(sender, dict) else "") or ""
        if not gid:
            gid = getattr(event.message_obj, "group_id", "") or ""
        return str(gid).strip() if gid else ""

    async def _group_label(self, event: AstrMessageEvent, group_id: str) -> str:
        try:
            info = await event.bot.get_group_info(group_id=int(group_id))
            name = info.get("group_name")
            if name:
                return f"{name}（{group_id}）"
        except Exception:
            pass
        return f"群 {group_id}"

    async def _tip_add_friend(self, event: AstrMessageEvent, qq: str, cmd: str):
        """在发起临时会话的群里 @ 对方，提示先添加好友（不在群里发链接）"""
        group_id = self._private_source_group(event)
        if not group_id:
            logger.warning(f"收到 {qq} 的群临时会话「{cmd}」，但事件中没有来源群号，无法在群里提示")
            return
        tip = self.cfg.get(
            "redeemTempFailMsg", "无法通过群临时会话发送兑换链接，请先添加机器人为好友，然后私聊发送「%s」"
        )
        try:
            tip = tip % cmd
        except (TypeError, ValueError):
            pass
        try:
            await event.bot.send_group_msg(
                group_id=int(group_id),
                message=[
                    {"type": "at", "data": {"qq": str(qq)}},
                    {"type": "text", "data": {"text": " " + tip}},
                ],
            )
        except Exception as e:
            logger.error(f"群内提示发送失败（群 {group_id}）: {e}")

    # ---------------- 私聊「兑换」 ----------------

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_private_redeem(self, event: AstrMessageEvent):
        """
        私聊「兑换」获取兑换链接。

        关于「群临时会话」：OneBot 11 标准只有 send_private_msg（发给好友），没有任何
        「回复/发送群临时会话」的 API，所以对方不是好友、从群里发起的临时会话，
        机器人无论怎么调用接口都回复不了（QQ 返回 retcode 1500：请先添加对方为好友）。
        好友私聊的消息事件 sub_type 是 "friend"；群临时会话的 sub_type 是 "group"，
        因此收到 sub_type == "group" 的「兑换」时，直接在群里 @ 对方提示先添加好友，然后 return，
        不再尝试发送私聊消息。
        """
        if not self.login:
            return
        self._remember(event)
        try:
            raw = getattr(event.message_obj, "raw_message", None)
            msg_type = raw.get("message_type") if isinstance(raw, dict) else None
            if msg_type == "group" or (msg_type is None and event.get_group_id()):
                return  # 普通群聊消息不处理

            text = (event.message_str or "").strip()
            if not text:
                return
            qq = str(event.get_sender_id())
            is_command = text in self.commands

            # 群临时会话：无法回复，在群里提示后直接结束
            if isinstance(raw, dict) and raw.get("sub_type") == "group":
                if is_command:  # 只对「兑换」指令提示，避免对临时会话里的其他消息刷屏
                    event.stop_event()
                    await self._tip_add_friend(event, qq, text)
                return

            # 一律按 QQ 号检查该用户在系统中有几个账号（每个账号对应一个群）
            if is_command:
                kind, payload = await asyncio.to_thread(self.login.start, qq)
            else:
                res = await asyncio.to_thread(self.login.choose, qq, text)
                if res is None:
                    return
                kind, payload = res

            event.stop_event()
            # 回复使用框架默认的私聊发送（即 send_private_msg）
            if kind == "none":
                yield event.plain_result(self.cfg.get("noAccountMsg", "无账号"))
            elif kind == "link":
                yield event.plain_result(self.cfg.get("redeemLinkMsg", "兑换链接：%s") % payload)
            elif kind == "invalid":
                yield event.plain_result(self.cfg.get("redeemChooseInvalidMsg", "序号无效，请回复 1-%d") % payload)
            else:  # choose
                lines = []
                for i, acc in enumerate(payload, 1):
                    lines.append(f"{i}、{await self._group_label(event, acc['group_id'])}")
                yield event.plain_result(
                    self.cfg.get("redeemChooseMsg", "检测到你有 %d 个账号，请回复序号选择：\n%s")
                    % (len(payload), "\n".join(lines))
                )
        except Exception as e:
            logger.error(f"私聊兑换处理错误: {e}", exc_info=True)
            yield event.plain_result(self.cfg.get("errorMsg", "系统错误，请稍后再试"))

    async def terminate(self):
        """插件卸载/重载时停止 WebUI 和每日 UP 记录任务"""
        if self._up_task and not self._up_task.done():
            self._up_task.cancel()
        try:
            if self.webui:
                self.webui.stop()
        except Exception as e:
            logger.error(f"停止 WebUI 失败: {e}", exc_info=True)
