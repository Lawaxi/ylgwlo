import pymysql
import re
from dbutils.pooled_db import PooledDB
from typing import List, Dict, Any, Optional

DEFAULT_DATABASE_CONFIG = {
    'host': 'host.docker.internal',
    'port': 3306,
    'user': '',
    'password': '',
    'database': ''
}

class Database:
    """数据库操作类"""
    
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        if config is None:
            config = DEFAULT_DATABASE_CONFIG.copy()
        
        self.config = config
        name = config.get("cooldown_table", "lottery_cooldown")
        if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", name):
            raise ValueError("Invalid cooldown table name")
        self.cooldown_table = f"`{name}`"
        self.pool = self._create_pool()
        self._init_tables()
    
    def _create_pool(self) -> Optional[PooledDB]:
        """创建数据库连接池"""
        try:
            pool = PooledDB(
                creator=pymysql,
                maxconnections=5,
                mincached=2,
                maxcached=3,
                maxshared=0,
                blocking=True,
                maxusage=None,
                setsession=[],
                ping=0,
                host=self.config['host'],
                port=self.config['port'],
                user=self.config['user'],
                password=self.config['password'],
                database=self.config['database'],
                autocommit=True,
                charset='utf8mb4'
            )
            return pool
        except Exception as e:
            print(f"Error creating connection pool: {e}")
            return None

    def _execute_query(self, query: str, args: tuple = ()) -> List[Dict[str, Any]]:
        """执行查询语句"""
        if not self.pool:
            raise RuntimeError("【错误】数据库连接池未初始化，请检查数据库服务是否开启或配置是否正确！")
        conn = self.pool.connection()
        cursor = conn.cursor(pymysql.cursors.DictCursor)
        try:
            cursor.execute(query, args)
            result = cursor.fetchall()
            return result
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
            affected_rows = cursor.execute(query, args)
            conn.commit()  # 显式提交事务
            return affected_rows
        except Exception as e:
            try:
                conn.rollback()
            except:
                pass
            raise RuntimeError(f"【MySQL 更新异常】语句: {query} 错误信息: {e}")
        finally:
            cursor.close()
            conn.close()

    def _init_tables(self):
        """初始化表结构 - 增加自动创建数据库逻辑"""
        try:
            temp_conn = pymysql.connect(
                host=self.config['host'],
                port=int(self.config['port']),
                user=self.config['user'],
                password=self.config['password'],
                charset='utf8mb4'
            )
            with temp_conn.cursor() as t_cursor:
                t_cursor.execute(f"CREATE DATABASE IF NOT EXISTS `{self.config['database']}` CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci;")
            temp_conn.close()
        except Exception as db_e:
            print(f"【警告】尝试创建或检查数据库失败，可能权限不足: {db_e}")

        user_table = """
        CREATE TABLE IF NOT EXISTS users (
            id INT AUTO_INCREMENT PRIMARY KEY,
            group_id VARCHAR(64) NOT NULL,
            qq VARCHAR(64) NOT NULL,
            coins INT DEFAULT 0,
            city_range VARCHAR(255) NOT NULL DEFAULT '',
            entries INT NOT NULL DEFAULT 0,
            UNIQUE KEY group_qq (group_id, qq)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """
        
        record_table = """
        CREATE TABLE IF NOT EXISTS idol_lottery_records (
            id INT AUTO_INCREMENT PRIMARY KEY,
            user_id INT NOT NULL,
            group_id VARCHAR(64) NOT NULL,
            wife_id VARCHAR(100) NOT NULL,
            wife_name VARCHAR(128) NOT NULL,
            sense INT DEFAULT 0,
            is_wish TINYINT DEFAULT 0,
            timestamp BIGINT NOT NULL,
            redeemed TINYINT(1) NOT NULL DEFAULT 0,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """
        
        wish_table = """
        CREATE TABLE IF NOT EXISTS idol_wishes (
            id INT AUTO_INCREMENT PRIMARY KEY,
            group_id VARCHAR(64) NOT NULL,
            qq VARCHAR(64) NOT NULL,
            target VARCHAR(100) NOT NULL,
            remaining_tries INT DEFAULT 10,
            status TINYINT NOT NULL DEFAULT 0,
            last_record_id INT DEFAULT NULL,
            KEY group_qq_wish_history (group_id, qq, status)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """

        self._execute_update(user_table)
        # 兼容已存在的 users 表：补充 city_range 列
        if not self._execute_query("SHOW COLUMNS FROM users LIKE 'entries'"):
            self._execute_update(
                "ALTER TABLE users ADD COLUMN entries INT NOT NULL DEFAULT 0"
            )
        if not self._execute_query("SHOW COLUMNS FROM users LIKE 'city_range'"):
            self._execute_update(
                "ALTER TABLE users ADD COLUMN city_range VARCHAR(255) NOT NULL DEFAULT ''"
            )
        self._execute_update(record_table)
        # 兼容已存在的抽奖记录表：补充 redeemed 列
        if not self._execute_query("SHOW COLUMNS FROM idol_lottery_records LIKE 'redeemed'"):
            self._execute_update(
                "ALTER TABLE idol_lottery_records ADD COLUMN redeemed TINYINT(1) NOT NULL DEFAULT 0"
            )
        self._execute_update(wish_table)
        for column, definition in (("status", "TINYINT NOT NULL DEFAULT 0"), ("last_record_id", "INT DEFAULT NULL")):
            if not self._execute_query("SHOW COLUMNS FROM idol_wishes LIKE %s", (column,)):
                self._execute_update(f"ALTER TABLE idol_wishes ADD COLUMN {column} {definition}")
        if self._execute_query("SHOW INDEX FROM idol_wishes WHERE Key_name = 'group_qq_wish'"):
            self._execute_update("ALTER TABLE idol_wishes DROP INDEX group_qq_wish, ADD INDEX group_qq_wish_history (group_id, qq, status)")
        self._execute_update(f"""CREATE TABLE IF NOT EXISTS {self.cooldown_table} (
            user_id INT PRIMARY KEY, last_time BIGINT NOT NULL DEFAULT 0,
            first_used TINYINT NOT NULL DEFAULT 0
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
        print("【成功】所有数据库表结构检查/初始化顺利完成！")

    def get_user_id_by_numbers(self, group_id: str, qq: str) -> int:
        group_id_str = str(group_id)
        qq_str = str(qq)
        
        sql = "SELECT id FROM users WHERE group_id = %s AND qq = %s"
        res = self._execute_query(sql, (group_id_str, qq_str))
        if res:
            return int(res[0]['id'])
        
        insert_sql = "INSERT INTO users (group_id, qq, coins) VALUES (%s, %s, 0)"
        self._execute_update(insert_sql, (group_id_str, qq_str))
        
        res = self._execute_query(sql, (group_id_str, qq_str))
        if res:
            return int(res[0]['id'])
            
        return 0

    def get_entries(self, internal_user_id: int) -> int:
        res = self._execute_query("SELECT entries FROM users WHERE id = %s", (internal_user_id,))
        return int(res[0]['entries']) if res else 0

    def consume_entry(self, internal_user_id: int) -> bool:
        sql = "UPDATE users SET entries = entries - 1 WHERE id = %s AND entries > 0"
        return self._execute_update(sql, (internal_user_id,)) > 0

    def get_city_range(self, internal_user_id: int) -> str:
        """获取用户设置的抽取城市范围，未设置返回空字符串"""
        res = self._execute_query(
            "SELECT city_range FROM users WHERE id = %s", (internal_user_id,)
        )
        return (res[0].get('city_range') or "") if res else ""

    def set_city_range(self, internal_user_id: int, city_range: str) -> bool:
        return self._execute_update(
            "UPDATE users SET city_range = %s WHERE id = %s", (city_range, internal_user_id)
        ) >= 0

    def add_coins(self, internal_user_id: int, amount: int, reason_type: int = 0, desc: str = "") -> bool:
        """为用户增减积分"""
        sql = "UPDATE users SET coins = coins + %s WHERE id = %s"
        return self._execute_update(sql, (amount, internal_user_id)) > 0

    def get_coins(self, internal_user_id: int) -> int:
        """获取用户积分"""
        sql = "SELECT coins FROM users WHERE id = %s"
        res = self._execute_query(sql, (internal_user_id,))
        return res[0]['coins'] if res else 0

    def get_user_records(self, internal_user_id: int) -> List[Dict[str, Any]]:
        """获取特定用户的抽奖历史记录"""
        sql = "SELECT * FROM idol_lottery_records WHERE user_id = %s ORDER BY timestamp DESC"
        return self._execute_query(sql, (internal_user_id,))

    def get_group_rank(self, group_id: str, bring_threshold: int = 80) -> List[Dict[str, Any]]:
        """获取群内带走总数排行（只筛选情愫大于等于阈值的记录）"""
        sql = """
        SELECT r.user_id, u.qq, COUNT(*) as count 
        FROM idol_lottery_records r
        JOIN users u ON r.user_id = u.id
        WHERE r.group_id = %s AND r.sense >= %s
        GROUP BY r.user_id, u.qq
        ORDER BY count DESC, MAX(r.timestamp) ASC
        """
        return self._execute_query(sql, (str(group_id), bring_threshold))
    
    def get_member_leaderboard(self, group_id: str, wife_id: str) -> List[Dict[str, Any]]:
        """某个成员在指定群的情愫排行榜：每个用户取最高情愫，附带抽到次数"""
        sql = """
        SELECT u.qq, MAX(r.sense) AS max_sense, COUNT(*) AS cnt
        FROM idol_lottery_records r
        JOIN users u ON r.user_id = u.id
        WHERE r.group_id = %s AND r.wife_id = %s
        GROUP BY u.id, u.qq
        ORDER BY max_sense DESC, cnt DESC, MIN(r.timestamp) ASC
        """
        return self._execute_query(sql, (str(group_id), str(wife_id)))

    def append_lottery_record(
        self,
        group_id: str,
        internal_user_id: int,
        wife_id: str,
        wife_name: str,
        sense: int,
        is_wish: bool = False
    ) -> int:
        """添加抽奖记录，参数顺序与 Handler 一致"""
        import time
    
        sql = """
        INSERT INTO idol_lottery_records
        (user_id, group_id, wife_id, wife_name, sense, is_wish, timestamp)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """
        return self._insert_id(sql, (
            internal_user_id,
            str(group_id),
            str(wife_id),
            wife_name,
            sense,
            1 if is_wish else 0,
            int(time.time())
        ))
    
    
    def get_max_sense_record(
        self,
        wife_id: Any,
        group_id: str
    ) -> Optional[Dict[str, Any]]:
        """获取指定群内某成员的最高情愫记录"""
        sql = """
        SELECT r.*, u.qq
        FROM idol_lottery_records r
        JOIN users u ON r.user_id = u.id
        WHERE r.wife_id = %s AND r.group_id = %s
        ORDER BY r.sense DESC, r.timestamp ASC
        LIMIT 1
        """
        res = self._execute_query(sql, (str(wife_id), str(group_id)))
        return res[0] if res else None
    
    
    def get_all_records_by_user_id(
        self,
        internal_user_id: int
    ) -> List[Dict[str, Any]]:
        """获取用户未兑换的抽奖记录"""
        sql = """
        SELECT *
        FROM idol_lottery_records
        WHERE user_id = %s AND redeemed = 0
        ORDER BY timestamp DESC
        """
        return self._execute_query(sql, (internal_user_id,))
    
    
    def get_all_records_that_max_sense(
        self,
        internal_user_id: int,
        group_id: str
    ) -> List[Dict[str, Any]]:
        """获取用户在群内成为成员情愫王的所有记录，允许并列"""
        sql = """
        SELECT r.*
        FROM idol_lottery_records r
        WHERE r.user_id = %s
          AND r.group_id = %s
          AND r.sense = (
              SELECT MAX(r2.sense)
              FROM idol_lottery_records r2
              WHERE r2.group_id = r.group_id
                AND r2.wife_id = r.wife_id
          )
        ORDER BY r.sense DESC, r.timestamp ASC
        """
        return self._execute_query(sql, (internal_user_id, str(group_id)))
    
    
    def analyse_group_records(
        self,
        group_id: str,
        bring_threshold: int = 80
    ) -> List[Dict[str, Any]]:
        """统计群内成功带走老婆的用户排行"""
        sql = """
        SELECT
            r.user_id,
            u.qq,
            COUNT(*) AS count
        FROM idol_lottery_records r
        JOIN users u ON r.user_id = u.id
        WHERE r.group_id = %s
          AND r.sense >= %s
        GROUP BY r.user_id, u.qq
        ORDER BY count DESC, MAX(r.timestamp) ASC
        """
        return self._execute_query(sql, (str(group_id), bring_threshold))
    
    def _insert_id(self, sql, args):
        conn = self.pool.connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(sql, args)
                record_id = cursor.lastrowid
            conn.commit()
            return record_id
        finally:
            conn.close()

    def get_all_wishes(self):
        return self._execute_query("SELECT * FROM idol_wishes WHERE status = 0")

    def add_or_update_wish(self, group_id, qq, target, remaining_tries=10):
        args = (str(group_id), str(qq))
        if self._execute_query("SELECT id FROM idol_wishes WHERE group_id=%s AND qq=%s AND status=0", args):
            return self._execute_update("UPDATE idol_wishes SET target=%s, remaining_tries=%s WHERE group_id=%s AND qq=%s AND status=0", (target, remaining_tries, *args)) > 0
        return self._execute_update("INSERT INTO idol_wishes (group_id, qq, target, remaining_tries) VALUES (%s,%s,%s,%s)", (*args, target, remaining_tries)) > 0

    def update_wish_result(self, group_id, qq, remaining_tries, status, record_id):
        return self._execute_update("UPDATE idol_wishes SET remaining_tries=%s, status=%s, last_record_id=%s WHERE group_id=%s AND qq=%s AND status=0", (remaining_tries, status, record_id, str(group_id), str(qq))) > 0

    def remove_wish(self, group_id, qq):
        # Compatibility with older handlers; use update_wish_result for exact outcome.
        return self._execute_update("UPDATE idol_wishes SET status=1 WHERE group_id=%s AND qq=%s AND status=0", (str(group_id), str(qq))) > 0

    def claim_draw(self, user_id, now, reset_at, cooldown=7200):
        # Row lock serializes draws across both plugins sharing this table.
        conn = self.pool.connection()
        try:
            conn.begin()
            with conn.cursor(pymysql.cursors.DictCursor) as cursor:
                cursor.execute(f"INSERT IGNORE INTO {self.cooldown_table} (user_id) VALUES (%s)", (user_id,))
                cursor.execute(f"SELECT last_time, first_used, last_time < %s AS expired FROM {self.cooldown_table} WHERE user_id=%s FOR UPDATE", (reset_at, user_id))
                row = cursor.fetchone()
                last = row['last_time']
                if row['expired'] or not row['first_used'] or now-last >= cooldown:
                    used = 0 if row['expired'] else 1
                    cursor.execute(f"UPDATE {self.cooldown_table} SET last_time=%s, first_used=%s WHERE user_id=%s", (now, used, user_id))
                    result = (True, now if used else 0)
                else:
                    result = (False, last)
            conn.commit()
            return result
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def reset_draw(self, user_id):
        self._execute_update(f"DELETE FROM {self.cooldown_table} WHERE user_id=%s", (user_id,))

    def close(self):
        """关闭数据库连接池"""
        if self.pool:
            try:
                self.pool.close()
            except:
                pass