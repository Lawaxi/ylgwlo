"""Hi-Lo。使用精确分数保存本局倍率，显示和领取时才转换为十分之一金币。"""
import secrets
from fractions import Fraction
from . import GameError, NeedPortrait


class HiLo:
    key = "hilo"
    title = "Hi-Lo"
    bets = (10, 20, 50)

    def __init__(self, bets=None, limit=1000):
        if bets:
            self.bets = tuple(bets)
        self.limit = limit

    @staticmethod
    def _draw(photo):
        # 图片有效后再抽牌，点数与照片完全独立。
        i = secrets.randbelow(52)
        return {"rank": i // 4 + 1, "suit": i % 4, "photo": photo}

    def initial(self, photo, fixed=None):
        if not photo:
            raise NeedPortrait
        card = self._draw(photo)
        if fixed:
            card.update(fixed)
        return {"card": card, "start": card, "ratio": [1, 1], "trace": [],
                "wins": 0, "skips": 0}

    @staticmethod
    def keep(state):
        return state["first"]

    def swap(self, state, pick=None, photo=None):
        if pick is not None:
            if state["wins"]:
                raise GameError("只能在下注前指定首牌")
            if type(pick) is not int or not 0 <= pick < 52:
                raise GameError("无效的首牌")
            if not photo:
                raise NeedPortrait
            card = {"rank": pick // 4 + 1, "suit": pick % 4, "photo": photo}
            if state["trace"]:
                state["trace"][-1] = dict(card, choice="skip")
            else:
                state["start"] = card
        else:
            if state["skips"] >= 52:
                raise GameError("本局跳牌次数已用完")
            if not photo:
                raise NeedPortrait
            state["skips"] += 1
            card = self._draw(photo)
            state["trace"].append(dict(card, choice="skip"))
        state["card"] = card
        return state

    @staticmethod
    def _targets(rank):
        # 独立同点模式为 high / same / low，经典模式为 ge / le。
        # 极端点数只保留严格方向或猜同点，防止出现 100% 命中的选项。
        options = {"same": (rank,)}
        if rank < 13:
            options["high"] = range(rank + 1, 14)
        if rank > 1:
            options["low"] = range(1, rank)
        if 1 < rank < 13:
            options["ge"] = range(rank, 14)
            options["le"] = range(1, rank + 1)
        return options

    def _quotes(self, state, stake):
        # 目标返还率按整局 99% 计，倍率 = 0.99 / 连续猜中路径概率。
        factor = Fraction(*state["ratio"]) if state["wins"] else Fraction(99, 100)
        limit = state.get("limit", self.limit)
        rank = state["card"]["rank"]
        for side, targets in self._targets(rank).items():
            # 首猜前提供两种报价。首猜后只允许锁定模式下的选项。
            if "classic" in state and 1 < rank < 13:
                if (side in ("ge", "le")) != state["classic"]:
                    continue
            multiple = factor * 13 / len(targets)
            yield side, targets, multiple, stake * multiple <= limit

    def view(self, state, stake):
        ratio = Fraction(*state["ratio"])
        bets = (stake,) if stake else self.bets
        quotes = {}
        for bet in bets:
            quotes[str(bet)] = {
                side: {"count": len(targets), "factor": float(multiple / ratio), "allowed": allowed}
                for side, targets, multiple, allowed in self._quotes(state, bet)
            }
        return {**self._summary(state, "state"),
                "limit": state.get("limit", self.limit), "amount": int(stake * 10 * ratio),
                "options": quotes}

    @staticmethod
    def _summary(state, kind):
        return {"kind": kind, "classic": state.get("classic", False),
                "trace": state["trace"], "multi": float(Fraction(*state["ratio"])),
                "card": state["card"], "wins": state["wins"], "start": state["start"], "skips": state["skips"]}

    def must_collect(self, state, stake):
        # 即使跳到最有利的点数也会超限，或者跳牌已用完且没有可选方向。
        return (stake * Fraction(*state["ratio"]) * 13 > state["limit"] * 12 or
                (state["skips"] == 52 and not any(q[3] for q in self._quotes(state, stake))))

    def cashout(self, state, stake):
        if not state["wins"]:
            raise GameError("首猜猜中后方可领取")
        return int(stake * 10 * Fraction(*state["ratio"])), self._summary(state, "cashout")

    def play(self, state, stake, choice, photo, options):
        # A/K 的按钮相同，不能根据首猜方向推断模式。
        classic = options.get("classic", state.get("classic", False))
        if type(classic) is not bool:
            raise GameError("经典双选设置无效")
        if state["wins"] and classic != state.get("classic", False):
            raise GameError("本局已开始，不能切换经典双选")
        state["classic"] = classic
        for side, targets, multiple, allowed in self._quotes(state, stake):
            if side == choice:
                break
        else:
            raise GameError("不能选择这个方向")
        if not allowed:
            raise GameError("该方向超过单局上限")
        if not photo:
            raise NeedPortrait
        if not state["wins"]:
            state["first"] = {k: state["card"][k] for k in ("rank", "suit")}
        drawn = self._draw(photo)
        won = drawn["rank"] in targets
        ratio = multiple if won else Fraction(0)
        # 单步倍率必须与点击时一致，后续只乘 1/p，不重复扣 1%。
        step = dict(drawn, choice=choice, factor=float(ratio / Fraction(*state["ratio"])))
        state.update(card=drawn, wins=state["wins"] + int(won),
                     limit=state.get("limit", self.limit), ratio=[ratio.numerator, ratio.denominator])
        state["trace"].append(step)
        if not won:
            return state, self._summary(state, "loss"), 0
        if self.must_collect(state, stake):
            return state, self._summary(state, "auto"), int(stake * 10 * ratio)
        return state, self._summary(state, "win"), None
