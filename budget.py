"""Conservative local X API budget, in thousandths of one US dollar."""
import sqlite3
import time

POST_READ_MILLS = 5
USER_READ_MILLS = 10
VERIFIED_OWN_POST_MILLS = 1
MAX_MILLS = 5000
WINDOW = 31 * 86400


class BudgetError(ValueError):
    pass


def _open(path):
    db = sqlite3.connect(str(path), timeout=15)
    db.execute("""CREATE TABLE IF NOT EXISTS api_spending (
        id INTEGER PRIMARY KEY, at REAL NOT NULL, mills INTEGER NOT NULL,
        purpose TEXT NOT NULL, settled INTEGER NOT NULL DEFAULT 0)""")
    return db


def reserve(db_path, amount_mills, purpose, cap_mills=MAX_MILLS, *, manual=False):
    if not isinstance(amount_mills, int) or amount_mills <= 0:
        raise ValueError("请求预留金额无效")
    now = time.time()
    db = _open(db_path)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not manual:
                used = db.execute("SELECT coalesce(sum(mills),0) FROM api_spending WHERE at>=?",
                                  (now-WINDOW,)).fetchone()[0]
                if used + amount_mills > min(MAX_MILLS, int(cap_mills)):
                    raise BudgetError("近 31 天本地估算已达到限额，已暂停本次读取。")
            return db.execute("INSERT INTO api_spending(at,mills,purpose) VALUES(?,?,?)",
                              (now, amount_mills, purpose)).lastrowid
    finally:
        db.close()


def settle_in(db, reservation_id, amount_mills):
    """Settle in the same transaction as the archived resources when available."""
    if not isinstance(amount_mills, int) or amount_mills < 0:
        raise ValueError("请求结算金额无效")
    cursor = db.execute("""UPDATE api_spending SET mills=?,settled=1
        WHERE id=? AND settled=0 AND mills>=?""", (amount_mills, reservation_id, amount_mills))
    if cursor.rowcount != 1:
        raise BudgetError("请求额度记录不一致，已保留原预留金额。")


def settle(db_path, reservation_id, amount_mills):
    db = _open(db_path)
    try:
        with db:
            settle_in(db,reservation_id,amount_mills)
    finally:
        db.close()


def status(db_path):
    db = _open(db_path)
    try:
        used, pending = db.execute("""SELECT coalesce(sum(mills),0),
            coalesce(sum(CASE WHEN settled=0 THEN mills ELSE 0 END),0)
            FROM api_spending WHERE at>=?""", (time.time()-WINDOW,)).fetchone()
        return {"used_mills": used, "pending_mills": pending, "cap_mills": MAX_MILLS}
    finally:
        db.close()
