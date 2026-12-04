
import sqlite3
from pathlib import Path
import pandas as pd


class CandleStore:
    def __init__(self, path="data/eth_delta_candles.sqlite3"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

        with self.connect() as con:
            con.execute("""
                CREATE TABLE IF NOT EXISTS candles(
                    symbol TEXT NOT NULL,
                    candle_time TEXT NOT NULL,
                    open REAL NOT NULL,
                    high REAL NOT NULL,
                    low REAL NOT NULL,
                    close REAL NOT NULL,
                    volume REAL NOT NULL,
                    source TEXT NOT NULL,
                    PRIMARY KEY(symbol, candle_time)
                )
            """)
            con.execute("""
                CREATE INDEX IF NOT EXISTS idx_eth_candles
                ON candles(symbol, candle_time)
            """)

    def connect(self):
        con = sqlite3.connect(self.path, timeout=15)
        con.execute("PRAGMA journal_mode=WAL")
        return con

    def upsert(self, symbol, frame):
        if frame is None or frame.empty:
            return

        rows = []

        for r in frame.itertuples(index=False):
            t = pd.Timestamp(r.time)

            rows.append((
                str(symbol),
                t.isoformat(),
                float(r.open),
                float(r.high),
                float(r.low),
                float(r.close),
                float(getattr(r, "volume", 0) or 0),
                str(getattr(r, "source", "history"))
            ))

        with self.connect() as con:
            con.executemany("""
                INSERT INTO candles VALUES(?,?,?,?,?,?,?,?)
                ON CONFLICT(symbol,candle_time) DO UPDATE SET
                    open=excluded.open,
                    high=excluded.high,
                    low=excluded.low,
                    close=excluded.close,
                    volume=excluded.volume,
                    source=excluded.source
            """, rows)

    def load(self, symbol, limit=3000):
        with self.connect() as con:
            d = pd.read_sql_query("""
                SELECT candle_time AS time,
                       open, high, low, close,
                       volume, source
                FROM candles
                WHERE symbol=?
                ORDER BY candle_time DESC
                LIMIT ?
            """, con, params=(str(symbol), int(limit)))

        if d.empty:
            return d

        # FIX: Support mixed timestamp formats
        parsed = pd.to_datetime(
            d["time"],
            format="mixed",
            errors="coerce",
            utc=True
        )

        # Ignore invalid legacy timestamps
        d = d.loc[parsed.notna()].copy()

        if d.empty:
            return d

        d["time"] = (
            parsed.loc[parsed.notna()]
            .dt.tz_convert("Asia/Kolkata")
        )

        return d.sort_values("time").reset_index(drop=True)
