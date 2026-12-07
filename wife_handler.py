import asyncio
import random
import time
from typing import Dict, List
import astrbot.api.message_components as Comp
from astrbot.api import logger
from .models import WifeRecord, UserWifeReport, UserMaxSenseReport, Wish
from .utils import WifeUtil, RankUtil
from .card_render import render_cards


class WifeHandler:
    
    def __init__(self, config, db, cfg=None):
        self.config = config
        self.db = db
        self.cfg = cfg
        
        self.last_time: Dict[int, int] = {}
        self.burst_used: set = set()
        self.group_update: List[int] = []
        self.last_wish_target: Dict[int, str] = {}
        self.star_in_birthday: List[str] = []

        # 抽卡会话：(group_id, user_id) -> {cards, internal_user_id, created, expire}
        self.sessions: Dict[tuple, Dict] = {}
        try:
            self.pick_timeout = int(self.cfg.get("pick_timeout", 120)) if self.cfg else 120
        except (TypeError, ValueError):
            self.pick_timeout = 120
        # 由 main.py 注入（Star.html_render）
        self.html_render = None

        try:
            wishes = self.db.get_all_wishes()
            Wish.restore([
                {
                    "user_id": self.db.get_user_id_by_numbers(
                        item["group_id"], item["qq"]
                    ),
                    "target": item["target"],
                    "remaining_tries": item["remaining_tries"]
                }
                for item in wishes
            ])
            logger.info(f"【许愿恢复】成功恢复 {len(wishes)} 条许愿记录")
        except Exception as e:
            logger.error(f"【许愿恢复失败】{e}")
    
    def _get_msg(self, key: str, default: str = "", *args) -> str:
        if not self.cfg:
            return default
        msg = self.cfg.get(key, default)
        if args:
            try:
                return msg % args
            except (TypeError, ValueError):
                return msg
        return msg
    
    def download_star_data(self) -> str:
        return self.config.download_star_data()
    
    # ---------- 抽卡会话 ----------

    @staticmethod
    def parse_pick(text: str) -> int:
        """把用户回复解析为 1-6 的选择；不是单个数字 1-6 则返回 0"""
        t = (text or "").strip().translate(str.maketrans("１２３４５６", "123456"))
        return int(t) if t in ("1", "2", "3", "4", "5", "6") else 0

    def has_session(self, user_id, group_id) -> bool:
        return (str(group_id), str(user_id)) in self.sessions

    def _purge_sessions(self, now: float):
        limit = max(self.pick_timeout * 5, 600)
        for key in [k for k, s in self.sessions.items() if now - s["created"] > limit]:
            self.sessions.pop(key, None)

    def _gate(self, internal_user_id: int, commit: bool) -> dict:
        """
        冷却/次数判定（逻辑同原来的抽奖）。
        commit=False 只判断能不能抽，不改任何状态；commit=True 才真正扣除冷却/次数。
        """
        chance = self.db.get_entries(internal_user_id)
        use_chance = False
        current_time = int(time.time())
        last = self.last_time.get(internal_user_id)

        if last is not None and current_time - last < 2 * 3600:
            if chance > 0:
                if commit:
                    if not self.db.consume_entry(internal_user_id):
                        return {"ok": False, "wait_msg": WifeUtil.get_changing_time_bet(last)}
                    chance -= 1
                use_chance = True
            else:
                return {"ok": False, "wait_msg": WifeUtil.get_changing_time_bet(last)}
        elif last is None and internal_user_id not in self.burst_used:
            if commit:
                self.burst_used.add(internal_user_id)
        else:
            if commit:
                self.last_time[internal_user_id] = current_time

        return {"ok": True, "chance": chance, "use_chance": use_chance}

    def _roll_one(self, internal_user_id: int, group_id, candidates: List[Dict]) -> Dict:
        """随机出一张卡片（人 + 情愫值），逻辑同原来的单次抽奖（含许愿倾斜）"""
        wife_obj = None
        if Wish.contains(internal_user_id):
            wish = Wish.get(internal_user_id)
            target_star = self.config.get_star_by_id(wish.get_target())
            if target_star:
                if target_star.get("type") == 0:
                    group_chance = 0.5 if wish.get_time_last() <= 1 else 0.06
                    if random.random() < group_chance:
                        same_group = [
                            st for st in candidates
                            if st.get("type") == 0 and st.get("gn") == target_star.get("gn")
                        ]
                        if same_group:
                            wife_obj = random.choice(same_group)
                elif random.random() < 0.06:
                    wife_obj = target_star
        if wife_obj is None:
            wife_obj = random.choice(candidates)

        wife_id = str(wife_obj.get("id", ""))
        wife_name = self.config.get_display_name(wife_obj) or "未知"

        max_sense_record = self.db.get_max_sense_record(wife_id, group_id)
        hq = max_sense_record.get("sense", 0) if max_sense_record else 0
        max_sense_val = 101 if hq < 100 else hq + 11
        sense = random.randint(1, max_sense_val)

        return {"star": wife_obj, "id": wife_id, "name": wife_name, "sense": sense}

    def _roll_cards(self, internal_user_id: int, group_id, candidates: List[Dict]) -> List[Dict]:
        return [self._roll_one(internal_user_id, group_id, candidates) for _ in range(6)]

    async def lai_ge_lao_po(self, user_id: int, group_id: int, event):
        """第一步：发起抽卡会话。抽出 6 张卡片并保存，不公布内容，等待用户回复 1-6"""
        try:
            key = (str(group_id), str(user_id))
            now = time.time()
            self._purge_sessions(now)

            sess = self.sessions.get(key)
            if sess and now < sess["expire"]:
                yield event.chain_result([
                    Comp.At(qq=user_id),
                    Comp.Plain("\n" + self._get_msg(
                        'pickPendingMsg',
                        '您有一场抽卡正在进行，请回复数字 1-6 选择一张卡片（剩余 %d 秒）',
                        int(sess["expire"] - now) + 1
                    ))
                ])
                return

            internal_user_id = self.db.get_user_id_by_numbers(group_id, user_id)

            star_data = self.config.get_star_data()
            if not star_data:
                yield event.chain_result([
                    Comp.At(qq=user_id),
                    Comp.Plain(f"\n{self._get_msg('starDataNotLoadedMsg', '星数据未加载')}")
                ])
                return

            city_range = self.db.get_city_range(internal_user_id)
            candidates = [s for s in star_data if self.config.in_city_range(s, city_range)]
            if not candidates:
                yield event.chain_result([
                    Comp.At(qq=user_id),
                    Comp.Plain(f"\n{self._get_msg('cityRangeEmptyMsg', '您设置的范围内没有偶像，请重新设置')}")
                ])
                return

            # 只检查能不能抽，冷却/次数在用户选完卡之后才扣除
            gate = self._gate(internal_user_id, commit=False)
            if not gate["ok"]:
                yield event.chain_result([
                    Comp.At(qq=user_id),
                    Comp.Plain(f"\n{gate['wait_msg']}")
                ])
                return

            cards = await asyncio.to_thread(self._roll_cards, internal_user_id, group_id, candidates)
            self.sessions[key] = {
                "cards": cards,
                "internal_user_id": internal_user_id,
                "created": now,
                "expire": now + self.pick_timeout,
            }

            yield event.chain_result([
                Comp.At(qq=user_id),
                Comp.Plain("\n" + self._get_msg(
                    'pickPromptMsg',
                    '已为您抽出 6 张卡片，请回复数字 1-6 选择一张（%d 秒内有效）',
                    self.pick_timeout
                ))
            ])

        except Exception as e:
            logger.error(f"【发起抽卡出错】{e}", exc_info=True)
            yield event.chain_result([
                Comp.At(qq=user_id),
                Comp.Plain(f"\n{self._get_msg('lotteryErrorMsg', '抽奖出错，请稍后再试')}")
            ])

    async def choose_card(self, user_id: int, group_id: int, index: int, event):
        """第二步：用户回复 1-6 后，结算选中的那张卡片，并发送 6 张卡片的汇总图"""
        key = (str(group_id), str(user_id))
        sess = self.sessions.pop(key, None)
        if not sess:
            return

        try:
            if time.time() > sess["expire"]:
                yield event.chain_result([
                    Comp.At(qq=user_id),
                    Comp.Plain("\n" + self._get_msg(
                        'pickExpiredMsg', '选卡已超时，本次未消耗冷却和次数，请重新抽取'
                    ))
                ])
                return

            internal_user_id = sess["internal_user_id"]
            cards = sess["cards"]
            picked = cards[index - 1]

            # 选定后才真正消耗一次冷却期或次数
            gate = self._gate(internal_user_id, commit=True)
            if not gate["ok"]:
                yield event.chain_result([
                    Comp.At(qq=user_id),
                    Comp.Plain(f"\n{gate['wait_msg']}")
                ])
                return
            chance = gate["chance"]
            use_chance = gate["use_chance"]

            first = False
            if group_id not in self.group_update:
                self.group_update.append(group_id)
                self.db.add_coins(internal_user_id, 20, 1, "每日第一！")
                first = True

            wife_obj = picked["star"]
            wife_id = picked["id"]
            wife_name = picked["name"]
            sense = picked["sense"]

            max_sense_record = self.db.get_max_sense_record(wife_id, group_id)
            hq = max_sense_record.get("sense", 0) if max_sense_record else 0

            bring_threshold = self.cfg.get("bring_threshold", 80) if self.cfg else 80
            if sense > bring_threshold:
                self.db.add_coins(internal_user_id, 1, 4, "带走老婆")

            wish_msg = ""
            wish_success = False

            if Wish.contains(internal_user_id):
                wish = Wish.get(internal_user_id)
                target = wish.get_target()
                target_name = self.config.get_name_by_id(target)
                wish_success = wish.match(wife_id)

                if wish_success:
                    self.db.add_coins(internal_user_id, 20, 2, "许愿成功")
                    self.last_wish_target[internal_user_id] = target
                    sense = min(sense + 10, 100)
                    wish_msg = f"\n许愿成功：本次情愫 {sense - 10}% 增加为 {sense}%！coins+20"
                    Wish.remove(internal_user_id)
                    self.db.remove_wish(group_id, user_id)
                else:
                    time_last = wish.reduce()
                    if time_last <= 0:
                        self.last_wish_target[internal_user_id] = target
                        self.db.remove_wish(group_id, user_id)
                    else:
                        self.db.add_or_update_wish(
                            group_id, user_id, target, time_last
                        )
                    wish_msg = f"\n许愿 {target_name} 失败，您可以重新许愿。" if time_last == 0 \
                            else f"\n当前许愿 {target_name} 剩余 {time_last} 次。"

            # 只记录选中的这一张
            self.db.append_lottery_record(
                group_id,
                internal_user_id,
                wife_id,
                wife_name,
                sense,
                wish_success
            )

            hq_user_id = None
            if sense > hq:
                hq = sense
                hq_user_id = user_id
            else:
                if max_sense_record:
                    hq_user_id = max_sense_record.get("qq")

            birthday = wife_id in self.star_in_birthday
            if birthday:
                self.db.add_coins(internal_user_id, 20, 3, "在成员生日时抽中")

            msg_parts = [
                Comp.At(qq=user_id),
                Comp.Plain(
                    (f"{self._get_msg('firstCoinMsg', '本日第一！coins+20')}\n" if first else "") +
                    f" 今日老婆：{wife_name}" +
                    f" | 情愫：{sense}% {WifeUtil.recommend(sense)}"
                )
            ]

            # 原来的成员图片 -> 临时绘制的 6 卡片汇总图（选中的为橙色边框，显示最终情愫值）
            display_cards = [dict(c) for c in cards]
            display_cards[index - 1]["sense"] = sense
            try:
                img_comp = await render_cards(self.html_render, self.config, display_cards, index - 1)
                if img_comp is not None:
                    msg_parts.append(img_comp)
            except Exception as img_err:
                logger.error(f"【卡片图生成失败】{img_err}", exc_info=True)

            city = wife_obj.get("city", "")
            if city:
                msg_parts.append(Comp.Plain(f"\n城市：{city}"))

            msg_parts.append(Comp.Plain(f"\n{WifeUtil.get_changing_time(self.last_time.get(internal_user_id, 0))}"))

            if chance > 0 or use_chance:
                if use_chance:
                    msg_parts.append(Comp.Plain(f"\n{self._get_msg('useChanceMsg', '使用 1 次，剩余可用抽奖次数 %d 次', chance)}"))
                else:
                    msg_parts.append(Comp.Plain(f"\n{self._get_msg('chanceMsg', '可用抽奖次数 %d 次', chance)}"))

            hq_info = "待定"
            if hq_user_id:
                try:
                    member_info = await event.bot.get_group_member_info(
                        group_id=int(group_id),
                        user_id=int(hq_user_id)
                    )
                    hq_info = member_info.get("card") or member_info.get("nickname") or str(hq_user_id)
                except Exception:
                    hq_info = str(hq_user_id)
            msg_parts.append(Comp.Plain(f"\n{self._get_msg('senseQueenMsg', '当前情愫王：%s [%d%%]', hq_info, hq)}"))

            if wish_msg:
                msg_parts.append(Comp.Plain(wish_msg))

            if birthday:
                msg_parts.append(Comp.Plain(f"\n{self._get_msg('birthdayMsg', '生日当天抽中成员，coins+20')}"))

            yield event.chain_result(msg_parts)

        except Exception as e:
            logger.error(f"【选卡结算出错】{e}", exc_info=True)
            yield event.chain_result([
                Comp.At(qq=user_id),
                Comp.Plain(f"\n{self._get_msg('lotteryErrorMsg', '抽奖出错，请稍后再试')}")
            ])

    def wo_de_lao_po(self, user_id: int, group_id: int) -> str:
        try:
            internal_user_id = self.db.get_user_id_by_numbers(group_id, user_id)
    
            output = f"\nuid: {internal_user_id:05d}"
    
            all_records = self.db.get_all_records_by_user_id(internal_user_id)
    
            records = [
                WifeRecord(
                    user_id=r.get("user_id"),
                    group_id=r.get("group_id"),
                    wife_id=r.get("wife_id"),
                    wife_name=r.get("wife_name"),
                    sense=r.get("sense"),
                    is_wish=r.get("is_wish", False),
                    timestamp=r.get("timestamp", 0)
                )
                for r in all_records
            ]
    
            report = UserWifeReport(records)
    
            bring_threshold = self.cfg.get("bring_threshold", 80) if self.cfg else 80
    
            if report.get_total_bring() == 0:
                output += f"\n共抽 {report.get_total()} 次"
                output += f"\n{self._get_msg('dataVoidOut', '你还没有老婆~ 情愫达到 %d%% 才可以带走捏', bring_threshold)}"
            else:
                wives_by_count = report.get_wives()
                wives_by_sense = report.get_wives_sort_by_sense()
    
                first_sense = wives_by_sense[0] if wives_by_sense else None
                first_count = wives_by_count[0] if wives_by_count else None
    
                output += self._get_msg(
                    'dataOut',
                    '共抽 %d 次，累计带走 %d 人\n最高情愫：%s(%d%%) %d 次\n最多次数：%s(%d%%) %d 次',
                    report.get_total(),
                    report.get_total_bring(),
                    first_sense.name if first_sense else "N/A",
                    first_sense.sense if first_sense else 0,
                    first_sense.count if first_sense else 0,
                    first_count.name if first_count else "N/A",
                    first_count.sense if first_count else 0,
                    first_count.count if first_count else 0,
                )
    
            output += "\n---------------------------\n"
    
            max_sense_records = self.db.get_all_records_that_max_sense(
                internal_user_id, group_id
            )
    
            sense_records = [
                WifeRecord(
                    user_id=r.get("user_id"),
                    group_id=r.get("group_id"),
                    wife_id=r.get("wife_id"),
                    wife_name=r.get("wife_name"),
                    sense=r.get("sense"),
                    is_wish=r.get("is_wish", False),
                    timestamp=r.get("timestamp", 0)
                )
                for r in max_sense_records
                if not r.get("redeemed")
            ]
    
            max_sense_report = UserMaxSenseReport(sense_records)
    
            if max_sense_report.get_total() == 0:
                output += self._get_msg(
                    'noSenseKingMsg', '您不是任何小偶像的情愫王'
                )
            else:
                wives_list = max_sense_report.get_wives()[:3]
                wives_display = " | ".join(
                    [f"{w.name}({w.sense}%)" for w in wives_list]
                )
                output += self._get_msg(
                    'senseKingMsg',
                    '您是 %d 位小偶像的情愫王：\n%s',
                    max_sense_report.get_total(),
                    wives_display
                )
    
            return output
    
        except Exception as e:
            return f"\n{self._get_msg('errorMsg', '系统错误，请稍后再试')}"
    
    def wish(self, user_id: int, group_id: int, target: str) -> str:
        try:
            internal_user_id = self.db.get_user_id_by_numbers(group_id, user_id)
            
            matches = self.config.find_stars_by_name(target)
            if not matches:
                return f"\n{self._get_msg('notFound', '许愿对象不存在')}"

            city_range = self.db.get_city_range(internal_user_id)
            if city_range:
                in_range = [m for m in matches if self.config.in_city_range(m, city_range)]
                if not in_range:
                    return f"\n{self._get_msg('cityNotInRange', '该偶像不在您设置的抽取范围内，无法许愿')}"
                matches = in_range

            if len(matches) > 1:
                names = "、".join(self.config.get_display_name(m) for m in matches[:5])
                return "\n" + self._get_msg(
                    'ambiguousMsg', '有多个同名对象，请用“团名 成员名”许愿：%s', names
                )

            star = matches[0]
            star_id = str(star.get("id", ""))
            star_name = self.config.get_display_name(star)

            if Wish.contains(internal_user_id):
                existing_wish = Wish.get(internal_user_id)
                return f"\n您有许愿正在进行，{existing_wish.get_time_last()}次抽奖未抽中或任何一次抽中后接受新的许愿"

            wish = Wish(internal_user_id, star_id)
            self.db.add_or_update_wish(
                group_id, user_id, star_id, wish.remaining_tries
            )
            self.last_wish_target.pop(internal_user_id, None)
            return f"\n{self._get_msg('wishSuccess', '许愿成功：%s', star_name)}"

        except Exception as e:
            return f"\n{self._get_msg('errorMsg', '系统错误，请稍后再试')}"
    
    def set_city(self, user_id: int, group_id: int, city_range: str) -> str:
        try:
            internal_user_id = self.db.get_user_id_by_numbers(group_id, user_id)
            city_range = city_range.strip()
            if not city_range:
                self.db.set_city_range(internal_user_id, "")
                return f"\n{self._get_msg('cityClearMsg', '已取消抽取范围限制')}"
            if not self.config.has_star_in_range(city_range):
                return f"\n{self._get_msg('cityNoStarMsg', '该范围内没有偶像，设置未生效')}"
            self.db.set_city_range(internal_user_id, city_range)
            return f"\n{self._get_msg('citySetMsg', '抽取范围已设置为：%s', city_range)}"
        except Exception:
            return f"\n{self._get_msg('errorMsg', '系统错误，请稍后再试')}"

    def rank(self, user_id: int, group_id: int) -> str:
        try:
            internal_user_id = self.db.get_user_id_by_numbers(group_id, user_id)
            records = self.db.analyse_group_records(group_id)
            
            if not records:
                return f"\n{self._get_msg('rankEmptyMsg', '本群还没有成功带走老婆的用户')}"
            
            max_count = records[0].get("count", 0) if records else 0
            
            result_list = []
            for record in records[:5]:
                uid = record.get("user_id")
                count = record.get("count", 0)
                rank_line = RankUtil.get_rank_line(uid, count, max_count)
                result_list.append(rank_line)
            
            output = f"\n{self._get_msg('rankMsg', '本群带走老婆次数排名')}\n" + "\n".join(result_list)
            
            for i, record in enumerate(records):
                if record.get("user_id") == internal_user_id:
                    output += "\n---------------------------\n"
                    
                    if i == 0:
                        output += "您的排名：1"
                    else:
                        prev_count = records[i - 1].get("count", 0)
                        curr_count = record.get("count", 0)
                        diff = prev_count - curr_count
                        
                        if diff > 0:
                            output += f"\n{self._get_msg('rankingMsg', '您的排名：%d，距离上一名差(%d)', i + 1, diff)}"
                        else:
                            output += f"\n您的排名：{i + 1}"
                    
                    my_rank_line = RankUtil.get_rank_line(internal_user_id, record.get("count", 0), max_count)
                    output += f"\n{my_rank_line}"
                    break
            else:
                output += "\n---------------------------\n"
                output += f"{self._get_msg('noRankMsg', '您还没有带走过老婆')}"
            
            return output
        
        except Exception as e:
            logger.info(e)
            return f"\n{self._get_msg('errorMsg', '系统错误，请稍后再试')}"
    
    def reset_daily(self):
        self.group_update.clear()
        self.last_time.clear()
        self.burst_used.clear()
    
    def reset_user(self, user_id: int):
        self.last_time.pop(user_id, None)
        self.burst_used.discard(user_id)
    
    def reset_birthday_list(self):
        self.star_in_birthday.clear()
    
    def is_in_birthday(self, star: Dict, today: str) -> bool:
        if star.get("birthday") == today:
            self.star_in_birthday.append(str(star.get("id", "")))
            return True
        return False
