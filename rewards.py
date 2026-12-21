"""奖励：所有奖励共用 redeem_rewards 表，用 type 区分。新增奖励时在 REWARDS 里加一项。"""
import json
from datetime import datetime
from decimal import Decimal


def _played_today(cur, uid, since):
    """今天（0 点起）：Hi-Lo 结束过一局，或猜情愫 / Keno 下过注"""
    cur.execute("SELECT 1 FROM redeem_game_rounds WHERE user_id=%s AND game_key='hilo' "
                "AND UNIX_TIMESTAMP(created_at)>=%s LIMIT 1", (uid, since))
    if cur.fetchone():
        return True
    # 猜情愫、Keno 的注单自带下注时间 placed：未结束的在进度表，已结束的在记录表
    cur.execute("SELECT game_key,state_json FROM redeem_game_sessions "
                "WHERE user_id=%s AND game_key IN ('sense','keno')", (uid,))
    tickets = []
    for row in cur.fetchall():
        state = json.loads(row["state_json"])
        # 猜情愫按卡池存多张注单，Keno 只有一张
        tickets += state.values() if row["game_key"] == "sense" else [state]
    cur.execute("SELECT result_json FROM redeem_game_rounds WHERE user_id=%s AND game_key IN ('sense','keno') "
                "AND UNIX_TIMESTAMP(created_at)>=%s", (uid, since))
    tickets += [json.loads(row["result_json"]) for row in cur.fetchall()]
    return any(t.get("placed", 0) >= since for t in tickets)


# daily=True：每天 0 点刷新；False：只能领一次
REWARDS = {
    "daily_game": {"title": "每日进行一次游戏", "desc": "下注一次猜情愫、猜卡面，或完成一局Hi-Lo完成", "amount": 10, "daily": True, "done": _played_today},
}


class RewardManager:
    def __init__(self, db, tz=None):
        self.db = db
        self.tz = tz

    def _now(self):
        now = datetime.now(self.tz)
        since = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        return now.date().isoformat(), since

    def _status(self, cur, uid, key, item, today, since):
        period = today if item["daily"] else ""
        cur.execute("SELECT 1 FROM redeem_rewards WHERE user_id=%s AND type=%s AND period=%s", (uid, key, period))
        if cur.fetchone():
            return "claimed", period
        return ("ready" if item["done"](cur, uid, since) else "todo"), period

    def listing(self, uid):
        today, since = self._now()
        with self.db._transaction() as cur:
            return [{"type": key, "title": item["title"], "desc": item["desc"], "amount": item["amount"],
                     "status": self._status(cur, uid, key, item, today, since)[0]}
                    for key, item in REWARDS.items()]

    def claim(self, uid, key):
        item = REWARDS.get(key)
        if not item:
            return 400, {"ok": False, "error": "参数错误"}
        today, since = self._now()
        with self.db._transaction() as cur:
            # 先锁住账号行，连点时只会发一次
            cur.execute("SELECT id FROM users WHERE id=%s FOR UPDATE", (uid,))
            if not cur.fetchone():
                return 404, {"ok": False, "error": "账号不存在"}
            status, period = self._status(cur, uid, key, item, today, since)
            if status != "ready":
                return 400, {"ok": False, "error": "已领取" if status == "claimed" else "任务未完成"}
            amount = str(Decimal(item["amount"]))
            cur.execute("INSERT INTO redeem_rewards (user_id,type,period,amount) VALUES (%s,%s,%s,%s)",
                        (uid, key, period, amount))
            cur.execute("UPDATE users SET coins = coins + %s WHERE id=%s", (amount, uid))
        return 200, {"ok": True, "gained": item["amount"]}
