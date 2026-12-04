from __future__ import annotations
from io import BytesIO
import os
from pathlib import Path
import sqlite3
from typing import Iterable, Optional
import pandas as pd
from config import (
    DEFAULT_BSMV_RATE, DEFAULT_COMMISSION_RATE, INITIAL_BANNED_TICKERS,
    SNAPSHOT_RETENTION_DAYS, T1_PARTIAL_FRACTION, TZ
)
from data.bist_rules import normalize_ticker
from exceptions import ValidationError

DB_PATH = Path(os.getenv("BIST_DB_PATH") or (Path(__file__).resolve().parent.parent / "journal.db"))
CURRENT_SCHEMA_VERSION = 4


def _now_iso() -> str:
    return pd.Timestamp.now(TZ).isoformat(timespec="seconds")


def _connect(db_path: Path = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=15.0)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Path = DB_PATH) -> None:
    """Veritabanı şemasını yalnızca sürüm gerideyse günceller; her açılışta gereksiz yazma yapmaz."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with _connect(db_path) as conn:
        has_meta = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta'"
        ).fetchone()
        if has_meta:
            cur_v = conn.execute("SELECT MAX(version) FROM schema_meta").fetchone()[0] or 0
            if cur_v >= CURRENT_SCHEMA_VERSION:
                return
        else:
            cur_v = 0
            conn.execute("CREATE TABLE IF NOT EXISTS schema_meta (version INTEGER PRIMARY KEY)")

        conn.execute("PRAGMA journal_mode = WAL")

        if cur_v < 1:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    ticker TEXT NOT NULL,
                    entry REAL NOT NULL,
                    stop REAL NOT NULL,
                    target1 REAL NOT NULL,
                    target2 REAL NOT NULL,
                    lot INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'AÇIK',
                    exit_price REAL,
                    pnl REAL
                )
            """)
            cur_v = 1

        if cur_v < 2:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(trades)").fetchall()}
            if "partial_t1_taken" not in cols:
                conn.execute("ALTER TABLE trades ADD COLUMN partial_t1_taken INTEGER NOT NULL DEFAULT 0")
            if "notes" not in cols:
                conn.execute("ALTER TABLE trades ADD COLUMN notes TEXT DEFAULT ''")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS scan_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scanned_at TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    ticker TEXT NOT NULL,
                    price REAL NOT NULL,
                    stop REAL NOT NULL,
                    target1 REAL NOT NULL,
                    score REAL NOT NULL,
                    source TEXT NOT NULL
                )
            """)
            cur_v = 2

        if cur_v < 3:
            conn.execute("""CREATE TABLE IF NOT EXISTS fills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_id INTEGER NOT NULL REFERENCES trades(id) ON DELETE CASCADE,
                filled_at TEXT NOT NULL,
                sold_lot INTEGER NOT NULL CHECK(sold_lot > 0),
                exit_price REAL NOT NULL CHECK(exit_price > 0),
                commission_tl REAL NOT NULL DEFAULT 0,
                bsmv_tl REAL NOT NULL DEFAULT 0,
                entry_cost_tl REAL NOT NULL DEFAULT 0,
                pnl_net REAL NOT NULL,
                reason TEXT NOT NULL DEFAULT 'MANUEL'
            )""")
            conn.execute("CREATE TABLE IF NOT EXISTS banned_tickers (ticker TEXT PRIMARY KEY, updated_at TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            if INITIAL_BANNED_TICKERS and conn.execute("SELECT COUNT(*) FROM banned_tickers").fetchone()[0] == 0:
                stamp = _now_iso()
                conn.executemany(
                    "INSERT OR IGNORE INTO banned_tickers(ticker, updated_at) VALUES (?, ?)",
                    [(t, stamp) for t in INITIAL_BANNED_TICKERS],
                )
                conn.execute("INSERT OR REPLACE INTO app_meta(key, value) VALUES ('banned_list_updated_at', ?)", (stamp,))
            cur_v = 3

        if cur_v < 4:
            conn.execute("CREATE TABLE IF NOT EXISTS user_tickers (ticker TEXT PRIMARY KEY, added_at TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS watchlist (ticker TEXT PRIMARY KEY, added_at TEXT NOT NULL, note TEXT DEFAULT '')")
            cur_v = 4

        conn.execute("DELETE FROM schema_meta")
        conn.execute("INSERT INTO schema_meta (version) VALUES (?)", (CURRENT_SCHEMA_VERSION,))


def add_trade(mode: str, ticker: str, entry: float, stop: float, t1: float, t2: float, lot: int, db_path: Path = DB_PATH) -> None:
    tk = normalize_ticker(ticker)
    if not tk:
        raise ValidationError("Geçerli bir sembol girilmelidir.")
    if lot < 1:
        raise ValidationError("0 lot ile işlem kaydedilemez. Bütçe veya risk limitinizi kontrol edin.")
    if stop >= entry:
        raise ValidationError("Zarar kes (stop) fiyatı alış fiyatından düşük olmalıdır.")
    with _connect(db_path) as conn:
        existing = conn.execute(
            "SELECT id FROM trades WHERE ticker = ? AND status = 'AÇIK' LIMIT 1", (tk,)
        ).fetchone()
        if existing:
            raise ValidationError(f"{tk} için zaten açık bir pozisyon (#{existing[0]}) mevcut; aynı hisse tekrar eklenemez.")
        conn.execute(
            """INSERT INTO trades (created_at, mode, ticker, entry, stop, target1, target2, lot, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'AÇIK')""",
            (_now_iso(), mode, tk, round(entry, 2), round(stop, 2), round(t1, 2), round(t2, 2), int(lot)),
        )


def get_trades(db_path: Path = DB_PATH) -> pd.DataFrame:
    with _connect(db_path) as conn:
        return pd.read_sql_query("""
            SELECT t.*, t.lot - COALESCE((SELECT SUM(f.sold_lot) FROM fills f WHERE f.trade_id=t.id), 0) AS remaining_lot,
                   COALESCE((SELECT SUM(f.pnl_net) FROM fills f WHERE f.trade_id=t.id), 0) AS realized_pnl_net
            FROM trades t ORDER BY t.id DESC
        """, conn)


def update_trade_status(
    trade_id: int,
    status: str,
    exit_price: Optional[float] = None,
    new_entry: Optional[float] = None,
    new_lot: Optional[int] = None,
    new_stop: Optional[float] = None,
    partial_t1_taken: bool = False,
    sell_lot: Optional[int] = None,
    commission_rate: float = DEFAULT_COMMISSION_RATE,
    bsmv_rate: float = DEFAULT_BSMV_RATE,
    db_path: Path = DB_PATH,
) -> None:
    is_partial = status == "KISMİ KÂR (T1)"
    is_close_auto = status in ("KAPAT", "KÂR İLE KAPATILDI", "ZARAR KES OLDU")
    is_open = status == "AÇIK" or is_partial

    if status == "AÇIK" and exit_price is not None and exit_price > 0:
        raise ValidationError("Durum 'AÇIK' iken satış fiyatı girilemez; kapatmak için 'KAPAT' veya kısmi satış için 'KISMİ KÂR (T1)' seçin.")
    if (is_close_auto or is_partial) and (exit_price is None or exit_price <= 0):
        raise ValidationError("Satış veya kapanış işlemi için 0'dan büyük bir satış fiyatı girmelisiniz.")

    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT entry, lot, partial_t1_taken, stop, target1, target2 FROM trades WHERE id = ?",
            (trade_id,),
        ).fetchone()
        if not row:
            raise ValidationError("Kayıt bulunamadı.")
        old_entry, old_lot, old_t1, old_stop, old_t1_price, old_t2_price = (
            float(row[0]), int(row[1]), bool(row[2]), float(row[3]), float(row[4]), float(row[5])
        )
        entry_val = round(float(new_entry), 2) if (new_entry is not None and new_entry > 0) else old_entry
        original_lot = int(new_lot) if (new_lot is not None and new_lot > 0) else old_lot
        sold_before = conn.execute("SELECT COALESCE(SUM(sold_lot), 0) FROM fills WHERE trade_id = ?", (trade_id,)).fetchone()[0]
        if sold_before and (entry_val != old_entry or original_lot != old_lot):
            raise ValidationError("Satış gerçekleşmiş işlemlerde ilk alış fiyatı ve toplam lot değiştirilemez; fill kayıtlarının maliyet bütünlüğü korunmalıdır.")

        # Alış fiyatı değiştiyse ve kullanıcı stopu ayrıca değiştirmediyse stop/hedef seviyelerini yeni girişe göre kaydır
        stop_val = round(float(new_stop), 2) if (new_stop is not None and new_stop > 0) else old_stop
        t1_val = old_t1_price
        t2_val = old_t2_price
        if entry_val != old_entry:
            risk_dist = max(0.01, old_entry - old_stop)
            r1_mult = max(0.5, (old_t1_price - old_entry) / risk_dist)
            r2_mult = max(1.0, (old_t2_price - old_entry) / risk_dist)
            if new_stop is None or round(float(new_stop), 2) == old_stop:
                stop_val = round(max(0.01, entry_val - risk_dist), 2)
            eff_risk = max(0.01, entry_val - stop_val)
            t1_val = round(entry_val + r1_mult * eff_risk, 2)
            t2_val = round(entry_val + r2_mult * eff_risk, 2)

        if stop_val >= entry_val and not old_t1 and not is_partial:
            raise ValidationError("Stop fiyatı alış fiyatından düşük olmalıdır.")

        remaining = original_lot - int(sold_before)
        if remaining < 1:
            raise ValidationError("Bu işlemde satılabilecek açık lot kalmadı.")

        if is_partial and old_t1:
            raise ValidationError("T1 kısmi satışı bu işlem için zaten kaydedilmiş.")
        if is_partial:
            qty = int(sell_lot) if sell_lot is not None else min(remaining - 1, max(1, round(remaining * T1_PARTIAL_FRACTION)))
            if qty < 1 or qty >= remaining:
                raise ValidationError(f"Kısmi satış lotu 1 ile {remaining - 1} arasında olmalıdır; tüm lotu kapatmak için tam kapanışı seçin.")
        elif not is_open:
            qty = remaining
        else:
            qty = 0

        if qty:
            gross = (float(exit_price) - entry_val) * qty
            entry_fee = entry_val * qty * commission_rate * (1.0 + bsmv_rate)
            exit_commission = float(exit_price) * qty * commission_rate
            exit_bsmv = exit_commission * bsmv_rate
            net_pnl = gross - entry_fee - exit_commission - exit_bsmv
            reason_lbl = "T1" if is_partial else ("KÂR İLE KAPATILDI" if net_pnl >= 0 else "ZARAR KES OLDU")
            conn.execute(
                """INSERT INTO fills
                (trade_id, filled_at, sold_lot, exit_price, commission_tl, bsmv_tl, entry_cost_tl, pnl_net, reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (trade_id, _now_iso(), qty, round(float(exit_price), 4), round(exit_commission, 4), round(exit_bsmv, 4), round(entry_fee, 4), round(net_pnl, 4), reason_lbl),
            )

        total_sold = int(sold_before) + qty
        if not is_open and total_sold < original_lot:
            raise ValidationError("Kapanışta kalan lotlar da satılmalıdır.")
        realized = float(conn.execute("SELECT COALESCE(SUM(pnl_net), 0) FROM fills WHERE trade_id = ?", (trade_id,)).fetchone()[0])

        if is_partial:
            final_status = "AÇIK"
        elif is_close_auto:
            final_status = "KÂR İLE KAPATILDI" if realized >= 0 else "ZARAR KES OLDU"
        else:
            final_status = status

        conn.execute(
            """UPDATE trades SET entry=?, stop=?, target1=?, target2=?, lot=?, status=?, exit_price=?, pnl=?, partial_t1_taken=? WHERE id=?""",
            (
                entry_val, stop_val, t1_val, t2_val, original_lot, final_status,
                None if is_open else round(float(exit_price), 2),
                round(realized, 4),
                int(old_t1 or is_partial),
                trade_id,
            ),
        )


def get_banned_tickers(db_path: Path = DB_PATH) -> tuple[set[str], Optional[str]]:
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT ticker FROM banned_tickers ORDER BY ticker").fetchall()
        stamp = conn.execute("SELECT value FROM app_meta WHERE key='banned_list_updated_at'").fetchone()
    return {r[0] for r in rows}, stamp[0] if stamp else None


def save_banned_tickers(tickers: set[str], db_path: Path = DB_PATH) -> str:
    cleaned = {normalize_ticker(t) for t in tickers if normalize_ticker(t)}
    stamp = _now_iso()
    with _connect(db_path) as conn:
        conn.execute("DELETE FROM banned_tickers")
        conn.executemany("INSERT INTO banned_tickers(ticker, updated_at) VALUES (?, ?)", [(t, stamp) for t in sorted(cleaned)])
        conn.execute("INSERT OR REPLACE INTO app_meta(key, value) VALUES ('banned_list_updated_at', ?)", (stamp,))
    return stamp


def get_user_tickers(db_path: Path = DB_PATH) -> set[str]:
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT ticker FROM user_tickers ORDER BY ticker").fetchall()
    return {r[0] for r in rows}


def add_user_ticker(ticker: str, db_path: Path = DB_PATH) -> str:
    tk = normalize_ticker(ticker)
    if not tk:
        raise ValidationError("Geçersiz sembol.")
    with _connect(db_path) as conn:
        conn.execute("INSERT OR IGNORE INTO user_tickers(ticker, added_at) VALUES (?, ?)", (tk, _now_iso()))
    return tk


def remove_user_ticker(ticker: str, db_path: Path = DB_PATH) -> None:
    tk = normalize_ticker(ticker)
    with _connect(db_path) as conn:
        conn.execute("DELETE FROM user_tickers WHERE ticker = ?", (tk,))


def get_watchlist(db_path: Path = DB_PATH) -> pd.DataFrame:
    with _connect(db_path) as conn:
        return pd.read_sql_query("SELECT ticker, added_at, note FROM watchlist ORDER BY added_at DESC", conn)


def add_to_watchlist(ticker: str, note: str = "", db_path: Path = DB_PATH) -> str:
    tk = normalize_ticker(ticker)
    if not tk:
        raise ValidationError("Geçersiz sembol.")
    with _connect(db_path) as conn:
        conn.execute("INSERT OR REPLACE INTO watchlist(ticker, added_at, note) VALUES (?, ?, ?)", (tk, _now_iso(), note.strip()))
    return tk


def remove_from_watchlist(ticker: str, db_path: Path = DB_PATH) -> None:
    tk = normalize_ticker(ticker)
    with _connect(db_path) as conn:
        conn.execute("DELETE FROM watchlist WHERE ticker = ?", (tk,))


def save_scan_snapshots(
    rows: Iterable[tuple],
    retention_days: int = SNAPSHOT_RETENTION_DAYS,
    db_path: Path = DB_PATH,
) -> int:
    rows_list = list(rows)
    cutoff = (pd.Timestamp.now(TZ) - pd.Timedelta(days=int(retention_days))).isoformat(timespec="seconds")
    with _connect(db_path) as conn:
        conn.execute("DELETE FROM scan_snapshots WHERE scanned_at < ?", (cutoff,))
        if rows_list:
            conn.executemany(
                """INSERT INTO scan_snapshots (scanned_at, mode, ticker, price, stop, target1, score, source)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                rows_list,
            )
    return len(rows_list)


def get_scan_snapshots(limit: int = 100, db_path: Path = DB_PATH) -> pd.DataFrame:
    with _connect(db_path) as conn:
        return pd.read_sql_query(
            """SELECT scanned_at AS 'Tarama Zamanı', mode AS 'Mod', ticker AS 'Hisse',
                      price AS 'Fiyat', stop AS 'Stop', target1 AS 'Hedef 1',
                      score AS 'Skor', source AS 'Kaynak'
               FROM scan_snapshots ORDER BY id DESC LIMIT ?""",
            conn,
            params=(int(limit),),
        )


def get_trade_fills(trade_id: int, db_path: Path = DB_PATH) -> pd.DataFrame:
    with _connect(db_path) as conn:
        return pd.read_sql_query("SELECT * FROM fills WHERE trade_id=? ORDER BY id", conn, params=(trade_id,))


def delete_trade(trade_id: int, db_path: Path = DB_PATH) -> None:
    with _connect(db_path) as conn:
        conn.execute("DELETE FROM trades WHERE id = ?", (trade_id,))


def export_df_to_excel_bytes(df: pd.DataFrame) -> bytes:
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Veriler")
    return buf.getvalue()
