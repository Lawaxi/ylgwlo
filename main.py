import asyncio
from collections import deque
from astrbot.api.star import Star, Context
from astrbot.api.event import filter, AstrMessageEvent
import astrbot.api.message_components as Comp
from astrbot.api import logger, AstrBotConfig
from .wife_handler import WifeHandler
from .config import Config
from .database import Database
from .schedule_task import WifeLotterySchedule, parse_hhmm, get_tz
from .webui import WebUI, LoginFlow


class WifeLotteryPlugin(Star):

    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.cfg = config
        
        raw_group = str(config.get("target_group", "")).strip()
        self.target_groups = [g.strip() for g in raw_group.split(",") if g.strip()] if raw_group else []

        raw_anti_recall = str(config.get("anti_recall_qq", "")).strip()
        self.anti_recall_qqs = [q.strip() for q in raw_anti_recall.split(",") if q.strip()] if raw_anti_recall else []

        self._platform_id = None  # 从收到的消息里记下，用于主动发群消息
        self._bot = None

        self.msg_cache = {}
        self.msg_id_order = deque(maxlen=10)

        db_config = {
            "host": self.cfg.get("db_host"),
            "port": self.cfg.get("db_port"),
            "user": self.cfg.get("db_user"),
            "password": self.cfg.get("db_password"),
            "database": self.cfg.get("db_name"),
            "cooldown_table": self.cfg.get("cooldown_table", "lottery_cooldown")
        }

        self.config = Config(self.cfg)
        self.db = Database(db_config)
        self.handler = WifeHandler(self.config, self.db, self.cfg)
        
        reset_time = parse_hhmm(self.cfg.get("reset_time", "08:00"))
        tz = get_tz(str(self.cfg.get("reset_timezone", "Asia/Shanghai")).strip())
        self.schedule = WifeLotterySchedule(self.handler, reset_time, tz, on_reset=self._announce_up)
        # 保存任务引用，避免被垃圾回收，并在插件卸载时取消
        self._schedule_task = asyncio.create_task(self.schedule.start())

        self.webui = None
        self.login = None
        if self.cfg.get("web_enable", True):
            self.webui = WebUI(
                self.db,
                host=str(self.cfg.get("web_host", "0.0.0.0") or "0.0.0.0"),
                port=int(self.cfg.get("web_port", 5052) or 5052),
                root=str(self.cfg.get("web_root", "") or ""),
                entry_cost=int(self.cfg.get("entry_cost", 20) or 20),
                threshold=int(self.cfg.get("bring_threshold", 80)),
            )
            if self.webui.start():
                self.login = LoginFlow(self.db, self.webui)
            else:
                self.webui = None
            if self.webui and not str(self.cfg.get("web_root", "") or "").strip():
                logger.warning("【兑换WebUI】未配置 web_root，发送的链接将以 http://localhost:端口 开头，外部无法访问")

        logger.info(f"YLG48 Wife Lottery 插件已加载，每日重置时间 {reset_time.strftime('%H:%M')}")

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE)
    async def on_message(self, event: AstrMessageEvent):
        self._remember_session(event)
        group_id = str(getattr(event.message_obj, "group_id", ""))

        if self.target_groups and group_id not in self.target_groups:
            return

        text = (event.message_str or "").strip()
        user_id = str(event.get_sender_id())

        if user_id in self.anti_recall_qqs:
            msg_id = str(getattr(event.message_obj, "message_id", ""))
            if msg_id:
                components = []
                if event.message_obj and hasattr(event.message_obj, "message"):
                    for comp in event.message_obj.message:
                        if isinstance(comp, (Comp.Plain, Comp.Image)):
                            components.append(comp)
                
                if not components and text:
                    components.append(Comp.Plain(text))

                if len(self.msg_id_order) >= 10:
                    old_id = self.msg_id_order.popleft()
                    self.msg_cache.pop(old_id, None)

                self.msg_cache[msg_id] = components
                self.msg_id_order.append(msg_id)

        try:
            if text in self.config.get_lottery_commands():
                async for result in self.handler.lai_ge_lao_po(user_id, group_id, event):
                    yield result
                return

            if text in self.config.get_data_commands():
                result = await asyncio.to_thread(self.handler.wo_de_lao_po, user_id, group_id)
                yield event.chain_result([
                    Comp.At(qq=user_id),
                    Comp.Plain(result)
                ])
                return

            for cmd in self.config.get_wish_commands():
                if text.startswith(cmd):
                    try:
                        target = text[len(cmd):].strip()
                        if not target:
                            raise ValueError()
                        
                        result = await asyncio.to_thread(self.handler.wish, user_id, group_id, target)
                        yield event.chain_result([
                            Comp.At(qq=user_id),
                            Comp.Plain(f"\n{result}")
                        ])
                    except Exception:
                        wish_error = self.cfg.get("wishError", "许愿格式错误，例：%s 林忆宁")
                        yield event.chain_result([
                            Comp.At(qq=user_id),
                            Comp.Plain(f"\n{wish_error % cmd}")
                        ])
                    return

            if text in self.config.get_rank_commands():
                result = await asyncio.to_thread(self.handler.rank, user_id, group_id)
                yield event.chain_result([
                    Comp.At(qq=user_id),
                    Comp.Plain(result)
                ])
                return

        except Exception as e:
            logger.error(f"YLG48 插件错误: {e}", exc_info=True)
            error_msg = self.cfg.get("errorMsg", "系统错误，请稍后再试")
            yield event.chain_result([
                Comp.At(qq=user_id),
                Comp.Plain(f"\n{error_msg}")
            ])


    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_group_notice(self, event: AstrMessageEvent):
        try:
            msg_obj = event.message_obj
            raw = getattr(msg_obj, "raw_message", None) if msg_obj else None
            if not isinstance(raw, dict):
                return

            post_type = raw.get("post_type")
            notice_type = raw.get("notice_type")

            if post_type == "notice" and notice_type in ["group_recall", "group_msg_recall"]:
                recalled_msg_id = str(raw.get("message_id") or "").strip()
                target_user_id = str(raw.get("user_id") or "").strip()
                group_id = str(raw.get("group_id") or "").strip()

                if target_user_id in self.anti_recall_qqs and recalled_msg_id in self.msg_cache:
                    cached_components = self.msg_cache.get(recalled_msg_id)
                    if cached_components:
                        try:
                            member_info = await event.bot.get_group_member_info(
                                group_id=int(group_id), 
                                user_id=int(target_user_id)
                            )
                            hq_info = member_info.get("card") or member_info.get("nickname") or f"({target_user_id})"
                        except Exception:
                            hq_info = f"({target_user_id})"

                        recall_format = self.cfg.get("recallMsg", "%s撤回消息：")
                        result_chain = [Comp.Plain(recall_format % hq_info)]
                        result_chain.extend(cached_components)
                        
                        self.msg_cache.pop(recalled_msg_id, None)
                        try:
                            self.msg_id_order.remove(recalled_msg_id)
                        except ValueError:
                            pass

                        await event.send(event.chain_result(result_chain))
                        
        except Exception as e:
            logger.error(f"防撤回处理错误: {e}", exc_info=True)

    # ---------------- 每日 UP 公布（主动发群消息） ----------------

    def _remember_session(self, event: AstrMessageEvent):
        try:
            umo = str(getattr(event, "unified_msg_origin", "") or "")
            if umo and ":" in umo:
                self._platform_id = umo.split(":", 1)[0]
            bot = getattr(event, "bot", None)
            if bot is not None:
                self._bot = bot
        except Exception:
            pass

    def _resolve_platform_id(self):
        if self._platform_id:
            return self._platform_id
        try:
            insts = list(getattr(self.context.platform_manager, "platform_insts", None) or [])
            for inst in insts:
                meta = inst.meta()
                if getattr(meta, "name", "") == "aiocqhttp":
                    return meta.id
            if insts:
                return insts[0].meta().id
        except Exception as e:
            logger.warning(f"获取平台信息失败: {e}")
        return None

    async def _send_group_text(self, group_id: str, text: str) -> bool:
        pid = self._resolve_platform_id()
        if pid:
            try:
                from astrbot.api.event import MessageChain
                umo = f"{pid}:GroupMessage:{group_id}"
                if await self.context.send_message(umo, MessageChain().message(text)) is not False:
                    return True
            except Exception as e:
                logger.error(f"向群 {group_id} 发送消息失败（send_message）: {e}", exc_info=True)
        if self._bot is not None:  # 退路：直接调用 OneBot 接口
            try:
                await self._bot.send_group_msg(group_id=int(group_id), message=text)
                return True
            except Exception as e:
                logger.error(f"向群 {group_id} 发送消息失败（send_group_msg）: {e}", exc_info=True)
        return False

    async def _announce_up(self, ups: dict):
        """每日重置后，向每个群公布各自的 UP 成员"""
        if not ups:
            logger.warning("【UP成员】没有可公布的内容（星数据未加载或没有群）")
            return
        for group_id, star in ups.items():
            text = self.handler.up_announce_text(star)
            ok = await self._send_group_text(group_id, text)
            logger.info(f"【UP成员】群 {group_id}：{star.get('s')} {'已公布' if ok else '公布失败'}")
            await asyncio.sleep(1)  # 间隔发送，避免风控

    # ---------------- 私聊「兑换」 ----------------

    @staticmethod
    def _private_source_group(event: AstrMessageEvent) -> str:
        """从群里发起的私聊（临时会话）带有来源群号，否则返回空串"""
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
        try:
            raw = getattr(event.message_obj, "raw_message", None)
            msg_type = raw.get("message_type") if isinstance(raw, dict) else None
            if msg_type == "group" or (msg_type is None and event.get_group_id()):
                return  # 普通群聊消息不处理

            text = (event.message_str or "").strip()
            if not text:
                return
            qq = str(event.get_sender_id())
            is_command = text in self.config.get_redeem_commands()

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

    async def terminate(self):
        """插件卸载/重载时停止定时任务与 WebUI，避免旧实例残留"""
        try:
            if self.webui:
                self.webui.stop()
        except Exception as e:
            logger.error(f"停止 WebUI 失败: {e}", exc_info=True)
        try:
            self.schedule.stop()
            task = getattr(self, "_schedule_task", None)
            if task and not task.done():
                task.cancel()
        except Exception as e:
            logger.error(f"停止定时任务失败: {e}", exc_info=True)
