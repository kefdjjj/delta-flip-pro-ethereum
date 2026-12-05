from __future__ import annotations
import math
import numpy as np
import pandas as pd


def clean_bars(frame):
    if frame is None or frame.empty:
        return pd.DataFrame(columns=["time","open","high","low","close","volume"])
    d=frame.copy()
    d["time"]=pd.to_datetime(d["time"], errors="coerce")
    for c in ("open","high","low","close","volume"):
        if c not in d: d[c]=0.0
        d[c]=pd.to_numeric(d[c], errors="coerce")
    d=d.dropna(subset=["time","open","high","low","close"])
    d=d[(d.high>=d[["open","close"]].max(axis=1)) & (d.low<=d[["open","close"]].min(axis=1)) & (d.high>=d.low)]
    return d.sort_values("time").drop_duplicates("time",keep="last").reset_index(drop=True)


def delta_flip(frame, delta_length=14, delta_threshold=10, ema_length=200,
               volume_length=20, volume_multiplier=1.0, atr_length=14,
               sl_multiplier=1.5, rr=(1,2,3)):
    d=clean_bars(frame)
    required=max(delta_length+2, ema_length if ema_length else 1, volume_length, atr_length+2)
    if len(d)<required:
        return {"ready":False,"signal":"WAIT","bars":len(d),"required":required,
                "reason":f"Waiting for {required} completed candles."}
    rng=(d.high-d.low).clip(lower=1e-12)
    vol=d.volume.clip(lower=0)
    # Estimated aggressor-side volume from candle close location; not exchange bid/ask delta.
    buy=vol*((d.close-d.low)/rng).clip(0,1)
    sell=vol*((d.high-d.close)/rng).clip(0,1)
    delta=buy-sell
    total=vol.replace(0,np.nan)
    delta_pct=(delta/total*100).fillna(0)
    smooth=delta_pct.ewm(span=delta_length,adjust=False).mean()
    cumulative=delta.cumsum()
    cum_ema=cumulative.ewm(span=delta_length,adjust=False).mean()
    ema=d.close.ewm(span=ema_length,adjust=False).mean()
    avgvol=vol.rolling(volume_length,min_periods=volume_length).mean()
    prev,cur=float(smooth.iloc[-2]),float(smooth.iloc[-1])
    bull=prev<=delta_threshold and cur>delta_threshold and d.close.iloc[-1]>ema.iloc[-1]
    bear=prev>=-delta_threshold and cur<-delta_threshold and d.close.iloc[-1]<ema.iloc[-1]
    vol_ok=avgvol.iloc[-1]>0 and vol.iloc[-1]>=avgvol.iloc[-1]*volume_multiplier
    cum_bull=cumulative.iloc[-1]>cum_ema.iloc[-1]
    cum_bear=cumulative.iloc[-1]<cum_ema.iloc[-1]
    signal="BUY" if bull and vol_ok and cum_bull else ("SELL" if bear and vol_ok and cum_bear else "WAIT")
    prev_close=d.close.shift(1)
    tr=pd.concat([d.high-d.low,(d.high-prev_close).abs(),(d.low-prev_close).abs()],axis=1).max(axis=1)
    atr=float(tr.ewm(alpha=1/atr_length,adjust=False).mean().iloc[-1])
    entry=sl=t1=t2=t3=None
    if signal in ("BUY","SELL") and atr>0:
        entry=float(d.close.iloc[-1]); risk=atr*sl_multiplier
        if signal=="BUY":
            sl=entry-risk; t1,t2,t3=[entry+risk*x for x in rr]
        else:
            sl=entry+risk; t1,t2,t3=[entry-risk*x for x in rr]
    return {"ready":True,"signal":signal,"bars":len(d),"required":required,
            "close":float(d.close.iloc[-1]),"delta_pct":cur,"ema":float(ema.iloc[-1]),
            "volume":float(vol.iloc[-1]),"avg_volume":float(avgvol.iloc[-1]),
            "atr":atr,"entry":entry,"sl":sl,"t1":t1,"t2":t2,"t3":t3,
            "time":str(d.time.iloc[-1]),
            "reason":"Candle-location delta estimate + EMA + volume + cumulative-delta filters."}


def nr7(frame, buffer_pct=0.05, rr=(1,2,3)):
    d=clean_bars(frame)
    if len(d)<9:
        return {"ready":False,"signal":"WAIT","bars":len(d),"required":9}
    ranges=d.high-d.low
    setup=d.iloc[-2]
    is_nr7=float(ranges.iloc[-2])<=float(ranges.iloc[-8:-1].min())+1e-12
    close=float(d.close.iloc[-1]); hi=float(setup.high); lo=float(setup.low)
    entry=sl=t1=t2=t3=None; signal="WAIT"; reason="No completed breakout."
    if is_nr7 and close>hi*(1+buffer_pct/100):
        entry=close; sl=lo; risk=entry-sl
        if risk>0:
            t1,t2,t3=[entry+risk*r for r in rr]; signal="BUY"
            reason="NR7 compression followed by a completed close above setup high."
    elif is_nr7 and close<lo*(1-buffer_pct/100):
        signal="BREAKDOWN"; reason="Close below NR7 low; exit/avoid long warning."
    return {"ready":True,"is_nr7":bool(is_nr7),"signal":signal,"setup_high":hi,
            "setup_low":lo,"close":close,"entry":entry,"sl":sl,"t1":t1,"t2":t2,"t3":t3,
            "reason":reason,"bars":len(d)}


def tsq_ha(frame, trend_len=50, stats_len=20, stress_sigma=2.0, channel_len=50,
           ema_len=200, atr_len=14, sl_atr=1.5):
    d=clean_bars(frame)
    if len(d)<max(ema_len,channel_len,stats_len,atr_len)+2:
        return {"ready":False,"reason":"Waiting for sufficient candle history."}
    prev=d.close.shift(1)
    tr=pd.concat([d.high-d.low,(d.high-prev).abs(),(d.low-prev).abs()],axis=1).max(axis=1)
    volume=d.volume.clip(lower=1)
    raw=np.log(tr/volume+1)
    z=((raw-raw.rolling(stats_len).mean())/raw.rolling(stats_len).std(ddof=0).replace(0,np.nan)).fillna(0)
    ema=d.close.ewm(span=trend_len,adjust=False).mean()
    ha_c=(d.open+d.high+d.low+d.close)/4
    ha_o=pd.Series(index=d.index,dtype=float)
    for i in range(len(d)):
        ha_o.iloc[i]=(d.open.iloc[i]+d.close.iloc[i])/2 if i==0 else (ha_o.iloc[i-1]+ha_c.iloc[i-1])/2
    prev_bear=ha_c.shift(1)<ha_o.shift(1); prev_bull=ha_c.shift(1)>ha_o.shift(1)
    bull=(prev_bear & (ha_c>ha_o) & (ha_c>ha_o.shift(1)) & (d.close>d.close.ewm(span=ema_len,adjust=False).mean()))
    bear=(prev_bull & (ha_c<ha_o) & (ha_c<ha_o.shift(1)) & (d.close<d.close.ewm(span=ema_len,adjust=False).mean()))
    n=channel_len; y=((d.high+d.low+d.close)/3).iloc[-n:].to_numpy()
    corr=float(pd.Series(range(n)).corr(pd.Series(y))) if np.std(y)>0 else 0
    return {"ready":True,"stress_z":float(z.iloc[-1]),"seller_exhaustion":bool(z.iloc[-1]>stress_sigma and d.close.iloc[-1]<ema.iloc[-1]),
            "buyer_exhaustion":bool(z.iloc[-1]>stress_sigma and d.close.iloc[-1]>ema.iloc[-1]),
            "ha_bullish":bool(bull.iloc[-1]),"ha_bearish":bool(bear.iloc[-1]),
            "trend":"BULLISH" if d.close.iloc[-1]>ema.iloc[-1] else "BEARISH",
            "pearson_r":corr,"close":float(d.close.iloc[-1]),"time":str(d.time.iloc[-1])}


def tsq_multi_timeframe(frame, timeframes=(1,5,15), trend_len=50,
                        stats_len=20, stress_sigma=2.0, channel_len=50,
                        ema_len=50, atr_len=14):
    """Calculate TSQ separately on completed 1m-source candles resampled to each timeframe."""
    d=clean_bars(frame)
    results=[]
    for minutes in timeframes:
        label=f"{minutes}m"
        if d.empty:
            results.append({"timeframe":label,"status":"WAIT","ready":False,"bars":0,
                            "reason":"Waiting for ETHUSD candle history."})
            continue
        work=d.copy()
        if minutes>1:
            work=work.set_index("time").resample(
                f"{minutes}min",label="left",closed="left"
            ).agg({"open":"first","high":"max","low":"min","close":"last","volume":"sum"}).dropna().reset_index()
        times=pd.to_datetime(work["time"],errors="coerce")
        if times.dt.tz is None:
            times=times.dt.tz_localize("Asia/Kolkata")
        now=pd.Timestamp.now(tz="Asia/Kolkata")
        work=work.loc[times+pd.Timedelta(minutes=minutes)<=now].reset_index(drop=True)
        result=tsq_ha(work,trend_len=trend_len,stats_len=stats_len,
                      stress_sigma=stress_sigma,channel_len=channel_len,
                      ema_len=ema_len,atr_len=atr_len)
        result.update({"timeframe":label,"bars":len(work)})
        if result.get("ready"):
            result["status"]="READY"
        else:
            result["status"]="WARMING"
            result["reason"]=f"Need about {max(ema_len,channel_len,stats_len,atr_len)+2} completed {label} candles; currently have {len(work)}."
        results.append(result)
    return results


def multi_timeframe(frame):
    d=clean_bars(frame)
    results=[]
    for m in (1,3,5,15):
        if d.empty:
            results.append({"timeframe":f"{m}m","status":"WAIT","direction":"WAIT","bars":0})
            continue
        agg=d.set_index("time").resample(f"{m}min").agg({"open":"first","high":"max","low":"min","close":"last","volume":"sum"}).dropna()
        now=pd.Timestamp.now(tz="Asia/Kolkata")
        if agg.index.tz is None: agg.index=agg.index.tz_localize("Asia/Kolkata")
        agg=agg[agg.index+pd.Timedelta(minutes=m)<=now]
        if len(agg)<23:
            results.append({"timeframe":f"{m}m","status":"WARMING","direction":"WAIT","bars":len(agg)})
            continue
        fast=agg.close.ewm(span=9,adjust=False).mean().iloc[-1]
        slow=agg.close.ewm(span=21,adjust=False).mean().iloc[-1]
        direction="BULLISH" if fast>slow and agg.close.iloc[-1]>slow else ("BEARISH" if fast<slow and agg.close.iloc[-1]<slow else "NEUTRAL")
        results.append({"timeframe":f"{m}m","status":"READY","direction":direction,"bars":len(agg),
                        "ema9":float(fast),"ema21":float(slow),"close":float(agg.close.iloc[-1])})
    return results


def supertrend(frame, period=10, multiplier=3.0):
    d=clean_bars(frame)
    if len(d)<period+2:return {"direction":"WARMING UP","value":None}
    prev=d.close.shift(1)
    tr=pd.concat([d.high-d.low,(d.high-prev).abs(),(d.low-prev).abs()],axis=1).max(axis=1)
    atr=tr.ewm(alpha=1/period,adjust=False,min_periods=period).mean()
    mid=(d.high+d.low)/2; upper=mid+multiplier*atr; lower=mid-multiplier*atr
    fu=upper.copy(); fl=lower.copy(); direction=1
    for i in range(1,len(d)):
        fu.iloc[i]=upper.iloc[i] if upper.iloc[i]<fu.iloc[i-1] or d.close.iloc[i-1]>fu.iloc[i-1] else fu.iloc[i-1]
        fl.iloc[i]=lower.iloc[i] if lower.iloc[i]>fl.iloc[i-1] or d.close.iloc[i-1]<fl.iloc[i-1] else fl.iloc[i-1]
        if direction==-1: direction=1 if d.close.iloc[i]>fu.iloc[i] else -1
        else: direction=-1 if d.close.iloc[i]<fl.iloc[i] else 1
    return {"direction":"BULLISH" if direction==1 else "BEARISH",
            "value":float(fl.iloc[-1] if direction==1 else fu.iloc[-1]),
            "atr":float(atr.iloc[-1])}


def backtest_ema_breakout(frame, fast=9, slow=21, atr_len=14, rr=2.0):
    d=clean_bars(frame)
    if len(d)<max(slow,atr_len)+20:return {"trades":0,"win_rate":None,"net_r":0.0,"profit_factor":None,"note":"Insufficient candles"}
    d["ef"]=d.close.ewm(span=fast,adjust=False).mean()
    d["es"]=d.close.ewm(span=slow,adjust=False).mean()
    prev=d.close.shift(1)
    tr=pd.concat([d.high-d.low,(d.high-prev).abs(),(d.low-prev).abs()],axis=1).max(axis=1)
    d["atr"]=tr.ewm(alpha=1/atr_len,adjust=False).mean()
    d["ph"]=d.high.shift(1).rolling(15).max(); d["pl"]=d.low.shift(1).rolling(15).min()
    rs=[]; i=max(slow,atr_len,16)
    while i<len(d)-1:
        r=d.iloc[i]
        side=1 if r.close>r.es and r.ef>r.es and r.close>r.ph else (-1 if r.close<r.es and r.ef<r.es and r.close<r.pl else 0)
        if not side or pd.isna(r.atr) or r.atr<=0: i+=1; continue
        entry=float(d.iloc[i+1].open); risk=float(r.atr); sl=entry-side*risk; target=entry+side*risk*rr; outcome=None; exit_i=i+1
        for j in range(i+1,len(d)):
            bar=d.iloc[j]; stop_hit=bar.low<=sl if side==1 else bar.high>=sl; target_hit=bar.high>=target if side==1 else bar.low<=target
            if stop_hit: outcome=-1; exit_i=j; break
            if target_hit: outcome=rr; exit_i=j; break
        if outcome is None: outcome=side*(float(d.iloc[-1].close)-entry)/risk; exit_i=len(d)-1
        rs.append(outcome); i=max(i+1,exit_i+1)
    if not rs:return {"trades":0,"win_rate":0.0,"net_r":0.0,"profit_factor":0.0,"note":"No qualifying price-only trades"}
    wins=sum(x for x in rs if x>0); losses=abs(sum(x for x in rs if x<0))
    return {"trades":len(rs),"win_rate":100*sum(x>0 for x in rs)/len(rs),"net_r":sum(rs),
            "profit_factor":wins/losses if losses else float("inf") if wins else 0,
            "note":"ETHUSD perpetual price-only EMA(9/21) + 15-bar breakout test; excludes fees, funding, slippage."}
