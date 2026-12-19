"""猜情愫。两个卡池共用一个会话，每池各有一笔独立的待结算竞猜。"""
import json
import secrets
import time
from decimal import Decimal

from . import GameError


class Sense:
    key = "sense"
    title = "猜情愫"
    bets = (10, 20, 50)
    kinds = ("48", "idol")
    history_size = 24
    total = 101  # 等概率情愫点数 1～101

    def __init__(self, card_info=None):
        self.card_info = card_info

    def _place(self, body, kind):
        bet, target = body.get("bet"), body.get("target")
        if type(bet) is not int or bet not in self.bets:
            raise GameError("注额无效")
        side = body.get("side", "high")  # 旧页面只支持猜大
        if side not in ("low", "high"):
            raise GameError("竞猜方向无效")
        if type(target) is not int or not 2 <= target < self.total:
            raise GameError("请选择 2 到 100 之间的整数")
        # 严格比较，命中率 = 可命中点数 / 101，含本金倍率 = 0.99 / 命中率。
        hits = target - 1 if side == "low" else self.total - target
        # 金额以 0.1 金币为单位。锁定含本金的返还，结算不读取客户端报价。
        return {"kind": kind, "stake": bet, "target": target, "side": side,
                "placed": int(time.time()), "total": self.total,
                "prize": bet * 10 * 99 * self.total // (100 * hits)}

    def _match(self, cur, table, uid, ticket):
        # 不过滤 redeemed、locked，防止回收或上架后改变第一抽。市场购入不算抽奖。
        cur.execute(f"SELECT id, wife_id, wife_name, sense, is_wish, `timestamp` FROM {table} "
                    "WHERE user_id=%s AND `timestamp`>%s AND from_market=0 "
                    "ORDER BY `timestamp` ASC, id ASC LIMIT 1", (uid, ticket["placed"]))
        row = cur.fetchone()
        if not row:
            return False
        sense = int(row["sense"]) - (10 if int(row["is_wish"] or 0) == 1 else 0)
        wid = str(row["wife_id"])
        name = str(row["wife_name"] or wid)
        img = ""
        if ticket["kind"] == "idol" and self.card_info:
            _, img = self.card_info(1, wid, name)
        ticket["card"] = {"id": str(row["id"]), "wid": wid, "name": name, "img": img,
                          "sense": sense, "drawn": int(row["timestamp"])}
        # 升级前已下注的记录没有 side，按原先的猜大条件和已锁定奖金结算。
        target = ticket["target"]
        won = sense < target if ticket.get("side") == "low" else sense > target
        ticket["paid"] = ticket["prize"] if won else 0
        ticket["net"] = ticket["paid"] - ticket["stake"] * 10
        return True

    def handle(self, manager, uid, body, disabled):
        action, kind = body["action"], body.get("kind")
        if action not in ("state", "play", "cashout", "finish"):
            raise GameError("操作无效")
        if action != "state" and kind not in self.kinds:
            raise GameError("卡池无效")
        db = manager.db
        available = [k for k in self.kinds if db.tables_present.get(k)]
        with db.game_transaction(uid) as (cur, user):
            if not user:
                raise GameError("账号不存在")
            coins = Decimal(str(user["coins"]))
            cur.execute("SELECT round_key,state_json FROM redeem_game_sessions "
                        "WHERE user_id=%s AND game_key=%s FOR UPDATE", (uid, self.key))
            row = cur.fetchone()
            tickets = json.loads(row["state_json"]) if row else {}
            token = row["round_key"] if row else secrets.token_hex(16)
            stale = action != "state" and (not row or body["round"] != token)
            changed = False
            event = None
            if action == "state":
                # 只在进入或手动刷新时查询。命中后保存判定快照，刷新不会重新选牌或入账。
                for k, ticket in tickets.items():
                    if k in available and "card" not in ticket:
                        if self._match(cur, db._table(k), uid, ticket):
                            changed = True
            elif not stale:
                if action == "play":
                    if disabled or kind not in available:
                        raise GameError("该卡池暂不可下注")
                    if kind in tickets:
                        raise GameError("请先完成该卡池的竞猜")
                    ticket = self._place(body, kind)
                    coins = manager._wallet(cur, uid, coins, -Decimal(ticket["stake"]))
                    tickets[kind] = ticket
                else:
                    ticket = tickets.get(kind)
                    if not ticket or "card" not in ticket:
                        raise GameError("还没有结果，请刷新")
                    if action != ("cashout" if ticket["paid"] else "finish"):
                        raise GameError("操作与开奖结果不符，请刷新")
                    credit = Decimal(ticket["paid"]) / 10
                    coins = manager._wallet(cur, uid, coins, credit)
                    event = tickets.pop(kind)
                    cur.execute("INSERT INTO redeem_game_rounds "
                                "(user_id,game_key,round_key,bet,net,balance,result_json) "
                                "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                                (uid, self.key, token, ticket["stake"], credit - ticket["stake"],
                                 coins, json.dumps(event)))
                changed = True

            if not row:
                cur.execute("INSERT INTO redeem_game_sessions (user_id,game_key,round_key,stake,state_json) "
                            "VALUES (%s,%s,%s,0,%s)", (uid, self.key, token, "{}"))
            elif changed:
                token = secrets.token_hex(16)
                total = sum(t["stake"] for t in tickets.values())
                cur.execute("UPDATE redeem_game_sessions SET round_key=%s,stake=%s,state_json=%s "
                            "WHERE user_id=%s AND game_key=%s", (token, total, json.dumps(tickets), uid, self.key))
                if cur.rowcount != 1:
                    raise RuntimeError("竞猜状态写入失败")
            history = manager.history_page(cur, uid, self)
            return {"ok": True, "game": self.key, "round": token, "tickets": tickets,
                    "available": available, "bets": list(self.bets), "disabled": disabled,
                    "stale": stale, "coins": f"{coins:.1f}", "event": event, **history}
