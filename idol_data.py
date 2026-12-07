"""地偶图鉴数据：读取地偶插件生成的 idol_schoid_json.json，按 地区 -> 团 分类，并匹配用户的抽卡记录。

json 中每项的 key（与地偶插件 config.py 一致）：
  id    成员 id（团体成员为 团id+成员id，solo 为 id）—— 对应 idol_lottery_records.wife_id
  gn    团名（solo 为空）
  sn    成员名
  img   头像（相对路径或完整 URL）
  city  城市（已去掉“市”）
  type  0 团体成员 / 1 solo
"""
import json
import threading
from pathlib import Path
from typing import Any, Dict, List

from astrbot.api import logger

IMAGE_BASE = "https://idol.schoid.cn"
TYPE_SOLO = 1

OTHER_REGION = "其他"                         # json 中没有城市的成员
UNMATCHED_REGION = "未匹配"                   # 有抽卡记录但在 json 中找不到的成员（数据被更新/删除）
SOLO_GROUP = "Solo"


def _image_url(img: str) -> str:
    img = img or ""
    if not img:
        return ""
    if img.startswith("http://") or img.startswith("https://"):
        return img
    return IMAGE_BASE + img


class IdolCatalog:
    def __init__(self, path: str = "idol_schoid_json.json"):
        self.path = Path(path or "idol_schoid_json.json")
        self._lock = threading.Lock()
        self._mtime = None
        self._regions: List[Dict[str, Any]] = []   # [{name, groups:[{name, members:[{id,name,img}]}]}]
        self._index: Dict[str, Dict[str, Any]] = {}
        self._meta: Dict[str, Dict[str, str]] = {}      # 成员 id -> {region 地区, group 团体}
        self._error = ""

    # ---------------- 加载（文件更新后自动重新读取） ----------------

    def _load(self):
        with self._lock:
            try:
                mtime = self.path.stat().st_mtime
            except OSError:
                if self._mtime is not None or not self._error:
                    logger.warning(f"【兑换】找不到地偶数据文件: {self.path.resolve()}")
                self._regions, self._index, self._mtime = [], {}, None
                self._error = f"未找到地偶数据文件：{self.path}"
                return
            if mtime == self._mtime:
                return
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, list):
                    raise ValueError("文件格式应为列表")
            except Exception as e:
                logger.error(f"【兑换】读取地偶数据失败: {e}")
                self._regions, self._index, self._mtime = [], {}, None
                self._error = f"读取地偶数据失败：{e}"
                return

            tree: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
            index: Dict[str, Dict[str, Any]] = {}
            meta: Dict[str, Dict[str, str]] = {}
            for s in data:
                sid = str(s.get("id", "")).strip()
                if not sid or sid in index:
                    continue
                region = (s.get("city") or "").strip() or OTHER_REGION
                if s.get("type") == TYPE_SOLO:
                    group = SOLO_GROUP
                else:
                    group = (s.get("gn") or "").strip() or "未命名"
                member = {"id": sid, "name": s.get("sn") or sid, "img": _image_url(s.get("img"))}
                tree.setdefault(region, {}).setdefault(group, []).append(member)
                index[sid] = member
                meta[sid] = {"region": region, "group": group}

            # 地区按该地区的成员总数从大到小排（相同时保持文件中出现的先后顺序）
            def region_size(name: str) -> int:
                return sum(len(ms) for ms in tree[name].values())

            regions = []
            for name in sorted(tree, key=lambda n: -region_size(n)):
                groups = tree[name]
                gnames = sorted(g for g in groups if g != SOLO_GROUP)
                if SOLO_GROUP in groups:
                    gnames.append(SOLO_GROUP)
                regions.append({"name": name, "groups": [{"name": g, "members": groups[g]} for g in gnames]})
            self._regions, self._index, self._mtime, self._error = regions, index, mtime, ""
            self._meta = meta
            logger.info(f"【兑换】已加载地偶数据 {len(index)} 人，{len(regions)} 个地区")

    def meta(self, wid: str) -> Dict[str, str]:
        """成员的地区 / 团体（详情页用），找不到返回空"""
        self._load()
        return self._meta.get(str(wid), {})

    def lookup(self, wid: str):
        """按成员 id 取成员（{id, name, img}），找不到返回 None"""
        self._load()
        return self._index.get(str(wid))

    # ---------------- 视图 ----------------

    def view(self, records: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        records: 用户未兑换的 idol_lottery_records（含 id / wife_id / wife_name / sense）
        返回：全部 地区 -> 团 -> 成员 及 抽中统计；cards 为 {成员id: [{id: 记录id, sense}]}（同一成员抽到几次就有几张，情愫从高到低；locked 为锁定状态 0/1/2）
        """
        self._load()
        cards: Dict[str, List[Dict[str, int]]] = {}
        names: Dict[str, str] = {}
        for r in records:
            wid = str(r["wife_id"])
            cards.setdefault(wid, []).append(
                {"id": int(r["id"]), "sense": int(r["sense"]), "locked": int(r.get("locked") or 0)})
            names.setdefault(wid, r.get("wife_name") or wid)
        for lst in cards.values():
            lst.sort(key=lambda c: (-c["sense"], c["id"]))

        regions_out = []
        total = owned = 0
        for rg in self._regions:
            groups_out = []
            rt = ro = 0
            for g in rg["groups"]:
                go = sum(1 for m in g["members"] if m["id"] in cards)
                groups_out.append({"name": g["name"], "total": len(g["members"]), "owned": go, "members": g["members"]})
                rt += len(g["members"])
                ro += go
            regions_out.append({"name": rg["name"], "total": rt, "owned": ro, "groups": groups_out})
            total += rt
            owned += ro

        # 有记录但 json 里找不到的成员：单独放一个「未匹配」地区，避免卡牌凭空消失（不计入「全部」）
        orphans = [{"id": wid, "name": names[wid], "img": ""} for wid in cards if wid not in self._index]
        if orphans:
            regions_out.append({
                "name": UNMATCHED_REGION, "total": len(orphans), "owned": len(orphans),
                "groups": [{"name": UNMATCHED_REGION, "total": len(orphans), "owned": len(orphans), "members": orphans}],
            })

        return {
            "ok": True,
            "error": self._error,
            "total": total,
            "owned": owned,
            "regions": regions_out,
            "cards": cards,
        }
