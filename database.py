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
        SELECT id, wife_id, wife_name, sense, timestamp
        FROM {table}
        WHERE user_id = %s AND redeemed = 0
        ORDER BY sense DESC, wife_name ASC, id ASC
        """
        return self._execute_query(sql, (internal_user_id,))

    def redeem_records(self, internal_user_id: int, record_ids: Sequence[int], kind: str = "48") -> Tuple[int, Decimal]:
        """
        批量兑换卡牌：每张获得 情愫/10 金币。
        在一个事务内锁定并校验记录（必须属于该用户且未兑换），返回 (实际兑换张数, 获得金币)。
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
                f"SELECT id, sense FROM {table} "
                f"WHERE user_id = %s AND redeemed = 0 AND id IN ({marks}) FOR UPDATE",
                (internal_user_id, *ids),
            )
            rows = cursor.fetchall()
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
        except Exception as e:
            try:
                cursor.execute("ROLLBACK")
            except Exception:
                pass
            raise RuntimeError(f"【MySQL 兑换异常】{e}")
        finally:
            cursor.close()
            conn.close()
