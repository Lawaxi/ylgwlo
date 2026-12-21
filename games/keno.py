"""48 Keno. 一局只保存一份快照，前五条群抽卡记录决定结果。"""
import hashlib
import json
import secrets
import time
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from math import comb

from . import GameError


DRAWS = 5
RTP = Fraction(99, 100)
WEIGHTS = (0, 1, 4, 12, 40, 100)


def max_members(total):
    """严格小于总人数的四分之一。"""
    return (total - 1) // 4


def scale_for(p):
    """五抽均按下注日概率定价，所有档位含本金的加权期望为 0.99。"""
    mean = sum(comb(DRAWS, i) * p**i * (1-p)**(DRAWS-i) * w
               for i, w in enumerate(WEIGHTS))
    if not mean:
        raise GameError("当前选择无法命中")
    return RTP / mean


def round_units(value):
    """钱包精度 0.1，按余数比例进位，期望精确等于未取整值。只在终局写入一次。"""
    units, rem = divmod(value.numerator, value.denominator)
    return units + int(bool(rem) and secrets.randbelow(value.denominator) < rem)


def read_pool(catalog):
    """复用图鉴的分类和顺序。相同 sid 只显示一人，但保留 random.choice 的重复权重。"""
    if catalog is None:
        return None
    try:
        raw = json.loads(catalog.path.read_text(encoding="utf-8"))
        counts = Counter(str(r["sid"]).strip() for r in raw)
        members = {}
        axes = {}
        for axis in ("period", "team"):
            groups = catalog.view([], axis)["regions"][0]["groups"]
            axes[axis] = [g["name"] for g in groups]
            for g in groups:
                for m in g["members"]:
                    wid = m["id"]
                    entry = members.setdefault(wid, {"wid": wid, "name": m["name"], "weight": counts[wid]})
                    entry[axis] = g["name"]
        if not members or counts.keys() != members.keys() or any("period" not in m or "team" not in m for m in members.values()):
            return None
        return {**axes, "members": list(members.values()), "total": len(members),
                "limit": max_members(len(members)), "size": len(raw)}
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return None


def selection(pool, body):
    filters = {}
    for key in ("period", "team"):
        values = body.get(key, [])
        if (not isinstance(values, list) or len(values) > len(pool[key])
                or any(not isinstance(v, str) or v not in pool[key] for v in values)
                or len(set(values)) != len(values)):
            raise GameError("期数或团名无效")
        filters[key] = set(values)
    if not any(filters.values()):
        raise GameError("请选择期数或团名")
    picked = [m for m in pool["members"] if all(not v or m[k] in v for k, v in filters.items())]
    if not picked or len(picked) > max_members(pool["total"]):
        raise GameError("符合人数须大于 0 且少于总人数的 1/4")
    return picked


def probability(ticket):
    up = ticket["up"]
    base = Fraction(ticket["weight"], ticket["size"])
    rate = Fraction(ticket["rate"]) if up else Fraction(0)
    return (1-rate)*base + rate*int(up in ticket["ids"])


class Keno:
    key = "keno"
    title = "48 Keno"
    bets = (10, 20, 50)
    has_history = False

    def __init__(self, catalog, recorder, rate=6):
        self.catalog, self.recorder = catalog, recorder
        try:
            self.rate = max(Fraction(0), min(Fraction(1), Fraction(str(rate)) / 100))
        except (ValueError, ZeroDivisionError):
            self.rate = Fraction(6, 100)

    def _day(self, ts):
        if not self.recorder:
            return ""
        day = datetime.fromtimestamp(ts, self.recorder.tz).date()
        if ts < self.recorder.window(day)[0]:
            day -= timedelta(days=1)
        return day.isoformat()

    def _up(self, cur, gid, day):
        if not day or not self.rate:
            return ""
        try:
            data = json.loads(self.recorder.up_file.read_text(encoding="utf-8"))
            if data.get(gid):
                return str(data[gid])
        except (OSError, ValueError, AttributeError):
            pass
        cur.execute("SELECT wife_id FROM up_history WHERE group_id=%s AND day=%s", (gid, day))
        row = cur.fetchone()
        return str(row["wife_id"]) if row else ""

    def _place(self, cur, table, uid, pool, body, day, up):
        bet = body.get("bet")
        if type(bet) is not int or bet not in self.bets or body.get("kind", "48") != "48":
            raise GameError("注额或卡池无效")
        if body.get("version") != pool["version"]:
            raise GameError("卡池或 UP 已更新，请刷新")
        picked = selection(pool, body)
        # 用自增 ID 划界，下注前后的抽卡即使在同一秒也能分开。
        cur.execute(f"SELECT COALESCE(MAX(id),0) AS last_id FROM {table} WHERE user_id=%s", (uid,))
        t = {"stake": bet, "period": body.get("period", []), "team": body.get("team", []),
             "ids": [m["wid"] for m in picked], "weight": sum(m["weight"] for m in picked),
             "size": pool["size"], "rate": str(self.rate), "day": day, "up": up, "placed": int(time.time()),
             "last": int(cur.fetchone()["last_id"]), "cards": []}
        # 将整张赔率表的精确分数写入当前局，跨日、重启和配置变化均不重新报价。
        chance = probability(t)
        scale = scale_for(chance)
        t["chance"] = str(chance)
        t["odds"] = [str(w * scale) for w in WEIGHTS[1:]]
        return t

    @staticmethod
    def _advance(cur, table, uid, t):
        cards = t["cards"]
        cur.execute(f"SELECT id,wife_id,wife_name FROM {table} "
                    "WHERE user_id=%s AND id>%s AND from_market=0 ORDER BY id ASC LIMIT %s",
                    (uid, t["last"], DRAWS-len(cards)))
        draws = cur.fetchall()
        for r in draws:
            wid = str(r["wife_id"])
            cards.append({"wid": wid, "name": r["wife_name"] or wid, "hit": wid in t["ids"]})
            t["last"] = int(r["id"])
        return bool(draws)

    @staticmethod
    def _view(t, day):
        # 兼容升级前只保存了下注日 UP 和成员权重的未完成局。
        chance = Fraction(t["chance"]) if "chance" in t else probability(t)
        if "odds" in t:
            odds = [Fraction(x) for x in t["odds"]]
        else:
            scale = scale_for(chance)
            odds = [w * scale for w in WEIGHTS[1:]]
        hits = sum(c["hit"] for c in t["cards"])
        view = {k: t[k] for k in ("stake", "period", "team", "cards")}
        warn = (day == t["day"] and t["up"] in t["ids"] and Fraction(t["rate"]) > 0
                and len(t["cards"]) < DRAWS)
        view.update(hits=hits, chance=float(chance), odds=list(map(float, odds)), upMatch=warn)
        if len(t["cards"]) == DRAWS:
            if "paid" not in t:
                t["paid"] = round_units(10*t["stake"]*odds[hits-1]) if hits else 0
            view["paid"] = t["paid"]
        return view

    def handle(self, manager, uid, body, disabled):
        action, db = body["action"], manager.db
        if action not in ("state", "play", "cashout", "finish"):
            raise GameError("操作无效")
        available = db.tables_present.get("48")
        table = db._table("48")
        # 读图鉴不占钱包行锁。进行中轮询不需要再传图鉴。
        pool = None if body.get("progress") is True and action == "state" else read_pool(self.catalog)
        with db.game_transaction(uid) as (cur, user):
            if not user:
                raise GameError("账号不存在")
            coins = Decimal(str(user["coins"]))
            cur.execute("SELECT round_key,state_json FROM redeem_game_sessions "
                        "WHERE user_id=%s AND game_key=%s FOR UPDATE", (uid, self.key))
            row = cur.fetchone()
            token = row["round_key"] if row else secrets.token_hex(16)
            t = json.loads(row["state_json"]) if row else {}
            # 空闲时只保留该账号最近完成一局的筛选条件，不保存牌面、赔率或输赢。
            previous = t.pop("previous", None)
            stale = action != "state" and (not row or body["round"] != token)
            day = self._day(time.time())
            changed = False
            event = None
            if action in ("cashout", "finish") and not stale:
                if "paid" not in t:
                    raise GameError("尚未抽满五张")
                if action != ("cashout" if t["paid"] else "finish"):
                    raise GameError("操作与结果不符，请刷新")
                # 领取和清空本局在同一事务中。未领取时 stake 保持非零，停用后仍可领取。
                if t["paid"]:
                    coins = manager._wallet(cur, uid, coins, Decimal(t["paid"])/10)
                event = {"paid": t["paid"], "hits": sum(c["hit"] for c in t["cards"])}
                # 与猜情愫一样，结束时把整张注单存入记录表（前端不展示）
                credit = Decimal(t["paid"])/10
                cur.execute("INSERT INTO redeem_game_rounds "
                            "(user_id,game_key,round_key,bet,net,balance,result_json) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                            (uid, self.key, token, t["stake"], credit - t["stake"], coins,
                             json.dumps(dict(t, hits=event["hits"]), ensure_ascii=False)))
                previous = {axis: t[axis] for axis in ("period", "team")}
                t, changed = {}, True
            elif action == "state" and available and t and "paid" not in t:
                changed = self._advance(cur, table, uid, t)

            # 仅新局预览或下注时获取本群 UP，在途局和待领取局只读自身快照。
            if not t and pool:
                cur.execute("SELECT group_id FROM users WHERE id=%s", (uid,))
                up = self._up(cur, str(cur.fetchone()["group_id"]), day)
                pool.update(up=up, rate=float(self.rate) if up else 0, day=day)
                pool["version"] = hashlib.sha256(json.dumps(pool, ensure_ascii=False).encode()).hexdigest()
            if action == "play" and not stale:
                if disabled or not available or not pool or t:
                    raise GameError("暂不可下注，请刷新")
                t = self._place(cur, table, uid, pool, body, day, pool["up"])
                coins = manager._wallet(cur, uid, coins, -Decimal(t["stake"]))
                changed = True

            view = self._view(t, day) if t else None
            if not row:
                cur.execute("INSERT INTO redeem_game_sessions (user_id,game_key,round_key,stake,state_json) "
                            "VALUES (%s,%s,%s,0,%s)", (uid, self.key, token, "{}"))
            elif changed:
                token = secrets.token_hex(16)
                stake = t.get("stake", 0)
                saved = t if t else {"previous": previous}
                cur.execute("UPDATE redeem_game_sessions SET round_key=%s,stake=%s,state_json=%s "
                            "WHERE user_id=%s AND game_key=%s",
                            (token, stake, json.dumps(saved, ensure_ascii=False), uid, self.key))
                if cur.rowcount != 1:
                    raise RuntimeError("48 Keno 状态写入失败")
            return {"ok": True, "game": self.key, "round": token, "stale": stale, "ticket": view, "event": event,
                    "bets": self.bets, "coins": f"{coins:.1f}", "disabled": disabled or not available,
                    "previous": None if t else previous,
                    "pool": None if t else pool, "weights": WEIGHTS, "rtp": float(RTP)}
