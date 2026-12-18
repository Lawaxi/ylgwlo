"""数据库部分：与 ylgwlo 插件（48 / 地偶）共用同一个 MySQL 库，只包含兑换功能用到的读写。

不负责建库建表（由 ylgwlo 插件负责）；只在启动时幂等地补齐兑换需要的字段：
  users.entries            抽奖次数
  users.coins              金币，改为 DECIMAL(12,1) 支持一位小数
  lottery_records.redeemed / idol_lottery_records.redeemed 卡牌是否已兑换（上架中、回应求购中的卡也记为 1）
  lottery_records.from_market / idol_lottery_records.from_market 此卡是否是市场交易所得
  redeem_game_sessions / redeem_game_rounds  游戏当前局与结算流水
  market_orders            市场交易记录表（出售 / 求购 / 回应求购，无论是否完成）
"""
import time
import pymysql
from contextlib import contextmanager
from decimal import ROUND_DOWN, Decimal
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


# ---------------- 市场 ----------------
# card_type：0 = 48，1 = 地偶（市场表里用整数；代码里的 kind 仍是 "48" / "idol"）
CARD_TYPES = {"48": 0, "idol": 1}
KIND_OF_TYPE = {0: "48", 1: "idol"}

# market_orders.status
(ST_SELL_OPEN, ST_SELL_DONE, ST_SELL_CANCEL,          # 0 出售中 1 出售已完成 2 出售已取消
 ST_REQ_OPEN, ST_REQ_DONE, ST_REQ_CANCEL,             # 3 求购中 4 求购已完成 5 求购已取消
 ST_RESP_OPEN, ST_RESP_DONE, ST_RESP_REJECTED,        # 6 响应求购中 7 响应求购已完成 8 响应求购已被拒绝
 ST_RESP_CANCEL) = range(10)                          # 9 响应求购已取消


class MarketError(Exception):
    """市场操作中的业务错误（消息可直接展示给用户）"""


class RedeemBlocked(Exception):
    """所选卡牌中包含系统锁定（locked = 2）的卡牌，不允许兑换"""


MARKET_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS market_orders (
    id INT AUTO_INCREMENT PRIMARY KEY,
    status TINYINT NOT NULL,
    user_id INT NOT NULL,
    group_id VARCHAR(64) NOT NULL,
    card_type TINYINT NOT NULL,
    wife_id VARCHAR(100) NOT NULL,
    sense INT NULL DEFAULT NULL,
    card_record_id INT NULL DEFAULT NULL,
    request_id INT NULL DEFAULT NULL,
    responder_id INT NULL DEFAULT NULL,
    timestamp BIGINT NOT NULL,
    price DECIMAL(12,1) NOT NULL,
    KEY idx_group_status (group_id, status),
    KEY idx_request (request_id),
    KEY idx_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""


UP_HISTORY_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS up_history (
    day DATE NOT NULL,
    group_id VARCHAR(64) NOT NULL,
    wife_id VARCHAR(100) NOT NULL,
    PRIMARY KEY (day, group_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""


GAME_PORTRAITS_SQL = """
CREATE TABLE IF NOT EXISTS redeem_game_portraits (
    photo_key CHAR(64) CHARACTER SET ascii PRIMARY KEY,
    jpeg MEDIUMBLOB NOT NULL
) ENGINE=InnoDB
"""

GAME_SESSIONS_SQL = """
CREATE TABLE IF NOT EXISTS redeem_game_sessions (
    user_id BIGINT NOT NULL,
    game_key VARCHAR(32) NOT NULL,
    round_key CHAR(32) NOT NULL,
    stake INT NOT NULL DEFAULT 0,
    state_json TEXT NOT NULL,
    PRIMARY KEY (user_id, game_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

GAME_ROUNDS_SQL = """
CREATE TABLE IF NOT EXISTS redeem_game_rounds (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    user_id BIGINT NOT NULL,
    game_key VARCHAR(32) NOT NULL,
    round_key CHAR(32) NOT NULL,
    bet DECIMAL(12,1) NOT NULL,
    net DECIMAL(12,1) NOT NULL,
    balance DECIMAL(12,1) NOT NULL,
    result_json TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_game_round (user_id, game_key, round_key),
    KEY idx_game_history (user_id, game_key, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""


class Database:
    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.tax_rate = self._parse_tax(config.get("tax_rate", 4))   # 出售 / 回应求购成交时收取的税率（百分数）
        self.tables_present = {k: True for k in RECORD_TABLES}
        self.pool = self._create_pool()
        self._ensure_schema()
        self.games_ready = False
        try:
            self._execute_update(GAME_PORTRAITS_SQL)
            self._execute_update(GAME_SESSIONS_SQL)
            self._execute_update(GAME_ROUNDS_SQL)
            self.games_ready = True
        except Exception as e:
            logger.error(f"【游戏】建表失败，游戏暂不可用：{e}")

    @staticmethod
    def _parse_tax(value) -> Decimal:
        try:
            rate = Decimal(str(value))
        except Exception:
            return Decimal(4)
        return rate if Decimal(0) <= rate < Decimal(100) else Decimal(4)

    def net_price(self, price) -> Decimal:
        """税后价格 = 价格 × (1 - 税率)，向下取整到一位小数（前端按同样的规则显示）"""
        return (Decimal(str(price)) * (Decimal(100) - self.tax_rate) / Decimal(100)).quantize(
            Decimal("0.1"), rounding=ROUND_DOWN)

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
            self._execute_update(MARKET_TABLE_SQL)
            self._execute_update(UP_HISTORY_TABLE_SQL)
            self.tables_present = {}
            for kind, table in RECORD_TABLES.items():
                self.tables_present[kind] = self._table_exists(table)
                if not self.tables_present[kind]:
                    logger.warning(f"【兑换】数据库中没有 {table} 表（{kind} 卡牌），该部分将无法使用")
                    continue
                if self._column_type(table, 'from_market') is None:
                    self._execute_update(f"ALTER TABLE {table} ADD COLUMN from_market TINYINT(1) NOT NULL DEFAULT 0")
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

    def get_qqs(self, user_ids) -> Dict[int, str]:
        """账号 id -> QQ 号（市场里显示昵称时用）"""
        ids = sorted({int(i) for i in user_ids})
        if not ids:
            return {}
        marks = ",".join(["%s"] * len(ids))
        rows = self._execute_query(f"SELECT id, qq FROM users WHERE id IN ({marks})", tuple(ids))
        return {int(r["id"]): str(r["qq"]) for r in rows}

    def group_bring_counts(self, group_id: str, kind: str, threshold: int) -> List[Dict[str, Any]]:
        """
        本群「带走偶像」排名：以 users 表里本群的所有账号为列表（没有记录的也列出，数量为 0），
        数量 = 该账号未兑换（redeemed = 0）且情愫 >= threshold 的记录数，从大到小。
        """
        if not self.tables_present.get(kind):
            return self._execute_query(
                "SELECT id AS user_id, qq, 0 AS cnt FROM users WHERE group_id = %s ORDER BY id", (str(group_id),))
        table = self._table(kind)
        return self._execute_query(
            f"SELECT u.id AS user_id, u.qq, COALESCE(c.cnt, 0) AS cnt FROM users u "
            f"LEFT JOIN (SELECT user_id, COUNT(*) AS cnt FROM {table} WHERE redeemed = 0 AND sense >= %s GROUP BY user_id) c "
            f"ON c.user_id = u.id WHERE u.group_id = %s ORDER BY cnt DESC, u.id ASC",
            (int(threshold), str(group_id)))

    # ---------------- 历史 UP 池 ----------------

    def save_up_members(self, day, ups: Dict[str, str], overwrite: bool = True):
        """记录某天各群的 UP 成员（只记日期）；overwrite=False 时已有记录不覆盖"""
        sql = ("INSERT INTO up_history (day, group_id, wife_id) VALUES (%s, %s, %s) "
               "ON DUPLICATE KEY UPDATE wife_id = VALUES(wife_id)") if overwrite else \
              "INSERT IGNORE INTO up_history (day, group_id, wife_id) VALUES (%s, %s, %s)"
        for gid, sid in ups.items():
            self._execute_update(sql, (day.isoformat(), str(gid), str(sid)))

    def get_up_history(self, group_id: str, limit: int = 90) -> List[Dict[str, Any]]:
        """某个群最近的 UP 记录，从近到远"""
        return self._execute_query(
            "SELECT day, wife_id FROM up_history WHERE group_id = %s ORDER BY day DESC LIMIT %s",
            (str(group_id), int(limit)))

    def get_draw_times(self, group_id: str, wife_ids, since_ts: int) -> List[Dict[str, Any]]:
        """48：本群这些成员自 since_ts 起被抽到的所有记录时间（含已兑换，不含市场交易所得）"""
        ids = sorted({str(i) for i in wife_ids})
        if not ids or not self.tables_present.get("48"):
            return []
        marks = ",".join(["%s"] * len(ids))
        return self._execute_query(
            f"SELECT wife_id, timestamp FROM {RECORD_TABLES['48']} "
            f"WHERE group_id = %s AND from_market = 0 AND timestamp >= %s AND wife_id IN ({marks})",
            (str(group_id), int(since_ts), *ids))

    def get_member_ranking(self, group_id: str, kind: str, wife_id: str) -> List[Dict[str, Any]]:
        """
        某个成员在本群的情愫排行榜：本群所有账号名下该成员的全部未兑换（redeemed = 0）记录，
        一个人有几张就记几行（不只取最高），包括从市场购得的；情愫从高到低。
        """
        if not self.tables_present.get(kind):
            return []
        table = self._table(kind)
        return self._execute_query(
            f"SELECT r.id, r.sense, r.from_market, u.id AS user_id, u.qq FROM {table} r "
            f"JOIN users u ON u.id = r.user_id "
            f"WHERE u.group_id = %s AND r.wife_id = %s AND r.redeemed = 0 "
            f"ORDER BY r.sense DESC, r.timestamp ASC, r.id ASC",
            (str(group_id), str(wife_id)))

    def get_pending_for_requester(self, user_id: int) -> List[Dict[str, Any]]:
        """某用户自己的求购中，有「还没同意 / 拒绝」的回应的求购及回应条数（主页横幅用）"""
        return self._execute_query(
            "SELECT r.id, r.card_type, r.wife_id, COUNT(p.id) AS cnt FROM market_orders r "
            "JOIN market_orders p ON p.request_id = r.id AND p.status = %s "
            "WHERE r.user_id = %s AND r.status = %s GROUP BY r.id, r.card_type, r.wife_id ORDER BY r.id",
            (ST_RESP_OPEN, user_id, ST_REQ_OPEN))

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

    def save_portrait(self, key, data):
        self._execute_update("INSERT INTO redeem_game_portraits (photo_key,jpeg) VALUES (%s,%s) "
                             "ON DUPLICATE KEY UPDATE photo_key=photo_key", (key, data))

    def game_portrait(self, key):
        rows = self._execute_query("SELECT jpeg FROM redeem_game_portraits WHERE photo_key=%s", (key,))
        return rows[0]["jpeg"] if rows else None

    def active_games(self, user_id):
        rows = self._execute_query(
            "SELECT game_key FROM redeem_game_sessions WHERE user_id=%s AND stake>0", (user_id,))
        return {r["game_key"] for r in rows}

    @contextmanager
    def game_transaction(self, user_id: int):
        """使用 DBUtils 的 begin 标记事务，断线时不能自动重放其中的某条写入。"""
        if not self.pool or not self.games_ready:
            raise RuntimeError("游戏数据库未就绪")
        conn = self.pool.connection()
        try:
            conn.begin()
            with conn.cursor(pymysql.cursors.DictCursor) as cur:
                cur.execute("SELECT coins FROM users WHERE id=%s FOR UPDATE", (user_id,))
                yield cur, cur.fetchone()
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ====================== 市场 ======================
    #
    # market_orders 的字段含义：
    #   status          见上面的 ST_*
    #   user_id         这条记录的发起者（出售者 / 求购者 / 回应者）
    #   card_type       0=48 1=地偶；wife_id 为 48 或地偶自己的成员 id
    #   sense           出售、回应求购有值；求购为 NULL
    #   card_record_id  出售：出售者原记录 id；回应求购：回应者原记录 id；已完成的求购：求购者新得到的记录 id
    #   request_id      回应求购记录指向所回应的求购
    #   responder_id    已完成的出售=购买者；已完成的求购=被同意的回应者；回应求购=同意/拒绝它的求购者
    #   price           金币价格（出售价 / 求购价；回应求购记录的是所回应求购的价格）

    @contextmanager
    def _transaction(self):
        """事务：正常退出提交，抛出异常（包括 MarketError）回滚并继续抛出"""
        if not self.pool:
            raise RuntimeError("【错误】数据库连接池未初始化，请检查数据库服务是否开启或配置是否正确！")
        conn = self.pool.connection()
        cursor = conn.cursor(pymysql.cursors.DictCursor)
        try:
            cursor.execute("START TRANSACTION")
            yield cursor
            cursor.execute("COMMIT")
        except BaseException:
            try:
                cursor.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            cursor.close()
            conn.close()

    def _tbl(self, card_type: int) -> str:
        return self._table(KIND_OF_TYPE[int(card_type)])

    @staticmethod
    def _one(cur) -> Optional[Dict[str, Any]]:
        rows = cur.fetchall()
        return rows[0] if rows else None

    def _lock_order(self, cur, order_id: int) -> Optional[Dict[str, Any]]:
        cur.execute("SELECT * FROM market_orders WHERE id = %s FOR UPDATE", (int(order_id),))
        return self._one(cur)

    def _user_row(self, cur, user_id: int) -> Dict[str, Any]:
        cur.execute("SELECT id, group_id, coins FROM users WHERE id = %s", (user_id,))
        row = self._one(cur)
        if not row:
            raise MarketError("账号不存在")
        return row

    @staticmethod
    def _insert_order(cur, status, user_id, group_id, card_type, wife_id, sense, record_id, request_id, price) -> int:
        cur.execute(
            "INSERT INTO market_orders (status, user_id, group_id, card_type, wife_id, sense, card_record_id, "
            "request_id, timestamp, price) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (status, user_id, str(group_id), int(card_type), str(wife_id), sense, record_id, request_id,
             int(time.time()), str(price)),
        )
        return int(cur.lastrowid)

    def _restore_card(self, cur, order: Dict[str, Any]):
        """上架 / 回应求购时被占用（redeemed = 1）的原卡牌，取消或被拒绝时放回背包"""
        cur.execute(f"UPDATE {self._tbl(order['card_type'])} SET redeemed = 0 WHERE id = %s", (order["card_record_id"],))

    def _new_record(self, cur, card_type: int, user_id: int, group_id: str, src_record_id: int, sense: int, wife_id: str) -> int:
        """给买家 / 求购者新增一条卡牌记录：格式与正常抽卡相同，最后一列 from_market = 1"""
        table = self._tbl(card_type)
        cur.execute(f"SELECT wife_name FROM {table} WHERE id = %s", (src_record_id,))
        src = self._one(cur)
        cur.execute(
            f"INSERT INTO {table} (user_id, group_id, wife_id, wife_name, sense, is_wish, timestamp, from_market) "
            f"VALUES (%s, %s, %s, %s, %s, 0, %s, 1)",
            (user_id, str(group_id), str(wife_id), (src or {}).get("wife_name") or str(wife_id), int(sense), int(time.time())),
        )
        return int(cur.lastrowid)

    @staticmethod
    def _pay(cur, payer: int, payee: int, price, payee_amount=None):
        """付款人付 price；收款人收到 payee_amount（默认等于 price，差额即税）"""
        cur.execute("UPDATE users SET coins = coins - %s WHERE id = %s AND coins >= %s", (str(price), payer, str(price)))
        if cur.rowcount == 0:
            raise MarketError("金币不足")
        cur.execute("UPDATE users SET coins = coins + %s WHERE id = %s",
                    (str(price if payee_amount is None else payee_amount), payee))

    @staticmethod
    def _credit(cur, user_id: int, amount):
        cur.execute("UPDATE users SET coins = coins + %s WHERE id = %s", (str(amount), user_id))

    def _close_responses(self, cur, request_id: int, requester_id: int, skip_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """求购结束（完成 / 取消）时，其余仍在等待的回应一律视为被拒绝，并把回应者的卡放回背包。返回被拒绝的回应者（用于通知）"""
        cur.execute("SELECT * FROM market_orders WHERE request_id = %s AND status = %s FOR UPDATE", (request_id, ST_RESP_OPEN))
        closed = []
        for r in cur.fetchall():
            if skip_id is not None and int(r["id"]) == int(skip_id):
                continue
            self._restore_card(cur, r)
            cur.execute("UPDATE market_orders SET status = %s, responder_id = %s WHERE id = %s",
                        (ST_RESP_REJECTED, requester_id, r["id"]))
            closed.append({"user_id": int(r["user_id"]), "sense": int(r["sense"])})
        return closed

    # ---------- 出售 ----------

    def sell_card(self, user_id: int, kind: str, record_id: int, price) -> int:
        """上架：卡牌记为 redeemed = 1（不再显示在背包），新增一条「出售中」记录"""
        table = self._table(kind)
        with self._transaction() as cur:
            cur.execute(f"SELECT id, wife_id, sense, locked FROM {table} "
                        f"WHERE id = %s AND user_id = %s AND redeemed = 0 FOR UPDATE", (int(record_id), user_id))
            card = self._one(cur)
            if not card:
                raise MarketError("卡牌不存在、已兑换或已上架")
            if int(card["locked"]) == LOCK_SYSTEM:
                raise MarketError("系统锁定的卡牌不能上架")
            user = self._user_row(cur, user_id)
            cur.execute(f"UPDATE {table} SET redeemed = 1 WHERE id = %s", (card["id"],))
            return self._insert_order(cur, ST_SELL_OPEN, user_id, user["group_id"], CARD_TYPES[kind],
                                      card["wife_id"], int(card["sense"]), int(card["id"]), None, price)

    def cancel_sell(self, user_id: int, order_id: int):
        """取消出售：原卡牌 redeemed 改回 0"""
        with self._transaction() as cur:
            order = self._lock_order(cur, order_id)
            if not order or int(order["status"]) != ST_SELL_OPEN or int(order["user_id"]) != user_id:
                raise MarketError("该出售不存在或已结束")
            self._restore_card(cur, order)
            cur.execute("UPDATE market_orders SET status = %s WHERE id = %s", (ST_SELL_CANCEL, order["id"]))

    def buy_sale(self, buyer_id: int, order_id: int, expected_price=None) -> Dict[str, Any]:
        """购买：扣买家全价、加给出售者税后价，买家得到一条 from_market = 1 的新记录，出售记录标记完成"""
        with self._transaction() as cur:
            order = self._lock_order(cur, order_id)
            if not order or int(order["status"]) != ST_SELL_OPEN:
                raise MarketError("该出售不存在或已结束")
            if int(order["user_id"]) == buyer_id:
                raise MarketError("不能购买自己出售的卡牌")
            if expected_price is not None and Decimal(str(order["price"])) != Decimal(str(expected_price)):
                raise MarketError("卖家刚刚修改了价格，请刷新后重新确认")
            buyer = self._user_row(cur, buyer_id)
            if str(buyer["group_id"]) != str(order["group_id"]):
                raise MarketError("不在同一个群，无法购买")
            self._pay(cur, buyer_id, int(order["user_id"]), order["price"], self.net_price(order["price"]))   # 卖家扣税
            self._new_record(cur, order["card_type"], buyer_id, buyer["group_id"],
                             order["card_record_id"], order["sense"], order["wife_id"])
            cur.execute("UPDATE market_orders SET status = %s, responder_id = %s WHERE id = %s",
                        (ST_SELL_DONE, buyer_id, order["id"]))
            return {"seller_id": int(order["user_id"]), "price": Decimal(str(order["price"])),
                    "net": self.net_price(order["price"]), "wife_id": str(order["wife_id"]),
                    "card_type": int(order["card_type"]), "sense": int(order["sense"])}

    # ---------- 求购 ----------

    def create_request(self, user_id: int, kind: str, wife_id: str, price) -> int:
        with self._transaction() as cur:
            user = self._user_row(cur, user_id)
            cur.execute("SELECT id FROM market_orders WHERE user_id = %s AND card_type = %s AND wife_id = %s AND status = %s",
                        (user_id, CARD_TYPES[kind], str(wife_id), ST_REQ_OPEN))
            if self._one(cur):
                raise MarketError("您已发布过这张卡牌的求购")
            # 发布求购时先扣除价格对应的金币（预付）；金币不足不能发布，取消求购时退还
            cur.execute("UPDATE users SET coins = coins - %s WHERE id = %s AND coins >= %s", (str(price), user_id, str(price)))
            if cur.rowcount == 0:
                raise MarketError("金币不足，发布求购需要先预付价格对应的金币")
            return self._insert_order(cur, ST_REQ_OPEN, user_id, user["group_id"], CARD_TYPES[kind],
                                      wife_id, None, None, None, price)

    def cancel_request(self, user_id: int, order_id: int) -> Dict[str, Any]:
        with self._transaction() as cur:
            req = self._lock_order(cur, order_id)
            if not req or int(req["status"]) != ST_REQ_OPEN or int(req["user_id"]) != user_id:
                raise MarketError("该求购不存在或已结束")
            closed = self._close_responses(cur, req["id"], user_id)
            self._credit(cur, user_id, req["price"])          # 退还发布求购时预付的金币
            cur.execute("UPDATE market_orders SET status = %s WHERE id = %s", (ST_REQ_CANCEL, req["id"]))
            return {"auto_rejected": closed, "wife_id": str(req["wife_id"]), "card_type": int(req["card_type"])}

    def reprice_sale(self, user_id: int, order_id: int, price):
        """出售者修改自己出售中的价格（卡牌仍在上架中）"""
        with self._transaction() as cur:
            order = self._lock_order(cur, order_id)
            if not order or int(order["status"]) != ST_SELL_OPEN or int(order["user_id"]) != user_id:
                raise MarketError("该出售不存在或已结束")
            cur.execute("UPDATE market_orders SET price = %s WHERE id = %s", (str(price), order["id"]))

    def reprice_request(self, user_id: int, order_id: int, price):
        """
        求购者修改自己求购中的价格：发布时已预付全价，所以按差额补扣 / 退还。
        有待处理的回应时只能提高价格（降价会让已回应的人少拿钱，需要先同意或拒绝回应）。
        """
        new = Decimal(str(price))
        with self._transaction() as cur:
            req = self._lock_order(cur, order_id)
            if not req or int(req["status"]) != ST_REQ_OPEN or int(req["user_id"]) != user_id:
                raise MarketError("该求购不存在或已结束")
            old = Decimal(str(req["price"]))
            if new == old:
                return
            if new < old:
                cur.execute("SELECT COUNT(*) AS n FROM market_orders WHERE request_id = %s AND status = %s",
                            (req["id"], ST_RESP_OPEN))
                if int((self._one(cur) or {}).get("n") or 0) > 0:
                    raise MarketError("有待处理的回应时只能提高价格，请先同意或拒绝回应")
                self._credit(cur, user_id, old - new)                  # 降价：退还差额
            else:
                diff = new - old                                       # 涨价：补扣差额
                cur.execute("UPDATE users SET coins = coins - %s WHERE id = %s AND coins >= %s", (str(diff), user_id, str(diff)))
                if cur.rowcount == 0:
                    raise MarketError(f"金币不足，修改价格需要补扣 {diff} 金币")
            cur.execute("UPDATE market_orders SET price = %s WHERE id = %s", (str(new), req["id"]))
            cur.execute("UPDATE market_orders SET price = %s WHERE request_id = %s AND status = %s",
                        (str(new), req["id"], ST_RESP_OPEN))          # 等待中的回应记录同步成新价格

    # ---------- 回应求购 ----------

    def respond_request(self, user_id: int, request_id: int, record_id: int) -> Dict[str, Any]:
        """用自己的一张同 id 卡回应求购：该卡记为 redeemed = 1（占用），新增一条「响应求购中」记录"""
        with self._transaction() as cur:
            req = self._lock_order(cur, request_id)
            if not req or int(req["status"]) != ST_REQ_OPEN:
                raise MarketError("该求购不存在或已结束")
            if int(req["user_id"]) == user_id:
                raise MarketError("不能回应自己的求购")
            user = self._user_row(cur, user_id)
            if str(user["group_id"]) != str(req["group_id"]):
                raise MarketError("不在同一个群，无法回应")
            table = self._tbl(req["card_type"])
            cur.execute(f"SELECT id, wife_id, sense, locked FROM {table} "
                        f"WHERE id = %s AND user_id = %s AND redeemed = 0 FOR UPDATE", (int(record_id), user_id))
            card = self._one(cur)
            if not card:
                raise MarketError("您没有这张卡，或这张卡已兑换 / 已上架")
            if str(card["wife_id"]) != str(req["wife_id"]):
                raise MarketError("所选卡牌与求购的卡牌不符")
            if int(card["locked"]) == LOCK_SYSTEM:
                raise MarketError("系统锁定的卡牌不能用于回应")
            cur.execute(f"UPDATE {table} SET redeemed = 1 WHERE id = %s", (card["id"],))
            rid = self._insert_order(cur, ST_RESP_OPEN, user_id, user["group_id"], req["card_type"], req["wife_id"],
                                     int(card["sense"]), int(card["id"]), int(req["id"]), req["price"])
            return {"id": rid, "requester_id": int(req["user_id"]), "request_id": int(req["id"]),
                    "wife_id": str(req["wife_id"]), "card_type": int(req["card_type"]), "sense": int(card["sense"])}

    def cancel_response(self, user_id: int, response_id: int):
        """回应者取消自己的回应：卡牌放回背包"""
        with self._transaction() as cur:
            resp = self._lock_order(cur, response_id)
            if not resp or int(resp["status"]) != ST_RESP_OPEN or int(resp["user_id"]) != user_id:
                raise MarketError("该回应不存在或已结束")
            self._restore_card(cur, resp)
            cur.execute("UPDATE market_orders SET status = %s WHERE id = %s", (ST_RESP_CANCEL, resp["id"]))

    def _lock_pair(self, cur, requester_id: int, response_id: int):
        """先锁求购、再锁回应（固定顺序避免死锁），并校验：求购者本人、两条记录都还在进行中"""
        cur.execute("SELECT request_id FROM market_orders WHERE id = %s", (int(response_id),))
        head = self._one(cur)
        if not head or head["request_id"] is None:
            raise MarketError("该回应不存在或已结束")
        req = self._lock_order(cur, head["request_id"])
        resp = self._lock_order(cur, response_id)
        if (not req or not resp or int(req["status"]) != ST_REQ_OPEN or int(resp["status"]) != ST_RESP_OPEN
                or int(resp["request_id"]) != int(req["id"])):
            raise MarketError("该求购或回应已结束")
        if int(req["user_id"]) != requester_id:
            raise MarketError("只有求购者可以处理回应")
        return req, resp

    def reject_response(self, requester_id: int, response_id: int) -> Dict[str, Any]:
        with self._transaction() as cur:
            req, resp = self._lock_pair(cur, requester_id, response_id)
            self._restore_card(cur, resp)
            cur.execute("UPDATE market_orders SET status = %s, responder_id = %s WHERE id = %s",
                        (ST_RESP_REJECTED, requester_id, resp["id"]))
            return {"responder_id": int(resp["user_id"]), "wife_id": str(resp["wife_id"]),
                    "card_type": int(resp["card_type"]), "sense": int(resp["sense"])}

    def accept_response(self, requester_id: int, response_id: int) -> Dict[str, Any]:
        """同意：把求购时预付的金币付给回应者，求购者得到一条 from_market = 1 的新记录；求购、该回应标记完成，其余回应视为被拒绝"""
        with self._transaction() as cur:
            req, resp = self._lock_pair(cur, requester_id, response_id)
            requester = self._user_row(cur, requester_id)
            self._credit(cur, int(resp["user_id"]), self.net_price(req["price"]))   # 求购者已预付全价，回应者得税后价
            new_id = self._new_record(cur, req["card_type"], requester_id, requester["group_id"],
                                      resp["card_record_id"], resp["sense"], req["wife_id"])
            cur.execute("UPDATE market_orders SET status = %s, card_record_id = %s, responder_id = %s WHERE id = %s",
                        (ST_REQ_DONE, new_id, resp["user_id"], req["id"]))
            cur.execute("UPDATE market_orders SET status = %s, responder_id = %s WHERE id = %s",
                        (ST_RESP_DONE, requester_id, resp["id"]))
            closed = self._close_responses(cur, req["id"], requester_id, skip_id=resp["id"])
            return {"responder_id": int(resp["user_id"]), "net": self.net_price(req["price"]), "wife_id": str(req["wife_id"]),
                    "card_type": int(req["card_type"]), "sense": int(resp["sense"]), "auto_rejected": closed}

    # ---------- 查询 ----------

    def market_list(self, group_id: str) -> Dict[str, List[Dict[str, Any]]]:
        """某个群里所有「出售中」和「求购中」的记录（已完成 / 已取消的不显示）"""
        joins, names = [], []
        for kind, alias in (("48", "r0"), ("idol", "r1")):
            if self.tables_present.get(kind):
                joins.append(f"LEFT JOIN {RECORD_TABLES[kind]} {alias} ON o.card_type = {CARD_TYPES[kind]} AND {alias}.id = o.card_record_id")
                names.append(f"{alias}.wife_name")
        name_expr = f"COALESCE({', '.join(names)})" if names else "NULL"
        sells = self._execute_query(
            f"SELECT o.id, o.user_id, o.card_type, o.wife_id, o.sense, o.price, o.timestamp, {name_expr} AS wife_name "
            f"FROM market_orders o {' '.join(joins)} WHERE o.group_id = %s AND o.status = %s "
            f"ORDER BY o.timestamp DESC, o.id DESC", (str(group_id), ST_SELL_OPEN))
        requests = self._execute_query(
            "SELECT id, user_id, card_type, wife_id, price, timestamp FROM market_orders "
            "WHERE group_id = %s AND status = %s ORDER BY timestamp DESC, id DESC", (str(group_id), ST_REQ_OPEN))
        return {"sells": sells, "requests": requests}

    def get_order(self, order_id: int) -> Optional[Dict[str, Any]]:
        res = self._execute_query("SELECT * FROM market_orders WHERE id = %s", (int(order_id),))
        return res[0] if res else None

    def get_responses(self, request_id: int) -> List[Dict[str, Any]]:
        """某个求购下仍在等待的回应，情愫从高到低"""
        return self._execute_query(
            "SELECT id, user_id, sense, price, timestamp FROM market_orders WHERE request_id = %s AND status = %s "
            "ORDER BY sense DESC, id ASC", (int(request_id), ST_RESP_OPEN))

    def get_cards_by_wife(self, user_id: int, kind: str, wife_id: str) -> List[Dict[str, Any]]:
        """用户未兑换的某个成员的卡（用于回应求购），不含系统锁定的，情愫从高到低"""
        table = self._table(kind)
        return self._execute_query(
            f"SELECT id, wife_id, wife_name, sense, locked FROM {table} "
            f"WHERE user_id = %s AND wife_id = %s AND redeemed = 0 AND locked <> %s ORDER BY sense DESC, id ASC",
            (user_id, str(wife_id), LOCK_SYSTEM))
