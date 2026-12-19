"""在插件目录运行 python tests/verify_keno.py。仅依赖标准库，无需连接数据库。"""
import sys
from fractions import Fraction
from itertools import product
from math import prod
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from games.keno import DRAWS, WEIGHTS, Keno, round_units, scale_for, probability, max_members


def check(chance):
    scale = scale_for(chance)
    # 遍历每一种有序结果，独立计算路径概率，按钱包实际精度验证进位的数学期望。
    returns = {bet: 0 for bet in Keno.bets}
    for hits in product((False, True), repeat=DRAWS):
        mass = prod(chance if hit else 1-chance for hit in hits)
        multiplier = scale * WEIGHTS[sum(hits)]
        for bet in Keno.bets:
            units = bet * 10 * multiplier
            floor = int(units)
            remainder = units - floor
            payout = (1-remainder)*floor + remainder*(floor+1)
            returns[bet] += mass * payout / (bet*10)
    for bet, rtp in returns.items():
        assert rtp == Fraction(99, 100), (bet, chance, rtp)


def main():
    assert DRAWS == 5 and WEIGHTS[0] == 0
    assert all(a < b for a, b in zip(WEIGHTS, WEIGHTS[1:]))
    assert max_members(400) == 99 and max_members(401) == 100
    profiles = []
    for total in (41, 80, 401, 680, 1001):
        for count in range(1, max_members(total) + 1):
            base = Fraction(count, total)
            for up in ("", "other", "chosen"):
                t = dict(size=total, weight=count, rate="3/50", up=up, ids=["chosen"])
                chance = probability(t)
                expected = base if not up else base*Fraction(94, 100) + Fraction(6*(up=="chosen"), 100)
                assert chance == expected
                profiles.append(chance)
    for chance in profiles:
        check(chance)
    # 下注日含 UP，跨日仅取消提醒，报价不动。
    ticket = dict(period=[], team=["A"], stake=10, cards=[], ids=["1"], up="1",
                  day="2026-12-19", rate="3/50", weight=1, size=100)
    today = Keno._view(ticket, ticket["day"])
    tomorrow = Keno._view(ticket, "2026-12-20")
    assert today["upMatch"] and not tomorrow["upMatch"]
    assert today["odds"] == tomorrow["odds"] and today["chance"] == tomorrow["chance"] == 0.0694
    for n in (0, 1, 5, 7, 9):
        with patch("games.keno.secrets.randbelow", return_value=n):
            assert round_units(Fraction(1237, 10)) == 123 + int(n < 7)
            assert round_units(Fraction(0)) == 0
    print(f"通过 {len(profiles)} 组概率，每组 32 种命中顺序，单抽概率保持不变时，三档下注理论返还率均为 99%。")


if __name__ == "__main__":
    main()
