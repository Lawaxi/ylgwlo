"""48 图鉴数据：读取 ylgwlo 插件生成的 star_data.json，按「期数」或「团」分类，并匹配用户的抽卡记录。

star_data.json 中每项的 key（与 ylgwlo 插件 config.py 一致）：
  sid 成员 id（对应 lottery_records.wife_id，头像也用它）   s 名字   n 昵称
  g   团（SNH / GNZ / BEJ / CKG / SHY / CGT / IDFT …）       t 队（SII / NII / X / Ft …，可能为空）
  p   期（如 "SNH48 二十三期生"）

同目录下两个配置文件：
  generations.json  期 -> 出道日期。按日期由早到晚排序，不在表中的期排在最末尾
  teams.json        队伍的显示顺序与样式（CSS 直接写在 json 里，可写渐变，实现左右双色）
"""
import json
import secrets
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from astrbot.api import logger

BASE_DIR = Path(__file__).parent
UNMATCHED = "未匹配"          # 有抽卡记录但在 star_data.json 中找不到的成员
OTHER_PERIOD = "其他"         # 没有期数的成员
FALLBACK_STYLE = "background:#BBB;color:#1f2430"


def team_label(g: str, t: str) -> str:
    g, t = (g or "").strip(), (t or "").strip()
    if t in {"SNH48", "GNZ48", "BEJ48", "CKG48", "CGT48"} or not g:
        return t or "未知团体"
    if g == "明星殿堂":
        return g
    if g == "IDFT":
        return "IDOLS Ft"
    teams = {"SII", "NII", "HII", "X", "XII", "Ft", "G", "NIII",
             "Z", "B", "E", "J", "C", "K", "SIII", "HIII", "CII", "GII"}
    return f"{g}48 Team {t}" if t in teams else f"{g}48 {t}"

class StarCatalog:
    def __init__(self, star_file: str = "star_data.json"):
        self.path = Path(star_file or "star_data.json")
        self._lock = threading.Lock()
        self._mtime = None
        self._error = ""
        self._index: Dict[str, Dict[str, Any]] = {}
        self._meta: Dict[str, Dict[str, str]] = {}      # 成员 id -> {team 队伍, period 期数}
        self._groups: Dict[str, List[Dict[str, Any]]] = {"team": [], "period": []}

        self._generations = self._read_json("generations.json", {})
        teams_cfg = self._read_json("teams.json", {})
        self._default_style = teams_cfg.get("default_style") or FALLBACK_STYLE
        self._teams: List[Dict[str, str]] = [
            t for t in (teams_cfg.get("teams") or []) if isinstance(t, dict) and t.get("name")
        ]

    @staticmethod
    def _read_json(name: str, default):
        try:
            with open(BASE_DIR / name, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"【兑换】读取 {name} 失败: {e}")
            return default

    # ---------------- 加载（文件更新后自动重新读取） ----------------

    def _load(self):
        with self._lock:
            try:
                mtime = self.path.stat().st_mtime
            except OSError:
                if self._mtime is not None or not self._error:
                    logger.warning(f"【兑换】找不到 48 成员数据文件: {self.path.resolve()}")
                self._index, self._groups, self._mtime = {}, {"team": [], "period": []}, None
                self._error = f"未找到 48 成员数据文件：{self.path}"
                return
            if mtime == self._mtime:
                return
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, list):
                    raise ValueError("文件格式应为列表")
            except Exception as e:
                logger.error(f"【兑换】读取 48 成员数据失败: {e}")
                self._index, self._groups, self._mtime = {}, {"team": [], "period": []}, None
                self._error = f"读取 48 成员数据失败：{e}"
                return

            index: Dict[str, Dict[str, Any]] = {}
            meta: Dict[str, Dict[str, str]] = {}
            stars: List[Dict[str, Any]] = []
            for s in data:
                sid = str(s.get("sid", "")).strip()
                if not sid or sid in index:       # star_data.json 开头的固定成员可能与接口数据重复
                    continue
                label = team_label(s.get("g"), s.get("t"))
                period = (s.get("p") or "").strip()
                name = s.get("s") or sid
                member = {
                    "id": sid,
                    "name": name,
                    # 搜索用：名字 昵称 队名 期数
                    "k": f"{name} {s.get('n') or ''} {label} {period}".lower(),
                }
                index[sid] = member
                meta[sid] = {"team": label, "period": period}
                stars.append({"member": member, "g": (s.get("g") or "").strip(), "label": label, "period": period})

            self._index = index
            self._meta = meta
            self._groups = {"team": self._group_by_team(stars), "period": self._group_by_period(stars)}
            self._mtime, self._error = mtime, ""
            logger.info(f"【兑换】已加载 48 成员数据 {len(index)} 人")

    # ---------------- 分组 ----------------

    def _group_by_team(self, stars: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        table = {t["name"].lower(): t for t in self._teams}
        buckets: Dict[str, List[Dict[str, Any]]] = {}      # 表中的队伍：小写队名 -> 成员
        unknown: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}   # 表外的队伍：g(大写) -> 队名 -> 成员
        for s in stars:
            key = s["label"].lower()
            if key in table:
                buckets.setdefault(key, []).append(s["member"])
            else:
                unknown.setdefault(s["g"].upper(), {}).setdefault(s["label"], []).append(s["member"])

        out: List[Dict[str, Any]] = []
        used_g: List[str] = []                              # g 的先后顺序以表中首次出现为准
        for t in self._teams:
            g = str(t.get("g", "")).upper()
            if g not in used_g:
                used_g.append(g)

        def add_unknown(leftovers: Dict[str, List[Dict[str, Any]]]):
            for label in sorted(leftovers):
                out.append({"name": label, "style": self._default_style, "members": leftovers[label]})

        for g in used_g:
            for t in self._teams:
                if str(t.get("g", "")).upper() != g:
                    continue
                members = buckets.get(t["name"].lower())
                if members:
                    out.append({"name": t["name"], "style": t.get("style") or self._default_style, "members": members})
            add_unknown(unknown.pop(g, {}))                 # 该 g 下表里没有的队伍，附在这个 g 的最后，灰色
        for g in sorted(unknown):                           # 表里根本没有的 g，排在最末尾
            add_unknown(unknown[g])
        return out

    def _group_by_period(self, stars: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        order = {}                                          # 期 -> (出道日期, 文件中的位置)
        for i, (p, day) in enumerate(self._generations.items()):
            if not p.startswith("_"):
                order[p] = (str(day), i)
        buckets: Dict[str, List[Dict[str, Any]]] = {}
        for s in stars:
            buckets.setdefault(s["period"] or OTHER_PERIOD, []).append(s["member"])

        known = sorted((p for p in buckets if p in order), key=lambda p: order[p])        # 出道时间由早到晚
        unknown = sorted(p for p in buckets if p not in order and p != OTHER_PERIOD)       # 不在表中的排在最末尾
        names = known + unknown + ([OTHER_PERIOD] if OTHER_PERIOD in buckets else [])
        return [{"name": p, "style": "", "members": buckets[p]} for p in names]

    def member_candidates(self, count=5) -> List[str]:
        """为一次发牌随机抽取不同的成员编号。"""
        self._load()
        ids = [sid for sid in self._index if sid.isascii() and sid.isdigit() and len(sid) <= 12]
        return secrets.SystemRandom().sample(ids, min(count, len(ids)))

    def meta(self, wid: str) -> Dict[str, str]:
        """成员的队伍 / 期数（详情页用），找不到返回空"""
        self._load()
        return self._meta.get(str(wid), {})

    def lookup(self, wid: str):
        """按成员 id 取成员（{id, name, k}），找不到返回 None"""
        self._load()
        return self._index.get(str(wid))

    # ---------------- 视图 ----------------

    def view(self, records: List[Dict[str, Any]], by: str = "period") -> Dict[str, Any]:
        """
        records: 用户未兑换的 lottery_records（含 id / wife_id / wife_name / sense / locked）
        by: "period" 按期数 / "team" 按团
        返回结构与地偶图鉴一致：regions（这里只有一个无名地区）-> groups -> members，以及
        cards {成员id: [{id: 记录id, sense, locked}]}（抽到几次就有几张，情愫从高到低）
        """
        self._load()
        by = by if by in ("period", "team") else "period"

        cards: Dict[str, List[Dict[str, int]]] = {}
        names: Dict[str, str] = {}
        for r in records:
            wid = str(r["wife_id"])
            cards.setdefault(wid, []).append(
                {"id": int(r["id"]), "sense": int(r["sense"]), "locked": int(r.get("locked") or 0)})
            names.setdefault(wid, r.get("wife_name") or wid)
        for lst in cards.values():
            lst.sort(key=lambda c: (-c["sense"], c["id"]))

        groups_out = []
        total = owned = 0
        for g in self._groups[by]:
            go = sum(1 for m in g["members"] if m["id"] in cards)
            groups_out.append({"name": g["name"], "style": g["style"], "total": len(g["members"]),
                               "owned": go, "members": g["members"]})
            total += len(g["members"])
            owned += go

        # 有记录但 star_data.json 里找不到的成员：放进「未匹配」，不计入「全部」
        orphans = [{"id": wid, "name": names[wid], "k": names[wid].lower()} for wid in cards if wid not in self._index]
        if orphans:
            groups_out.append({"name": UNMATCHED, "style": self._default_style, "total": len(orphans),
                               "owned": len(orphans), "members": orphans})

        return {
            "ok": True,
            "error": self._error,
            "by": by,
            "total": total,
            "owned": owned,
            "regions": [{"name": "", "total": total, "owned": owned, "groups": groups_out}],
            "cards": cards,
        }
