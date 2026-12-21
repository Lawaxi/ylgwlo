import json
import random
import threading
import time
from datetime import datetime, timedelta
from .schedule_task import parse_hhmm, get_tz
from pathlib import Path
from typing import Dict, List, Optional
import astrbot.api.message_components as Comp
from astrbot.api import logger
from .models import WifeRecord, UserWifeReport, UserMaxSenseReport, Wish
from .utils import WifeUtil, GroupNameUtil, Chance, RankUtil


UP_ANNOUNCE_DEFAULT = "冷却已重置！今日UP成员：%s（UP表示今日所有抽奖中，都有 %g%% 概率抽中）"
DATA_OUT_DEFAULT = "\n共抽 %d 次，累计带走 %d 人\n最高情愫：%s(%d%%) %d 次\n最多次数：%s(%d%%) %d 次"
SENSE_KING_DEFAULT = "您是 %d 位小偶像的情愫王：\n%s"


class WifeHandler:
    
    API_IMAGE = "https://www.snh48.com/images/member/zp_{}.jpg"
    
    def __init__(self, config, db, cfg=None):
        self.config = config
        self.db = db
        self.cfg = cfg
        
        self.group_update: List[int] = []
        self.last_wish_target: Dict[int, str] = {}
        self.star_in_birthday: List[int] = []
        self.new_member_names: List[str] = []  # 最近一次每日同步新增的成员姓名
        
        # 每个群每天一个 UP 成员：group_id -> sid，持久化到文件，重启不丢
        self.up_file = Path("up_members.json")
        self.up_members: Dict[str, str] = {}
        self._up_lock = threading.RLock()
        self._load_up()
        self.ensure_up()  # 启动时给还没有 UP 的群补上（不公布，下一个重置时间才公布）
        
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
        msg = self.cfg.get(key, default) if self.cfg else default
        if not args:
            return msg
        try:
            return msg % args
        except (TypeError, ValueError) as e:
            logger.warning(
                f"【配置格式错误】{key} 的占位符与参数不匹配（需要的参数: {args}）：{e}，已改用默认文本"
            )
            try:
                return default % args
            except (TypeError, ValueError):
                return default

    # ---------------- 每日 UP 成员 ----------------

    def get_up_rate(self) -> float:
        """UP 成员的抽中概率（0~1），配置项 up_rate 为百分数，默认 6"""
        try:
            pct = float(self.cfg.get("up_rate", 6)) if self.cfg else 6.0
        except (TypeError, ValueError):
            pct = 6.0
        return max(0.0, min(pct, 100.0)) / 100.0

    def _load_up(self):
        try:
            if self.up_file.exists():
                data = json.loads(self.up_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self.up_members = {str(k): str(v) for k, v in data.items()}
        except Exception as e:
            logger.error(f"【UP成员】读取失败：{e}")

    def _save_up(self):
        try:
            self.up_file.write_text(
                json.dumps(self.up_members, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception as e:
            logger.error(f"【UP成员】保存失败：{e}")

    def _find_star(self, sid: str) -> Optional[Dict]:
        for star in self.config.get_star_data():
            if str(star.get("sid")) == str(sid):
                return star
        return None

    def _pick_star(self) -> Optional[Dict]:
        """随机选一个成员，尽量避开已被其他群选中的"""
        star_data = self.config.get_star_data()
        if not star_data:
            return None
        return random.choice(star_data)

    def get_groups(self) -> List[str]:
        """需要 UP 成员的群：配置了 target_group 用配置，否则用系统中出现过的群"""
        raw = str(self.cfg.get("target_group", "")).strip() if self.cfg else ""
        groups = [g.strip() for g in raw.split(",") if g.strip()]
        if groups:
            return groups
        return []

    def roll_up(self, groups: List[str]) -> Dict[str, Dict]:
        """为每个群重新抽取 UP 成员，各群互不相同（成员数足够时）。返回 group_id -> 成员"""
        result: Dict[str, Dict] = {}
        with self._up_lock:
            self.up_members = {}
            for g in groups:
                star = self._pick_star()
                if star is None:
                    logger.warning("【UP成员】星数据未加载，无法抽取")
                    break
                self.up_members[str(g)] = str(star.get("sid"))
                result[str(g)] = star
            self._save_up()
        return result

    def ensure_up(self):
        """给还没有有效 UP 成员的群各抽一个，已有的保持不变，各群尽量互不相同"""
        try:
            groups = self.get_groups()
            with self._up_lock:
                changed = False
                for g in groups:
                    if self._find_star(self.up_members.get(g)) is None:
                        star = self._pick_star()
                        if star is None:
                            break
                        sid = str(star.get("sid"))
                        self.up_members[g] = sid
                        changed = True
                if changed or (groups and not self.up_file.exists()):
                    self._save_up()
        except Exception as e:
            logger.error(f"【UP成员】启动初始化失败：{e}")

    def get_up_star(self, group_id) -> Optional[Dict]:
        """获取某群今日 UP 成员；该群还没有（新群/首次启动）时现抽一个"""
        gid = str(group_id)
        with self._up_lock:
            sid = self.up_members.get(gid)
            star = self._find_star(sid) if sid else None
            if star is None:
                star = self._pick_star()
                if star is None:
                    return None
                self.up_members[gid] = str(star.get("sid"))
                self._save_up()
            return star

    def describe_star(self, star: Dict) -> str:
        """如：SNH48 Team X 李艺彤"""
        group_name = star.get("g", "")
        team_name = star.get("t", "")
        display_group = GroupNameUtil.get_group_name(group_name)
        if display_group.upper() == team_name.upper() or not team_name:
            location = display_group
        else:
            location = f"{display_group} Team {team_name}"
        return f"{location} {star.get('s', '未知')}".strip()

    def up_announce_text(self, star: Dict) -> str:
        """每日 8 点的公布文本（配置项 upAnnounceMsg，可用 %s=成员，%g%%=概率）"""
        msg = self.cfg.get("upAnnounceMsg", UP_ANNOUNCE_DEFAULT) if self.cfg else UP_ANNOUNCE_DEFAULT
        name = self.describe_star(star)
        rate = self.get_up_rate() * 100
        text = None
        for args in ((name, rate), (name,)):
            try:
                text = msg % args
                break
            except (TypeError, ValueError):
                continue
        if text is None:
            logger.warning("【配置格式错误】upAnnounceMsg 的占位符不正确，已改用默认文本")
            text = UP_ANNOUNCE_DEFAULT % (name, rate)
        names = self.new_member_names
        if names:  # 有新增成员：空一行，追加到同一条消息里
            text += f"\n\n新增成员：{','.join(names)}"
        return text

    def download_star_data(self) -> str:
        return self.config.download_star_data()
    
    async def lai_ge_lao_po(self, user_id: int, group_id: int, event):
        try:
            internal_user_id = self.db.get_user_id_by_numbers(group_id, user_id)
            
            # 抽奖次数（users.entries）：免费次数冷却中时，优先直接使用
            chance = self.db.get_entries(internal_user_id)
            first = False
            use_chance = False
            
            current_time = int(time.time())
            
            tz = get_tz(self.cfg.get("reset_timezone", "Asia/Shanghai"))
            local_now = datetime.fromtimestamp(current_time, tz)
            reset = parse_hhmm(self.cfg.get("reset_time", "08:00"))
            boundary = local_now.replace(hour=reset.hour, minute=reset.minute, second=0, microsecond=0)
            if local_now < boundary:
                boundary -= timedelta(days=1)
            allowed, cooldown_time = self.db.claim_draw(internal_user_id, current_time, int(boundary.timestamp()))
            if not allowed:
                if chance > 0 and self.db.consume_entry(internal_user_id):
                    chance -= 1
                    use_chance = True
                    self.db._execute_update(f"UPDATE {self.db.cooldown_table} SET last_time=%s WHERE user_id=%s", (current_time, internal_user_id))
                    cooldown_time = current_time
                else:
                    wait_msg = WifeUtil.get_changing_time_bet(cooldown_time)
                    yield event.chain_result([Comp.At(qq=user_id), Comp.Plain(f"\n{wait_msg}")])
                    return

            # 每日第一：每个群每天（重置时间后）第一次成功抽奖的用户
            if group_id not in self.group_update:
                self.group_update.append(group_id)
                self.db.add_coins(internal_user_id, 20, 1, "每日第一！")
                first = True
            
            star_data = self.config.get_star_data()
            if not star_data:
                yield event.chain_result([
                    Comp.At(qq=user_id),
                    Comp.Plain(f"\n{self._get_msg('starDataNotLoadedMsg', '星数据未加载')}")
                ])
                return
            
            # 每日 UP：按 up_rate（默认 6%）抽到本群 UP 成员，其余从全部成员中随机
            up_star = self.get_up_star(group_id)  # 每次先确保本群已有 UP（没有则生成并保存）
            if up_star is not None and random.random() < self.get_up_rate():
                wife_obj = up_star
            else:
                wife_obj = random.choice(star_data)
            wife_id = int(wife_obj.get("sid", 0))
            wife_name = wife_obj.get("s", "未知")
            
            max_sense_record = self.db.get_max_sense_record(wife_id, group_id)
            hq = max_sense_record.get("sense", 0) if max_sense_record else 0
            
            max_sense_val = 101 if hq < 100 else hq + 11
            sense = random.randint(1, max_sense_val)
            
            bring_threshold = self.cfg.get("bring_threshold", 80) if self.cfg else 80
            if sense > bring_threshold:
                self.db.add_coins(internal_user_id, 1, 4, "带走老婆")
            
            wish_msg = ""
            wish_success = False
            wish_result = None
            
            if Wish.contains(internal_user_id):
                wish = Wish.get(internal_user_id)
                target = wish.get_target()
                wish_success = wish.match(wife_name)
                
                if wish_success:
                    self.db.add_coins(internal_user_id, 20, 2, "许愿成功")
                    self.last_wish_target[internal_user_id] = target
                    sense = min(sense + 10, 100)
                    wish_msg = f"\n许愿成功：本次情愫 {sense - 10}% 增加为 {sense}%！coins+20"
                    Wish.remove(internal_user_id)
                    wish_result = (wish.remaining_tries, 2)
                else:
                    time_last = wish.reduce()
                    if time_last <= 0:
                        self.last_wish_target[internal_user_id] = target
                        wish_result = (0, 1)
                    else:
                        wish_result = (time_last, 0)
                    wish_msg = f"\n许愿 {target} 失败，您可以重新许愿。" if time_last == 0 \
                            else f"\n当前许愿 {target} 剩余 {time_last} 次。"
            
            record_id = self.db.append_lottery_record(
                group_id, 
                internal_user_id, 
                wife_id, 
                wife_name, 
                sense, 
                wish_success
            )
            
            if wish_result is not None:
                self.db.update_wish_result(group_id, user_id, *wish_result, record_id)

            group_name = wife_obj.get("g", "")
            team_name = wife_obj.get("t", "")
            display_group = GroupNameUtil.get_group_name(group_name)
            
            if display_group.upper() == team_name.upper():
                location = display_group
            else:
                location = f"{display_group} Team {team_name}" if team_name else display_group
            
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
                    f" 今日老婆：{location} {wife_name} ({wife_obj.get('n', '')}) ({wife_obj.get('p', '')})" +
                    f" | 情愫：{sense}% {WifeUtil.recommend(sense)}"
                )
            ]

            image_url = self.API_IMAGE.format(wife_id)
            try:
                import requests
                headers = {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                    "Referer": "https://www.snh48.com/"
                }
                resp = requests.get(image_url, headers=headers, timeout=5)
                if resp.status_code == 200:
                    msg_parts.append(Comp.Image.fromBytes(resp.content))
                else:
                    logger.info(f"【图片下载提示】状态码异常: {resp.status_code}，本次不插入图片")
            except Exception as img_err:
                logger.info(f"【图片下载失败】: {img_err}，已自动跳过图片展示")


            pocket_id = wife_obj.get("i", "0")
            if pocket_id != "0":
                msg_parts.append(Comp.Plain(f"\n{self._get_msg('pocketIdMsg', '口袋ID: %s', pocket_id)}"))
            
            msg_parts.append(Comp.Plain(f"\n{WifeUtil.get_changing_time(cooldown_time)}"))
            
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
            
            bring_threshold = self.cfg.get("bring_threshold", 80) if self.cfg else 80
            report = UserWifeReport(records, bring_threshold)
            
            if report.get_total_bring() == 0:
                output += f"\n共抽 {report.get_total()} 次"
                output += self._get_msg('dataVoidOut', "\n你还没有老婆~ 情愫达到 %d%% 才可以带走捏", bring_threshold)
            else:
                wives_by_count = report.get_wives()
                wives_by_sense = report.get_wives_sort_by_sense()
                
                first_sense = wives_by_sense[0] if wives_by_sense else None
                first_count = wives_by_count[0] if wives_by_count else None
                
                # 与 _conf_schema.json 中 dataOut 的 8 个占位符一一对应：
                # 共抽 %d 次，累计带走 %d 人 / 最高情愫：%s(%d%%) %d 次 / 最多次数：%s(%d%%) %d 次
                output += self._get_msg(
                    'dataOut',
                    DATA_OUT_DEFAULT,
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
            max_sense_records = self.db.get_all_records_that_max_sense(internal_user_id, group_id)
            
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
                output += f"{self._get_msg('noSenseKingMsg', '您不是任何小偶像的情愫王')}"
            else:
                wives_list = max_sense_report.get_wives()[:3]
                wives_display = " | ".join([f"{w.name}({w.sense}%)" for w in wives_list])
                output += self._get_msg('senseKingMsg', SENSE_KING_DEFAULT, max_sense_report.get_total(), wives_display)
            
            return output
        
        except Exception as e:
            return f"\n{self._get_msg('errorMsg', '系统错误，请稍后再试')}"
    
    def wish(self, user_id: int, group_id: int, target: str) -> str:
        try:
            internal_user_id = self.db.get_user_id_by_numbers(group_id, user_id)
            
            star_data = self.config.get_star_data()
            for star in star_data:
                if star.get("s") == target:
                    if Wish.contains(internal_user_id):
                        existing_wish = Wish.get(internal_user_id)
                        return f"\n您有许愿正在进行，{existing_wish.get_time_last()}次抽奖未抽中或任何一次抽中后接受新的许愿"
                    
                    wish = Wish(internal_user_id, target)
                    self.db.add_or_update_wish(
                        group_id, user_id, target, wish.remaining_tries
                    )
                    self.last_wish_target.pop(internal_user_id, None)
                    return f"\n{self._get_msg('wishSuccess', '许愿成功：%s', target)}"
            
            return f"\n{self._get_msg('notFound', '许愿对象不存在')}"
        
        except Exception as e:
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
    
    def reset_daily(self) -> Dict[str, Dict]:
        """
        每日重置：清除各群「每日第一」标记与特殊抽奖次数、重置所有人的更换冷却，
        并为每个群重新抽取今日 UP 成员。返回 group_id -> UP 成员。
        """
        self.group_update.clear()
        Chance.reset_all()
        # 重新获取成员数据，只增不减：本地没有的追加到 star_data.json 末尾（先同步，新成员也能成为今日 UP）
        try:
            self.new_member_names = self.config.sync_star_data()
        except Exception as e:
            self.new_member_names = []
            logger.error(f"【成员同步】异常：{e}", exc_info=True)
        return self.roll_up(self.get_groups())
    
    def reset_user(self, user_id: int):
        self.db.reset_draw(user_id)
    
    def reset_birthday_list(self):
        self.star_in_birthday.clear()
    
    def is_in_birthday(self, star: Dict, today: str) -> bool:
        if star.get("birthday") == today:
            self.star_in_birthday.append(int(star.get("sid", 0)))
            return True
        return False
