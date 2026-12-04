import pandas as pd
from indicators import clean_bars, delta_flip, nr7, tsq_ha, multi_timeframe, backtest_ema_breakout

def make_bars(n=400):
    t=pd.date_range("2026-11-01",periods=n,freq="min",tz="Asia/Kolkata")
    c=[3000+i*0.5 for i in range(n)]
    return pd.DataFrame({"time":t,"open":c,"high":[x+2 for x in c],"low":[x-2 for x in c],
                         "close":c,"volume":[100+i%10 for i in range(n)]})

def test_clean_bars():
    assert len(clean_bars(make_bars(30)))==30

def test_delta_flip_waits_for_history():
    out=delta_flip(make_bars(10),ema_length=20)
    assert not out["ready"] and out["signal"]=="WAIT"

def test_nr7_requires_history():
    assert not nr7(make_bars(5))["ready"]

def test_mtf_has_four_rows():
    assert len(multi_timeframe(make_bars()))==4

def test_supertrend_shape():
    from indicators import supertrend
    assert "direction" in supertrend(make_bars())

def test_backtest_scope_is_explicit():
    out=backtest_ema_breakout(make_bars())
    assert "note" in out and out["trades"]>=0

def test_tsq_waits_for_enough_history():
    assert not tsq_ha(make_bars(30))["ready"]
