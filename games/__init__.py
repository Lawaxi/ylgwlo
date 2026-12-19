"""游戏注册、持久化与结算。即时游戏与等待外部抽卡的游戏共享钱包和历史。
会话内保存锁定本金和牌局，每次操作轮换凭证。终局流水记整局净收益。
"""
import json
import re
import secrets
from decimal import Decimal


class GameError(Exception):
    pass


class ImageUnavailable(GameError):
    """候选图片都不可用，本次操作未提交。"""


class NeedMember(Exception):
    """先释放数据库行锁，再联网验证本次发牌的成员图片。"""


class GameManager:
    def __init__(self, db, disabled="", hilo_bets=None, hilo_limit=1000, card_info=None,
                 star_catalog=None, up_recorder=None, keno_up_rate=6, member_loader=None):
        from .hilo import HiLo
        from .sense import Sense
        from .keno import Keno
        self.db = db
        self.member_loader = member_loader
        self.games = {}
        self.disabled = {s.strip().lower() for s in str(disabled).replace("，", ",").split(",")}
        self.register(Sense(card_info))
        self.register(Keno(star_catalog, up_recorder, keno_up_rate))
        self.register(HiLo(hilo_bets, hilo_limit))

    def register(self, game):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", game.key) or game.key in self.games:
            raise ValueError("游戏标识不合法或重复")
        if not game.bets or any(type(b) is not int or b <= 0 for b in game.bets):
            raise ValueError("游戏注额必须为正整数")
        self.games[game.key] = game

    def listing(self, uid=None):
        # 停用后仍允许未结束的玩家领取。停用的游戏没有新下注入口。
        pending = set()
        if uid is not None and self.db.games_ready and self.disabled.intersection(self.games):
            pending = self.db.active_games(uid)
        return [{"key": g.key, "title": g.title, "bets": list(g.bets)}
                for g in self.games.values() if g.key not in self.disabled or g.key in pending]

    @staticmethod
    def _wallet(cur, uid, coins, change):
        updated = coins + change
        if updated < 0:
            raise GameError("金币不足，请重新同步")
        if updated > Decimal("99999999999.9"):
            raise GameError("余额已达上限，请先使用部分金币")
        if change:
            cur.execute("UPDATE users SET coins=coins+%s WHERE id=%s AND coins>=%s",
                        (change, uid, max(0, -change)))
            if cur.rowcount != 1:
                raise GameError("余额变化，请重新同步")
            cur.execute("SELECT coins FROM users WHERE id=%s", (uid,))
            if Decimal(str(cur.fetchone()["coins"])) != updated:
                raise GameError("金币精度不符，请检查数据库")
        return updated

    @staticmethod
    def history_page(cur, uid, game, before=None):
        size = getattr(game, "history_size", 5)
        cur.execute("SELECT id,result_json FROM redeem_game_rounds WHERE user_id=%s AND game_key=%s "
                    "AND id<%s ORDER BY id DESC LIMIT %s", (uid, game.key, before or 2**63-1, size + 1))
        rows = cur.fetchall()
        return {"history": [json.loads(r["result_json"]) for r in rows[:size]],
                "before": rows[size-1]["id"] if len(rows) > size else None}

    def handle(self, uid, body):
        key, action = body.get("game"), body.get("action")
        game = self.games.get(key) if isinstance(key, str) else None
        if game and action == "history" and getattr(game, "has_history", True):
            before = body.get("before")
            if before is not None and (type(before) is not int or not 0 < before < 2**63):
                raise GameError("历史页无效")
            with self.db.game_transaction(uid) as (cur, user):
                if not user:
                    raise GameError("账号不存在")
                return {"ok": True, **self.history_page(cur, uid, game, before)}
        if not game or action not in ("state", "play", "cashout", "swap", "finish"):
            raise GameError("游戏或操作不存在")
        token = body.get("round")
        if action != "state" and (not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token)):
            raise GameError("局号无效，请重新同步")
        disabled = key in self.disabled
        if disabled and action not in ("state", "cashout", "finish"):
            raise GameError("游戏已停用，仅可领取")

        if hasattr(game, "handle"):
            return game.handle(self, uid, body, disabled)
        if action == "finish":
            raise GameError("游戏或操作不存在")
        try:
            return self._apply(uid, game, action, token, disabled, body)
        except NeedMember:
            pass
        # 只有即将发新牌的请求才走到这里，读取历史、恢复旧局、领取不联网。
        wid = self.member_loader() if self.member_loader else None
        if not wid:
            raise ImageUnavailable("取图失败，请重试")
        # 等待图片期间用户可能已在别处操作，重新检查局号和余额。
        return self._apply(uid, game, action, token, disabled, body, wid)

    def _apply(self, uid, game, action, token, disabled, body, wid=None):
        key = game.key
        with self.db.game_transaction(uid) as (cur, user):
            if not user:
                raise GameError("账号不存在")
            coins = Decimal(str(user["coins"]))
            cur.execute("SELECT round_key,stake,state_json FROM redeem_game_sessions "
                        "WHERE user_id=%s AND game_key=%s FOR UPDATE", (uid, key))
            row = cur.fetchone()
            if row:
                current, stake, state = row["round_key"], int(row["stake"]), json.loads(row["state_json"])
            else:
                if disabled:
                    raise GameError("游戏已停用")
                if action != "state":
                    raise GameError("请重新同步")
                current, stake, state = secrets.token_hex(16), 0, game.initial(wid)
                cur.execute("INSERT INTO redeem_game_sessions (user_id,game_key,round_key,stake,state_json) "
                            "VALUES (%s,%s,%s,0,%s)", (uid, key, current, json.dumps(state)))
            stale = action != "state" and token != current
            if "opening" in state:
                if disabled:
                    raise GameError("游戏已停用")
                # 首次请求新局时才发首牌。
                if action != "state" and not stale:
                    raise GameError("请重新同步")
                state = game.initial(wid, state["opening"])
                cur.execute("UPDATE redeem_game_sessions SET state_json=%s WHERE user_id=%s AND game_key=%s",
                            (json.dumps(state), uid, key))
            event = None
            if action != "state" and not stale:
                paid = None  # None 表示未结束，0 表示本局失败
                if action == "swap":
                    state = game.swap(state, wid, body.get("pick"))
                    event = {"kind": "swap"}
                    if stake and game.must_collect(state, stake):
                        paid, event = game.cashout(state, stake)
                        event["kind"] = "auto"
                elif action == "cashout":
                    if not stake:
                        raise GameError("没有可领取的奖金")
                    paid, event = game.cashout(state, stake)
                else:
                    bet = body.get("bet")
                    if type(bet) is not int or (stake and bet != stake) or (not stake and bet not in game.bets):
                        raise GameError("本局注额无效")
                    if not stake and coins < bet:
                        raise GameError("金币不足，请重新同步")
                    state, event, paid = game.play(state, bet, body.get("choice"), body, wid)
                    if not stake:
                        stake = bet
                        coins = self._wallet(cur, uid, coins, -Decimal(stake))
                if paid is not None:
                    if type(paid) is not int or paid < 0:
                        raise RuntimeError("游戏结算金额异常")
                    credit = Decimal(paid) / 10
                    coins = self._wallet(cur, uid, coins, credit)
                    event.update({"stake": stake, "paid": paid, "net": paid - stake * 10})
                    cur.execute("INSERT INTO redeem_game_rounds "
                                "(user_id,game_key,round_key,bet,net,balance,result_json) "
                                "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                                (uid, key, current, stake, credit - stake, coins, json.dumps(event)))
                    fixed = game.keep(state) if body.get("keep") is True else None
                    stake, state = 0, {"opening": fixed}
                # 凭证只用一次，连猜与领取竞争时只会执行先取得行锁的请求。
                current = secrets.token_hex(16)
                cur.execute("UPDATE redeem_game_sessions SET round_key=%s,stake=%s,state_json=%s "
                            "WHERE user_id=%s AND game_key=%s", (current, stake, json.dumps(state), uid, key))
                if cur.rowcount != 1:
                    raise RuntimeError("游戏状态写入失败")

            view = None if "opening" in state else game.view(state, stake)
            return {"ok": True, "game": key, "round": current, "view": view,
                    "coins": f"{coins:.1f}", "stake": stake, "bets": list(game.bets),
                    "stale": stale, "event": event, "disabled": disabled}
