import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

CATALOG_URL = "https://idol.schoid.cn/app-content/catalog.json"
IDOL_URL = "https://idol.schoid.cn/app-content/idols/{}.json"
IMAGE_BASE = "https://idol.schoid.cn"
HEADERS = {"User-Agent": "Mozilla/5.0"}

TYPE_GROUP = 0
TYPE_SOLO = 1


class Config:

    def __init__(self, cfg):
        self.cfg = cfg
        self.star_data_file = "idol_schoid_json.json"
        self.star_data = []
        self._star_index: Dict[str, Dict[str, Any]] = {}
        self._load_star_data()

    def get_lottery_commands(self):
        return [cmd.strip() for cmd in self.cfg.get("lottery", "").split(",")]

    def get_data_commands(self):
        return [cmd.strip() for cmd in self.cfg.get("data", "").split(",")]

    def get_wish_commands(self):
        return [cmd.strip() for cmd in self.cfg.get("wish", "").split(",")]

    def get_rank_commands(self):
        return [cmd.strip() for cmd in self.cfg.get("rank", "").split(",")]

    def get_star_data(self):
        return self.star_data

    def get_bring_threshold(self):
        return self.cfg.get("bring_threshold", 80)

    # ---------- 数据查询辅助 ----------

    def _rebuild_index(self):
        self._star_index = {str(s.get("id", "")): s for s in self.star_data}

    def get_star_by_id(self, star_id: str) -> Optional[Dict[str, Any]]:
        return self._star_index.get(str(star_id))

    @staticmethod
    def get_display_name(star: Dict[str, Any]) -> str:
        """团体成员显示为 sn（gn），solo 显示为 sn"""
        sn = star.get("sn", "")
        gn = star.get("gn", "")
        if star.get("type") == TYPE_GROUP and gn:
            return f"{sn}（{gn}）"
        return sn

    def get_name_by_id(self, star_id: str) -> str:
        star = self.get_star_by_id(star_id)
        return self.get_display_name(star) if star else str(star_id)

    @staticmethod
    def get_image_url(star: Dict[str, Any]) -> str:
        img = star.get("img", "") or ""
        if not img:
            return ""
        if img.startswith("http://") or img.startswith("https://"):
            return img
        return IMAGE_BASE + img

    def find_stars_by_name(self, text: str) -> List[Dict[str, Any]]:
        """按名字查找许愿对象。
        优先匹配带团名的写法（"团名 成员名" / "团名成员名" / "成员名（团名）"），
        没有再按成员名 sn 匹配（可能返回多个同名对象）。
        """
        text = text.strip()
        qualified = []
        for s in self.star_data:
            gn, sn = s.get("gn", ""), s.get("sn", "")
            if s.get("type") == TYPE_GROUP and gn and text in (
                f"{gn} {sn}", f"{gn}{sn}", f"{sn}（{gn}）", f"{sn}({gn})"
            ):
                qualified.append(s)
        if qualified:
            return qualified
        return [s for s in self.star_data if s.get("sn") == text]

    # ---------- 数据加载 / 下载 ----------

    def _load_star_data(self):
        if Path(self.star_data_file).exists():
            with open(self.star_data_file, 'r', encoding='utf-8') as f:
                self.star_data = json.load(f)
            self._rebuild_index()
        else:
            self.download_star_data()

    @staticmethod
    def _fetch_json(url: str):
        response = requests.get(url, headers=HEADERS, timeout=10)
        response.raise_for_status()
        return response.json()

    def _fetch_group(self, idol_id: str):
        """获取团体详情，失败返回 None"""
        try:
            return self._fetch_json(IDOL_URL.format(idol_id))
        except Exception:
            return None

    def download_star_data(self) -> str:
        try:
            catalog = self._fetch_json(CATALOG_URL)
            idols = catalog.get("idols") if isinstance(catalog, dict) else catalog
            if not isinstance(idols, list):
                raise ValueError(f"接口返回格式异常: {str(catalog)[:200]}")

            groups = [i for i in idols if i.get("type") == "group" and i.get("id") is not None]
            with ThreadPoolExecutor(max_workers=8) as pool:
                group_details = list(pool.map(lambda i: self._fetch_group(i["id"]), groups))
            detail_by_id = {str(g["id"]): d for g, d in zip(groups, group_details)}

            star_data = []
            failed_groups = 0
            for idol in idols:
                if idol.get("id") is None:
                    continue
                idol_id = str(idol["id"])
                idol_type = idol.get("type")

                if idol_type == "group":
                    detail = detail_by_id.get(idol_id)
                    if not isinstance(detail, dict):
                        failed_groups += 1
                        continue
                    avatar_members = (detail.get("avatar") or {}).get("members") or {}
                    for m in detail.get("members", []) or []:
                        if m.get("id") is None:
                            continue
                        member_id = str(m["id"])
                        # 头像在 avatar.members[成员id].avatar 中，取不到再退回 profileImage
                        avatar = (avatar_members.get(member_id) or {}).get("avatar") or ""
                        img = avatar or m.get("profileImage", "") or ""
                        star_data.append({
                            "id": idol_id + member_id,
                            "gn": idol.get("name", ""),
                            "sn": m.get("name", ""),
                            "img": img,
                            "type": TYPE_GROUP,
                        })
                elif idol_type == "solo":
                    star_data.append({
                        "id": idol_id,
                        "gn": "",
                        "sn": idol.get("name", ""),
                        "img": idol.get("coverImage", "") or "",
                        "type": TYPE_SOLO,
                    })

            if not star_data:
                raise ValueError("未获取到任何数据")

            with open(self.star_data_file, "w", encoding="utf-8") as f:
                json.dump(star_data, f, ensure_ascii=False, indent=2)

            self.star_data.clear()
            self.star_data.extend(star_data)
            self._rebuild_index()

            msg = f"已更新 {len(self.star_data)} 人"
            if failed_groups:
                msg += f"（{failed_groups} 个团体获取失败）"
            return msg

        except Exception as e:
            return f"获取失败: {e}"
