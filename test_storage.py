
import pandas as pd
from storage import CandleStore

def test_candle_store_upsert_and_load(tmp_path):
    store=CandleStore(tmp_path/"candles.sqlite3")
    d=pd.DataFrame([{"time":pd.Timestamp("2026-12-04 10:00",tz="Asia/Kolkata"),
                     "open":3000,"high":3010,"low":2990,"close":3005,"volume":12,"source":"history"}])
    store.upsert("ETHUSD",d)
    out=store.load("ETHUSD")
    assert len(out)==1
    assert out.iloc[0].close==3005
