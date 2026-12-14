import json
from pathlib import Path
import requests
from datetime import datetime
import time
from astrbot.api import logger

class Config:

    def __init__(self, cfg):
        self.cfg = cfg
        self.star_data_file = "star_data.json"
        self.star_data = []
        self._load_star_data()
        
    def get_lottery_commands(self):
        return [cmd.strip() for cmd in self.cfg.get("lottery", "").split(",")]

    def get_data_commands(self):
        return [cmd.strip() for cmd in self.cfg.get("data", "").split(",")]

    def get_wish_commands(self):
        return [cmd.strip() for cmd in self.cfg.get("wish", "").split(",")]

    def get_rank_commands(self):
        return [cmd.strip() for cmd in self.cfg.get("rank", "").split(",")]

    def get_redeem_commands(self):
        return [cmd.strip() for cmd in str(self.cfg.get("redeem", "兑换")).split(",") if cmd.strip()]

    def get_star_data(self):
        return self.star_data
    
    def get_bring_threshold(self):
        return self.cfg.get("bring_threshold", 80)

    def _load_star_data(self):
        if Path(self.star_data_file).exists():
            with open(self.star_data_file, 'r', encoding='utf-8') as f:
                self.star_data = json.load(f)
        else:
            self.download_star_data()


    def _fetch_remote_members(self) -> list:
        """从接口获取最新成员列表（转换为本地 star_data 的格式），失败时抛出异常"""
        api_url = "https://h5.48.cn/resource/json/allmembers_0.jsonp"

        headers = {
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://www.snh48.com/",
        }

        params = {
            "callback": "get_members_success",
            "_": int(time.time() * 1000),
        }

        response = requests.get(
            api_url,
            headers=headers,
            params=params,
            timeout=10
        )
        response.raise_for_status()

        text = response.text.strip()
        json_str = text[text.find("(") + 1:text.rfind(")")]
        data = json.loads(json_str)

        if not isinstance(data, dict) or "rows" not in data:
            raise ValueError(f"接口返回格式异常: {text[:200]}")

        return [
            {
                "s": m.get("sname", ""),
                "sid": m.get("sid", ""),
                "n": m.get("nickname", ""),
                "g": m.get("gname", ""),
                "t": m.get("tname", ""),
                "p": m.get("pname", ""),
                "i": m.get("pocket_id", "0"),
                "birthday": m.get("birth_day", ""),
            }
            for m in data["rows"]
        ]

    @staticmethod
    def _member_key(m: dict) -> str:
        sid = str(m.get("sid", "") or "").strip()
        return sid if sid else f"{m.get('s', '')}|{m.get('p', '')}"

    def sync_star_data(self) -> list:
        """重新获取成员数据并与本地对比：只增不减，本地没有的追加到 star_data.json 末尾。
        返回新增成员的姓名列表；获取失败或没有新增时返回空列表。"""
        try:
            remote = self._fetch_remote_members()
        except Exception as e:
            logger.error(f"【成员同步】获取失败: {e}")
            return []

        known = {self._member_key(m) for m in self.star_data}
        added = []
        for m in remote:
            key = self._member_key(m)
            if key in known:
                continue
            known.add(key)
            added.append(m)

        if not added:
            logger.info("【成员同步】没有新增成员")
            return []

        try:
            with open(self.star_data_file, "w", encoding="utf-8") as f:
                json.dump(self.star_data + added, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error(f"【成员同步】写入 {self.star_data_file} 失败: {e}")
            return []

        self.star_data.extend(added)
        names = [str(m.get("s", "")).strip() or str(m.get("sid", "")) for m in added]
        logger.info(f"【成员同步】新增 {len(added)} 人: {','.join(names)}")
        return names

    def download_star_data(self) -> str:
        try:
            remote_members = self._fetch_remote_members()

            initial_members = [
                {"s": "鞠婧祎", "sid": "10027", "n": "小鞠", "g": "明星殿堂", "t": "", "p": "SNH48 二期生", "i": "0", "birthday": "06.18"},
                {"s": "李艺彤", "sid": "10031", "n": "发卡", "g": "明星殿堂", "t": "", "p": "SNH48 二期生", "i": "0", "birthday": "12.23"},
                {"s": "李慧", "sid": "10248", "n": "李晴天、兔牙", "g": "SNH", "t": "SII", "p": "SHY48 一期生", "i": "0", "birthday": "11.08"},
                {"s": "邵雪聪", "sid": "10086", "n": "Coco", "g": "SNH", "t": "SII", "p": "SNH48 四期生", "i": "6737", "birthday": "08.28"},
                {"s": "苏杉杉", "sid": "10239", "n": "Air、33", "g": "SNH", "t": "NII", "p": "SNH48 六期生", "i": "327597", "birthday": "03.23"},
                {"s": "颜沁", "sid": "10205", "n": "沁沁、懒懒", "g": "SNH", "t": "NII", "p": "SNH48 十一期生", "i": "881190", "birthday": "11.23"},
                {"s": "孙晓艳", "sid": "10280", "n": "小眼、小幸运", "g": "SNH", "t": "HII", "p": "BEJ48 二期生", "i": "0", "birthday": "11.29"},
                {"s": "陆叶卉", "sid": "10254", "n": "叶子", "g": "SNH", "t": "SII", "p": "SNH48 十四期生", "i": "0", "birthday": "07.14"},
                {"s": "王秋茹", "sid": "10216", "n": "秋茹", "g": "SNH", "t": "SII", "p": "SHY48 四期生", "i": "874512", "birthday": "10.02"},
                {"s": "赵嘉敏", "sid": "10018", "n": "savoki", "g": "SNH", "t": "SII", "p": "SNH48 一期生", "i": "0", "birthday": "07.22"},
                {"s": "王诗蒙", "sid": "10208", "n": "懵懵", "g": "SNH", "t": "NII", "p": "SHY48 一期生", "i": "459989", "birthday": "11.01"},
                {"s": "赵佳蕊", "sid": "10209", "n": "蕊妹", "g": "SNH", "t": "NII", "p": "SHY48 一期生", "i": "460005", "birthday": "11.19"},
                {"s": "张怡", "sid": "10141", "n": "栗子", "g": "SNH", "t": "NII", "p": "SNH48 五期生", "i": "63582", "birthday": "06.22"},
                {"s": "沈梦瑶", "sid": "10104", "n": "神喵、瑶瑶", "g": "SNH", "t": "HII", "p": "SNH48 五期生", "i": "49005", "birthday": "08.14"},
                {"s": "林忆宁", "sid": "10148", "n": "一零", "g": "SNH", "t": "X", "p": "SNH48 六期生", "i": "0", "birthday": "07.17"},
                {"s": "杨韫玉", "sid": "10095", "n": "丸子", "g": "SNH", "t": "X", "p": "SNH48 四期生", "i": "0", "birthday": "09.15"},
                {"s": "孙晓艳", "sid": "20062", "n": "小眼、小幸运", "g": "BEJ", "t": "E", "p": "BEJ48 二期生", "i": "528329", "birthday": "11.29"},
                {"s": "兰雅心", "sid": "30166", "n": "星星、前星", "g": "GNZ", "t": "G预备生", "p": "CGT48 二期生", "i": "0", "birthday": "08.13"},
                {"s": "杜秋霖", "sid": "30040", "n": "蚯蚓、阿喵", "g": "GNZ", "t": "Z", "p": "GNZ48 一期生", "i": "0", "birthday": "08.24"},
                {"s": "惠煜轩", "sid": "30129", "n": "小惠", "g": "GNZ", "t": "G预备生", "p": "GNZ48 十一期生", "i": "0", "birthday": "12.08"},
                {"s": "陶慧", "sid": "30158", "n": "狒狒", "g": "GNZ", "t": "G预备生", "p": "GNZ48 十四期生", "i": "0", "birthday": "03.22"},
                {"s": "钟洁玟", "sid": "60015", "n": "钟钟", "g": "CGT", "t": "CII", "p": "GNZ48 十三期生", "i": "0", "birthday": "06.05"},
            ]
    
            star_data = initial_members + remote_members
    
            with open(self.star_data_file, "w", encoding="utf-8") as f:
                json.dump(star_data, f, ensure_ascii=False, indent=2)
    
            self.star_data.clear()
            self.star_data.extend(star_data)
    
            return f"已更新 {len(self.star_data)} 人"
    
        except Exception as e:
            return f"获取失败: {e}"
