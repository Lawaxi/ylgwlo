import json
import re
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

TYPE_GROUP = 0
TYPE_SOLO = 1

STAR_DATA_FILE = Path(__file__).parent / "weibo_7728357086_reviewed.json"
# 超话/话题：#xxx#，如 #王依柳[超话]# 、#snh48group年度青春盛典#
TOPIC_RE = re.compile(r"#[^#\n]+#")
WEIBO_POST_URL = "https://weibo.com/7728357086/{}"
DEBUT_DATE = date(2021, 9, 9)     # 出道日期
RETIRE_DATE = date(2024, 10, 20)  # 退团日期


class Config:

    def __init__(self, cfg):
        self.cfg = cfg
        self.star_data_file = STAR_DATA_FILE
        # 图片池：每张图片一个条目，id 为 "mblogid-第几张图"（从 1 开始）
        self.star_data: List[Dict[str, Any]] = []
        # mblogid -> 微博对象（带 obj_index，即第几个对象），用于按 wife_id 反查
        self._posts: Dict[str, Dict[str, Any]] = {}
        self._load_star_data()

    def get_lottery_commands(self):
        return [cmd.strip() for cmd in self.cfg.get("lottery", "").split(",")]

    def get_data_commands(self):
        return [cmd.strip() for cmd in self.cfg.get("data", "").split(",")]

    def get_rank_commands(self):
        return [cmd.strip() for cmd in self.cfg.get("rank", "").split(",")]

    def get_star_data(self):
        return self.star_data

    def get_bring_threshold(self):
        return self.cfg.get("bring_threshold", 80)

    # ---------- 数据查询辅助 ----------

    def get_star_by_id(self, star_id: str) -> Optional[Dict[str, Any]]:
        """wife_id 为 "mblogid-第几张图"，split 后回查对应图片"""
        mblogid, sep, num = str(star_id).rpartition("-")
        if not sep:
            return None
        post = self._posts.get(mblogid)
        if not post:
            return None
        try:
            n = int(num)
        except ValueError:
            return None
        images = post["images"]
        if n < 1 or n > len(images):
            return None
        return self._make_star(post, n)

    @staticmethod
    def get_display_name(star: Dict[str, Any]) -> str:
        """显示为 柳柳（日期）"""
        return star.get("sn", "")

    @staticmethod
    def get_image_url(star: Dict[str, Any]) -> str:
        return star.get("img", "") or ""

    @staticmethod
    def get_post_text(star: Dict[str, Any]) -> str:
        return star.get("text", "") or ""

    @staticmethod
    def get_post_link(star: Dict[str, Any]) -> str:
        return star.get("link", "") or ""

    @staticmethod
    def get_career_progress(star: Dict[str, Any]) -> str:
        """按这张卡（微博）的日期计算生涯进度：先取整百分比，再四舍五入到十分比画 10 格"""
        total = (RETIRE_DATE - DEBUT_DATE).days
        try:
            card_date = date.fromisoformat(star.get("date", ""))
        except ValueError:
            card_date = DEBUT_DATE
        passed = min(max((card_date - DEBUT_DATE).days, 0), total)
        percent = passed * 100 // total      # 取整的百分比
        blocks = (percent + 5) // 10         # 四舍五入到十分比
        bar = "█" * blocks + "▓" * (10 - blocks)
        return f"{bar}（{percent}%）\n已出道{passed}天 / 剩余寿元{total - passed}天"

    # ---------- 数据加载 ----------

    @staticmethod
    def _make_star(post: Dict[str, Any], num: int) -> Dict[str, Any]:
        mblogid = post["mblogid"]
        # created_at 形如 "2024-09-30 19:57:57"，只保留日期
        date_str = str(post.get("created_at", "")).split(" ")[0]
        text = TOPIC_RE.sub("", str(post.get("text_raw", "")))
        # 去掉话题后开头可能残留空格/换行，末尾有微博自带的零宽空格
        text = text.strip(" \n\r\t\u3000\u200b")
        return {
            "id": f"{mblogid}-{num}",
            "gn": "",
            "sn": date_str,
            "date": date_str,
            "img": post["images"][num - 1],
            "type": TYPE_SOLO,
            "obj_index": post["obj_index"],
            "text": text,
            "link": WEIBO_POST_URL.format(mblogid),
        }

    def _load_star_data(self):
        """整理 json 数组：遍历所有对象，把所有图片（及其所属对象）收进同一个池子"""
        with open(self.star_data_file, "r", encoding="utf-8") as f:
            data = json.load(f)

        posts: Dict[str, Dict[str, Any]] = {}
        pool: List[Dict[str, Any]] = []
        for obj_index, item in enumerate(data):
            mblogid = str(item.get("mblogid") or "").strip()
            images = [u for u in (item.get("images") or []) if isinstance(u, str) and u]
            if not mblogid or not images:
                continue
            post = dict(item)
            post["mblogid"] = mblogid
            post["images"] = images
            post["obj_index"] = obj_index
            posts[mblogid] = post
            for n in range(1, len(images) + 1):
                pool.append(self._make_star(post, n))

        self._posts = posts
        self.star_data = pool

    def download_star_data(self) -> str:
        """兼容旧接口：不再联网下载，仅重新读取本地 json"""
        try:
            self._load_star_data()
            return f"已加载 {len(self.star_data)} 张图片"
        except Exception as e:
            return f"加载失败: {e}"
