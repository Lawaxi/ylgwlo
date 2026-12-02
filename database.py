"""数据库部分：与 ylgwlo 插件（48 / 地偶）共用同一个 MySQL 库，只包含兑换功能用到的读写。

不负责建库建表（由 ylgwlo 插件负责）；只在启动时幂等地补齐兑换需要的字段：
  users.entries            抽奖次数
  users.coins              金币，改为 DECIMAL(12,1) 支持一位小数
  lottery_records.redeemed / idol_lottery_records.redeemed 卡牌是否已兑换
"""
import pymysql
from decimal import Decimal
from dbutils.pooled_db import PooledDB
from typing import Any, Dict, List, Optional, Sequence, Tuple

from astrbot.api import logger

# 两种卡牌来源：48（原 lottery_records）与 地偶（idol_lottery_records），共用 users 表
RECORD_TABLES = {
    "48": "lottery_records",
    "idol": "idol_lottery_records",
}


# 卡牌锁定状态（两张记录表的 locked 列，整数）：
#   0 未上锁   1 用户上锁（用户可再点击解锁；仅「一键选中」时不会被选中，手动选中仍可兑换）
#   2 系统指定的不可兑换卡牌（用户无权修改，后端也不允许兑换）
LOCK_NONE, LOCK_USER, LOCK_SYSTEM = 0, 1, 2


class RedeemBlocked(Exception):
    """所选卡牌中包含系统锁定（locked = 2）的卡牌，不允许兑换"""


class Database:
    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.pool = self._create_pool()
        self._ensure_schema()

    def _create_pool(self) -> Optional[PooledDB]:
        try:
            return PooledDB(
                creator=pymysql,
                maxconnections=5,
                mincached=1,
                maxcached=3,
                maxshared=0,
                blocking=True,
                maxusage=None,
                setsession=[],
                ping=0,
                host=self.config['host'],
                port=int(self.config['port']),
                user=self.config['user'],
                password=self.config['password'],
                database=self.config['database'],
                autocommit=True,
                charset='utf8mb4',
            )
        except Exception as e:
            logger.error(f"【兑换】创建数据库连接池失败: {e}")
            return None

    def _execute_query(self, query: str, args: tuple = ()) -> List[Dict[str, Any]]:
        if not self.pool:
            raise RuntimeError("【错误】数据库连接池未初始化，请检查数据库服务是否开启或配置是否正确！")
        conn = self.pool.connection()
        cursor = conn.cursor(pymysql.cursors.DictCursor)
        try:
            cursor.execute(query, args)
            return cursor.fetchall()
        except Exception as e:
            raise RuntimeError(f"【MySQL 查询异常】语句: {query} 错误信息: {e}")
        finally:
            cursor.close()
            conn.close()

    def _execute_update(self, query: str, args: tuple = ()) -> int:
        if not self.pool:
            raise RuntimeError("【错误】数据库连接池未初始化，请检查数据库服务是否开启或配置是否正确！")
        conn = self.pool.connection()
        cursor = conn.cursor()
        try:
            affected = cursor.execute(query, args)
            conn.commit()
            return affected
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            raise RuntimeError(f"【MySQL 更新异常】语句: {query} 错误信息: {e}")
        finally:
            cursor.close()
            conn.close()

    # ---------------- 表结构补齐 ----------------

    def _column_type(self, table: str, column: str) -> Optional[str]:
        res = self._execute_query(
            "SELECT DATA_TYPE AS dt FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s",
            (table, column),
        )
        return str(res[0]['dt']).lower() if res else None

    def _table_exists(self, table: str) -> bool:
        res = self._execute_query(
            "SELECT 1 AS x FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
            (table,),
        )
        return bool(res)

    def _ensure_schema(self):
        try:
            if not self._table_exists('users'):
                logger.warning("【兑换】数据库中没有 users 表，请先启动 ylgwlo 插件建表后重载本插件")
                return
            if self._column_type('users', 'entries') is None:
                self._execute_update("ALTER TABLE users ADD COLUMN entries INT NOT NULL DEFAULT 0")
            coins_type = self._column_type('users', 'coins')
            if coins_type is not None and coins_type != 'decimal':
                self._execute_update("ALTER TABLE users MODIFY COLUMN coins DECIMAL(12,1) NOT NULL DEFAULT 0")
            for kind, table in RECORD_TABLES.items():
                if not self._table_exists(table):
                    logger.warning(f"【兑换】数据库中没有 {table} 表（{kind} 卡牌），该部分将无法使用")
                    continue
                if self._column_type(table, 'redeemed') is None:
                    self._execute_update(f"ALTER TABLE {table} ADD COLUMN redeemed TINYINT(1) NOT NULL DEFAULT 0")
                if self._column_type(table, 'locked') is None:
                    self._execute_update(f"ALTER TABLE {table} ADD COLUMN locked TINYINT NOT NULL DEFAULT 0")
        except Exception as e:
            logger.error(f"【兑换】检查/补齐表结构失败: {e}")

    @staticmethod
    def _table(kind: str) -> str:
        """kind -> 表名（白名单，避免拼接 SQL 时注入）"""
        if kind not in RECORD_TABLES:
            raise ValueError(f"未知的卡牌类型: {kind}")
        return RECORD_TABLES[kind]

    # ---------------- 账号 ----------------

    def get_accounts_by_qq(self, qq: str) -> List[Dict[str, Any]]:
        """某个 QQ 号在系统中的所有账号（每个账号对应一个群）"""
        return self._execute_query(
            "SELECT id, group_id, qq FROM users WHERE qq = %s ORDER BY id", (str(qq),)
        )

    def get_user(self, internal_user_id: int) -> Optional[Dict[str, Any]]:
        res = self._execute_query(
            "SELECT id, group_id, qq, coins, entries FROM users WHERE id = %s", (internal_user_id,)
        )
        return res[0] if res else None

    # ---------------- 抽奖次数 ----------------

    def exchange_entry(self, internal_user_id: int, cost: int) -> bool:
        """原子地用 cost 金币兑换 1 次抽奖次数，金币不足返回 False"""
        sql = "UPDATE users SET coins = coins - %s, entries = entries + 1 WHERE id = %s AND coins >= %s"
        return self._execute_update(sql, (cost, internal_user_id, cost)) > 0

    # ---------------- 卡牌 ----------------

    def get_unredeemed_cards(self, internal_user_id: int, kind: str = "48") -> List[Dict[str, Any]]:
        """用户尚未兑换的卡牌（每条抽奖记录一张），kind: "48" / "idol" """
        table = self._table(kind)
        sql = f"""
        SELECT id, wife_id, wife_name, sense, timestamp, locked
        FROM {table}
        WHERE user_id = %s AND redeemed = 0
        ORDER BY sense DESC, wife_name ASC, id ASC
        """
        return self._execute_query(sql, (internal_user_id,))

    def set_lock(self, internal_user_id: int, record_id: int, lock: bool, kind: str = "48") -> str:
        """
        用户给自己的卡牌上锁(1)/解锁(0)。locked = 2 为系统锁定，用户无权修改。
        返回: "ok" 成功 / "system" 系统锁定不可改 / "notfound" 记录不存在或已兑换
        """
        table = self._table(kind)
        affected = self._execute_update(
            f"UPDATE {table} SET locked = %s "
            f"WHERE id = %s AND user_id = %s AND redeemed = 0 AND locked IN (0, 1)",
            (LOCK_USER if lock else LOCK_NONE, int(record_id), internal_user_id),
        )
        if affected > 0:
            return "ok"
        rows = self._execute_query(
            f"SELECT locked FROM {table} WHERE id = %s AND user_id = %s AND redeemed = 0",
            (int(record_id), internal_user_id),
        )
        if not rows:
            return "notfound"
        return "system" if int(rows[0]["locked"]) == LOCK_SYSTEM else "ok"  # 否则：本来就是目标状态

    def redeem_records(self, internal_user_id: int, record_ids: Sequence[int], kind: str = "48") -> Tuple[int, Decimal]:
        """
        批量兑换卡牌：每张获得 情愫/10 金币。
        在一个事务内锁定并校验记录（必须属于该用户且未兑换），返回 (实际兑换张数, 获得金币)。
        locked 为 0 或 1 的允许兑换；所选中含 locked = 2（系统锁定）的卡牌时整单拒绝，抛出 RedeemBlocked。
        """
        table = self._table(kind)
        ids = sorted({int(i) for i in record_ids})
        if not ids:
            return 0, Decimal(0)
        if not self.pool:
            raise RuntimeError("【错误】数据库连接池未初始化，请检查数据库服务是否开启或配置是否正确！")
        marks = ",".join(["%s"] * len(ids))
        conn = self.pool.connection()
        cursor = conn.cursor(pymysql.cursors.DictCursor)
        try:
            cursor.execute("START TRANSACTION")
            cursor.execute(
                f"SELECT id, sense, locked FROM {table} "
                f"WHERE user_id = %s AND redeemed = 0 AND id IN ({marks}) FOR UPDATE",
                (internal_user_id, *ids),
            )
            rows = cursor.fetchall()
            if any(int(r['locked']) == LOCK_SYSTEM for r in rows):
                raise RedeemBlocked()
            if not rows:
                cursor.execute("ROLLBACK")
                return 0, Decimal(0)
            valid_ids = [int(r['id']) for r in rows]
            gained = Decimal(sum(int(r['sense']) for r in rows)) / 10
            vmarks = ",".join(["%s"] * len(valid_ids))
            cursor.execute(f"UPDATE {table} SET redeemed = 1 WHERE id IN ({vmarks})", tuple(valid_ids))
            cursor.execute("UPDATE users SET coins = coins + %s WHERE id = %s", (str(gained), internal_user_id))
            cursor.execute("COMMIT")
            return len(valid_ids), gained
        except RedeemBlocked:
            try:
                cursor.execute("ROLLBACK")
            except Exception:
                pass
            raise
        except Exception as e:
            try:
                cursor.execute("ROLLBACK")
            except Exception:
                pass
            raise RuntimeError(f"【MySQL 兑换异常】{e}")
        finally:
            cursor.close()
            conn.close()
