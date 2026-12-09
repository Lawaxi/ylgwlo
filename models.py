from dataclasses import dataclass
from typing import List, Dict, Any
from datetime import datetime

@dataclass
class WifeRecord:
    """单个老婆记录"""
    user_id: int
    group_id: int
    wife_id: str
    wife_name: str
    sense: int  # 情愫值
    is_wish: bool  # 是否是许愿得到
    timestamp: int
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'user_id': self.user_id,
            'group_id': self.group_id,
            'wife_id': self.wife_id,
            'wife_name': self.wife_name,
            'sense': self.sense,
            'is_wish': self.is_wish,
            'timestamp': self.timestamp
        }

@dataclass
class Wife:
    """老婆信息"""
    name: str
    sense: int  # 最高情愫值
    count: int  # 被抽中次数
    
    def __lt__(self, other):
        """用于排序，先按次数，再按情愫值"""
        if self.count != other.count:
            return self.count > other.count
        return self.sense > other.sense

class UserWifeReport:
    """用户的老婆统计报告"""
    
    def __init__(self, records: List[WifeRecord], bring_threshold: int = 80):
        self.records = records
        self.total = len(records)
        self.bring_threshold = bring_threshold  # 💡 保存配置的阈值
        self.wives: List[Wife] = self._analyze_wives()
        self.wives_sort_by_sense: List[Wife] = self._analyze_wives_by_sense()
        self.total_bring = sum(1 for r in records if r.sense >= self.bring_threshold)
    
    def _analyze_wives(self) -> List[Wife]:
        """分析老婆信息（按次数排序）"""
        wife_dict: Dict[str, Dict[str, Any]] = {}
        
        for record in self.records:
            key = str(record.wife_id)
            if key not in wife_dict:
                wife_dict[key] = {'name': record.wife_name, 'count': 0, 'sense': 0}
            wife_dict[key]['count'] += 1
            wife_dict[key]['sense'] = max(wife_dict[key]['sense'], record.sense)
        
        wives = [Wife(name=v['name'], sense=v['sense'], count=v['count']) 
                for k, v in wife_dict.items()]
        wives.sort(key=lambda x: (x.count, x.sense), reverse=True)
        return wives
    
    def _analyze_wives_by_sense(self) -> List[Wife]:
        """分析老婆信息（按情愫值排序）"""
        wife_dict: Dict[str, Dict[str, Any]] = {}
        
        for record in self.records:
            key = str(record.wife_id)
            if key not in wife_dict:
                wife_dict[key] = {'name': record.wife_name, 'count': 0, 'sense': 0}
            wife_dict[key]['count'] += 1
            wife_dict[key]['sense'] = max(wife_dict[key]['sense'], record.sense)
        
        wives = [Wife(name=v['name'], sense=v['sense'], count=v['count']) 
                for k, v in wife_dict.items()]
        wives.sort(key=lambda x: (x.sense, x.count), reverse=True)
        return wives
    
    def get_total(self) -> int:
        return self.total
    
    def get_total_bring(self) -> int:
        return self.total_bring
    
    def get_wives(self) -> List[Wife]:
        return self.wives
    
    def get_wives_sort_by_sense(self) -> List[Wife]:
        return self.wives_sort_by_sense

class UserMaxSenseReport:
    """用户的情愫王统计报告"""
    
    def __init__(self, records: List[WifeRecord]):
        self.records = records
        self.wives: List[Wife] = self._analyze_wives()
        self.total = len(self.wives)
    
    def _analyze_wives(self) -> List[Wife]:
        """分析情愫王老婆"""
        wife_dict: Dict[str, Dict[str, Any]] = {}
        
        for record in self.records:
            key = str(record.wife_id)
            if key not in wife_dict:
                wife_dict[key] = {'name': record.wife_name, 'sense': 0}
            wife_dict[key]['sense'] = max(wife_dict[key]['sense'], record.sense)
        
        wives = [Wife(name=v['name'], sense=v['sense'], count=1) 
                for k, v in wife_dict.items()]
        wives.sort(key=lambda x: x.sense, reverse=True)
        return wives
    
    def get_total(self) -> int:
        return self.total
    
    def get_wives(self) -> List[Wife]:
        return self.wives
