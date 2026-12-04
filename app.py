import os, time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import pandas as pd
import streamlit as st
from streamlit_autorefresh import st_autorefresh

from delta_api import DeltaIndiaAPI, DeltaAPIError, normalize_option_ticker, expiry_from_option_symbol
from delta_ws import DeltaPublicFeed
from indicators import clean_bars, delta_flip, nr7, nr7_multi_timeframe, tsq_ha, multi_timeframe, supertrend, backtest_ema_breakout
from storage import CandleStore

IST=ZoneInfo("Asia/Kolkata")
st.set_page_config(page_title="DELTA FLIP PRO | ETHEREUM",layout="wide")
st.title("DELTA FLIP PRO — ETHEREUM")
st.caption("ETHUSD perpetual + ETH call/put options • Delta Exchange India API • Manual approval only")

with st.sidebar:
    st.header("Delta Exchange connection")
    st.caption("Public market data does not require API credentials. No order-placement functions are included.")
    refresh=st.select_slider("Dashboard refresh (seconds)",options=[2,3,5,8,10],value=3)
    history_bars=st.select_slider("Historical candles",options=[300,500,800,1200,1500],value=800)
    st.divider()
    st.header("Signal settings")
    ema_len=st.number_input("Trend EMA",100,500,200,10)
    delta_len=st.number_input("Delta smoothing",2,50,14)
    delta_threshold=st.number_input("Delta flip threshold (%)",1.0,50.0,10.0,1.0)
    volume_mult=st.number_input("Volume multiplier",0.1,5.0,1.0,0.1)
    atr_len=st.number_input("ATR length",2,50,14)
    sl_mult=st.number_input("Stop ATR multiplier",0.5,5.0,1.5,0.1)
    nr7_buffer=st.number_input("NR7 breakout buffer (%)",0.0,1.0,0.05,0.05)
    min_score=st.slider("Manual setup score threshold",50,100,75,5)
    max_option_spread=st.slider("Maximum option bid/ask spread (%)",2,50,20,1)
    option_sl_pct=st.slider("Option premium stop loss (%)",5,60,25,5)
    st.warning("Manual execution only. This dashboard never submits, edits or cancels orders.")

st_autorefresh(interval=int(refresh*1000),key="eth_refresh")

@st.cache_resource
def api_resource():
    return DeltaIndiaAPI()

@st.cache_data(ttl=60,show_spinner=False)
def get_history(symbol, bars):
    return api_resource().candles(symbol,"1m",int(bars))

@st.cache_data(ttl=10,show_spinner=False)
def get_option_expiry_rows():
    return api_resource().eth_option_tickers()

api=api_resource()
now=datetime.now(IST)
st.caption(f"India time: {now:%d %b %Y %H:%M:%S} IST | refresh {refresh}s | execution: MANUAL")

# Market ticker and option expiries
api_error=None
try:
    ticker=api.ticker("ETHUSD")
except Exception as exc:
    ticker={}; api_error=str(exc)

try:
    raw_expiry_rows=get_option_expiry_rows()
    expiry_dates=sorted({d for row in raw_expiry_rows if (d:=expiry_from_option_symbol(row.get("symbol"))) and d>=now.date()})
except Exception as exc:
    raw_expiry_rows=[]; expiry_dates=[]; api_error=api_error or str(exc)

if not expiry_dates:
    expiry_dates=[]

default_expiry=expiry_dates[0] if expiry_dates else None
with st.sidebar:
    expiry_choice=st.selectbox("ETH options expiry",options=expiry_dates,
        index=0 if expiry_dates else None,format_func=lambda d:d.strftime("%d-%m-%Y") if d else "No expiry available",
        disabled=not bool(expiry_dates))

chain_rows=[]
chain_error=None
if expiry_choice:
    try:
        chain_rows=api.option_chain(expiry_choice.strftime("%d-%m-%Y"))
    except Exception as exc:
        chain_error=str(exc)

chain=[normalize_option_ticker(r) for r in chain_rows]
chain=[r for r in chain if r["side"] in ("CE","PE") and r["strike"]>0]
spot=float(ticker.get("spot_price") or ticker.get("close") or (chain[0]["spot_price"] if chain else 0) or 0)
if spot<=0 and chain:
    spot=next((x["spot_price"] for x in chain if x["spot_price"]>0),0)

def select_atm(side):
    candidates=[r for r in chain if r["side"]==side and r["ltp"]>0]
    if not candidates or spot<=0:return None
    return sorted(candidates,key=lambda r:(abs(r["strike"]-spot),-r["volume"]))[0]

ce=select_atm("CE"); pe=select_atm("PE")
symbols=["ETHUSD"]+[x["symbol"] for x in (ce,pe) if x]
feed_key="|".join(sorted(set(symbols)))

@st.cache_resource
def feed_resource(key):
    syms=key.split("|")
    f=DeltaPublicFeed(syms); f.start(); return f

feed=feed_resource(feed_key)
feed_state=feed.snapshot()
if "eth_candle_store" not in st.session_state:
    st.session_state.eth_candle_store = CandleStore(os.getenv("ETH_CANDLE_DB","data/eth_delta_candles.sqlite3"))

# Build completed candle frames from historical REST + latest WS candle.
@st.cache_data(ttl=90,show_spinner=False)
def _empty_history():
    return pd.DataFrame(columns=["time","open","high","low","close","volume"])

def candles_for(symbol):
    try:
        hist=get_history(symbol,int(history_bars))
    except Exception:
        hist=_empty_history()
    store=st.session_state.eth_candle_store
    if hist is not None and not hist.empty:
        hist=hist.copy()
        hist["source"]="historical"
        store.upsert(symbol,hist)
    wsrows=feed_state.get("candle_history",{}).get(symbol,[])
    if wsrows:
        store.upsert(symbol,pd.DataFrame(wsrows))
    d=store.load(symbol,limit=3000)
    if d.empty and hist is not None:
        d=hist.copy()
    if d.empty:return d
    # Keep last bar only if websocket timestamp shows it has completed; live candle is excluded from closed-bar signals.
    current_minute=pd.Timestamp.now(tz="Asia/Kolkata").floor("min")
    d=d[d.time<current_minute]
    return d.reset_index(drop=True)

eth_bars=candles_for("ETHUSD")
option_frames={}
for opt in (ce,pe):
    if opt:
        option_frames[opt["symbol"]]=candles_for(opt["symbol"])

# Map the confirmed ETHUSD direction to the matching option side.
# BUY on ETHUSD -> BUY CE; SELL on ETHUSD -> BUY PE.
underlying_signal = delta_flip(
    eth_bars, int(delta_len), float(delta_threshold), int(ema_len),
    20, float(volume_mult), int(atr_len), float(sl_mult)
)

def build_option_buy_plan(opt, label):
    if not opt:
        return {"status": "WAIT", "reason": f"No usable {label} contract found for the selected expiry."}
    bid = float(opt.get("bid") or 0)
    ask = float(opt.get("ask") or 0)
    ltp = float(opt.get("ltp") or 0)
    if bid <= 0 or ask <= 0 or ask < bid:
        return {"status": "WAIT", "reason": f"{label} quote is incomplete (valid bid and ask are required)."}
    mid = (bid + ask) / 2
    spread_pct = ((ask - bid) / mid * 100) if mid > 0 else 999
    if spread_pct > float(max_option_spread):
        return {"status": "WAIT", "reason": f"{label} spread {spread_pct:.1f}% exceeds your {max_option_spread}% limit."}
    entry = ask  # Conservative manual-buy reference: displayed ask, not last trade.
    risk = entry * float(option_sl_pct) / 100
    if risk <= 0:
        return {"status": "WAIT", "reason": f"{label} premium is not valid."}
    return {
        "status": "READY",
        "contract": opt["symbol"],
        "side": label,
        "strike": float(opt["strike"]),
        "ltp": ltp,
        "bid": bid,
        "ask": ask,
        "spread_pct": spread_pct,
        "entry": entry,
        "sl": max(0.0, entry - risk),
        "t1": entry + risk,
        "t2": entry + 2 * risk,
        "t3": entry + 3 * risk,
        "reason": "Underlying direction confirmed; selected option has a valid quote within the spread limit."
    }

option_recommendation = None
if underlying_signal.get("ready") and underlying_signal.get("signal") == "BUY":
    option_recommendation = build_option_buy_plan(ce, "CE")
    option_recommendation["recommendation"] = "BUY CE"
elif underlying_signal.get("ready") and underlying_signal.get("signal") == "SELL":
    option_recommendation = build_option_buy_plan(pe, "PE")
    option_recommendation["recommendation"] = "BUY PE"
else:
    option_recommendation = {
        "status": "WAIT",
        "recommendation": "WAIT",
        "reason": underlying_signal.get("reason", "Waiting for a confirmed ETHUSD direction.")
    }

# Metrics
last_price=float(feed_state["tickers"].get("ETHUSD",{}).get("c") or ticker.get("close") or ticker.get("spot_price") or (eth_bars.close.iloc[-1] if not eth_bars.empty else 0))
mark_price=float(ticker.get("mark_price") or 0)
oi_eth=ticker.get("oi")
funding=None

tabs=st.tabs(["Live scanner","ETH option chain","DELTA FLIP PRO","V4 confirmation","V5 MTF & backtest","TSQ / HA monitor","NR7 breakout","Manual approval log","Setup & diagnostics"])

with tabs[0]:
    st.subheader("ETHUSD Perpetual — live market scanner")
    m1,m2,m3,m4=st.columns(4)
    m1.metric("ETHUSD last",f"${last_price:,.2f}" if last_price else "N/A")
    m2.metric("Mark price",f"${mark_price:,.2f}" if mark_price else "N/A")
    m3.metric("24h change",f"{ticker.get('ltp_change_24h','N/A')}%" if ticker else "N/A")
    m4.metric("Open interest",f"{float(oi_eth):,.0f}" if oi_eth not in (None,"") else "N/A")
    st.caption(f"Public WebSocket: {feed_state['status']} | Last WS message: {feed_state['last_message'] or 'waiting'}")
    if api_error: st.warning(f"Market-data note: {api_error}")
    if chain_error: st.error(f"ETH option-chain error: {chain_error}")
    if eth_bars.empty:
        st.info("Waiting for ETHUSD historical candles.")
    else:
        st.line_chart(eth_bars.set_index("time")[["close"]].tail(250),height=260)
        st.dataframe(eth_bars.tail(10),use_container_width=True,hide_index=True)
    st.markdown("### ATM option contracts")
    c1,c2=st.columns(2)
    for col,label,opt in ((c1,"ETH CALL (CE)",ce),(c2,"ETH PUT (PE)",pe)):
        with col:
            st.markdown(f"**{label}**")
            if opt:
                st.metric(opt["symbol"],f"${opt['ltp']:,.4f}",f"OI {opt['oi']:,.0f}")
                st.write(f"Strike ${opt['strike']:,.0f} | Bid ${opt['bid']:,.4f} | Ask ${opt['ask']:,.4f}")
            else: st.info("No liquid ATM contract found.")

    st.markdown("### OPTION BUY SIGNAL — CE / PE")
    if option_recommendation and option_recommendation.get("status") == "READY":
        rec = option_recommendation
        st.success(f"MANUAL {rec['recommendation']} — {rec['contract']}")
        q1, q2, q3, q4 = st.columns(4)
        q1.metric("Option LTP", f"${rec['ltp']:,.4f}")
        q2.metric("Buy reference (Ask)", f"${rec['entry']:,.4f}")
        q3.metric("Bid / Ask spread", f"{rec['spread_pct']:.2f}%")
        q4.metric("Strike", f"${rec['strike']:,.2f}")
        st.write(
            f"**Contract:** {rec['contract']}  |  **Entry:** ${rec['entry']:,.4f}  |  "
            f"**SL:** ${rec['sl']:,.4f}  |  **T1:** ${rec['t1']:,.4f}  |  "
            f"**T2:** ${rec['t2']:,.4f}  |  **T3:** ${rec['t3']:,.4f}"
        )
        st.caption(rec["reason"])
    else:
        st.info(f"{option_recommendation.get('recommendation', 'WAIT')}: {option_recommendation.get('reason', 'No confirmed option setup.')}")
    st.caption(
        "Option recommendation is derived from the ETHUSD perpetual DELTA FLIP direction. "
        "Premium SL/targets use the configured percentage-risk model, not an option-premium ATR. "
        "Check liquidity and quotes before manually approving a trade."
    )

with tabs[1]:
    st.subheader("ETH options chain — Delta Exchange")
    st.caption("Chain values are public Delta ticker snapshots; verify contract liquidity, quote age and tick size before any decision.")
    if chain:
        df=pd.DataFrame(chain)
        df["spread_pct"]=((df.ask-df.bid)/((df.ask+df.bid)/2).replace(0,pd.NA)*100).fillna(0)
        df["gamma_oi_proxy"]=df.gamma*df.oi
        cols=["symbol","side","strike","ltp","mark_price","bid","ask","spread_pct","volume","oi","delta","gamma","theta","vega","iv","gamma_oi_proxy"]
        st.dataframe(df[cols].sort_values(["strike","side"]),use_container_width=True,hide_index=True)
        st.caption("Gamma × OI is a simple exposure proxy, not dealer positioning or true market-maker GEX.")
    else: st.info("No ETH options returned for the selected expiry.")

with tabs[2]:
    st.subheader("DELTA FLIP PRO — ETHUSD")
    result=delta_flip(eth_bars,int(delta_len),float(delta_threshold),int(ema_len),20,float(volume_mult),int(atr_len),float(sl_mult))
    if result["ready"]:
        st.metric("Signal",result["signal"],f"Delta estimate {result['delta_pct']:.1f}%")
        st.write(f"Close ${result['close']:,.2f} | EMA {result['ema']:,.2f} | Volume {result['volume']:,.2f} | ATR {result['atr']:,.2f}")
        if result["entry"] is not None:
            st.write(f"Entry ${result['entry']:,.2f} | SL ${result['sl']:,.2f} | T1 ${result['t1']:,.2f} | T2 ${result['t2']:,.2f} | T3 ${result['t3']:,.2f}")
        st.caption(result["reason"])
    else: st.info(result["reason"])

with tabs[3]:
    st.subheader("V4 — ETH breakout + momentum confirmation")
    if len(eth_bars)>=30:
        last=eth_bars.iloc[-1]; prior=eth_bars.iloc[-21:-1]
        resistance=float(prior.high.max()); support=float(prior.low.min())
        volavg=float(eth_bars.volume.rolling(20).mean().iloc[-1] or 0)
        side="BUY" if last.close>resistance else ("SELL" if last.close<support else "WAIT")
        volume_ok=volavg>0 and last.volume>=volavg*volume_mult
        trend="BUY" if last.close>eth_bars.close.ewm(span=ema_len,adjust=False).mean().iloc[-1] else "SELL"
        score=(35 if side!="WAIT" else 0)+(25 if volume_ok else 0)+(25 if side==trend else 0)+(15 if abs(last.close-last.open)>0 else 0)
        st.metric("Breakout",side,f"Rule score {score}/100")
        st.write(f"Resistance ${resistance:,.2f} | Support ${support:,.2f} | Volume confirmation: {'YES' if volume_ok else 'NO'}")
        if side!="WAIT" and score>=min_score:
            risk=float((eth_bars.high-eth_bars.low).tail(14).mean())
            entry=float(last.close); sl=entry-risk*sl_mult if side=="BUY" else entry+risk*sl_mult
            r=abs(entry-sl)
            st.success(f"Manual {side} setup — score {score}/100")
            st.write(f"Entry ${entry:,.2f} | SL ${sl:,.2f} | T1 ${entry+(r if side=='BUY' else -r):,.2f} | T2 ${entry+(2*r if side=='BUY' else -2*r):,.2f} | T3 ${entry+(3*r if side=='BUY' else -3*r):,.2f}")
        else: st.info("No qualified breakout setup.")
    else: st.info("Waiting for at least 30 completed ETHUSD candles.")

with tabs[4]:
    st.subheader("V5 — Multi-timeframe & backtest")
    if not eth_bars.empty:
        st.dataframe(pd.DataFrame(multi_timeframe(eth_bars)),use_container_width=True,hide_index=True)
        st.write("**Supertrend (10, 3)**")
        st.json(supertrend(eth_bars))
        bt=backtest_ema_breakout(eth_bars)
        a,b,c,d=st.columns(4)
        a.metric("Trades",bt["trades"])
        b.metric("Win rate",f"{bt['win_rate']:.1f}%" if bt.get("win_rate") is not None else "N/A")
        c.metric("Net R",f"{bt['net_r']:.2f}R")
        pf=bt.get("profit_factor")
        d.metric("Profit factor","∞" if pf==float("inf") else f"{pf:.2f}" if pf is not None else "N/A")
        st.caption(bt["note"])
    else: st.info("Waiting for historical candles.")

with tabs[5]:
    st.subheader("TSQ / Heikin Ashi Engulfing — ETH")
    tsq=tsq_ha(eth_bars)
    if tsq["ready"]:
        a,b,c=st.columns(3)
        a.metric("Trend",tsq["trend"])
        b.metric("Stress Z",f"{tsq['stress_z']:.2f}")
        c.metric("Regression Pearson R",f"{tsq['pearson_r']:.2f}")
        st.write(f"HA bullish engulfing: {'YES' if tsq['ha_bullish'] else 'NO'} | HA bearish engulfing: {'YES' if tsq['ha_bearish'] else 'NO'}")
        st.write(f"Buyer exhaustion: {'YES' if tsq['buyer_exhaustion'] else 'NO'} | Seller exhaustion: {'YES' if tsq['seller_exhaustion'] else 'NO'}")
    else: st.info(tsq["reason"])

with tabs[6]:
    st.subheader("NR7 PRO — Multi-timeframe ETHUSD breakout")
    st.caption(
        "Independent NR7 calculations on completed 1m, 3m, 5m and 15m candles. "
        "Higher timeframes are resampled from the 1-minute historical feed."
    )
    nr7_results = nr7_multi_timeframe(
        eth_bars, float(nr7_buffer), timeframes=(1, 3, 5, 15)
    )
    summary_rows = []
    for item in nr7_results:
        tf, result = item["timeframe"], item["result"]
        summary_rows.append({
            "Timeframe": tf,
            "Status": ("READY" if result.get("ready") and result.get("is_nr7")
                       else "NO NR7" if result.get("ready") else "WARMING"),
            "Signal": result.get("signal", "WAIT"),
            "Setup High": result.get("setup_high"),
            "Setup Low": result.get("setup_low"),
            "Last Close": result.get("close"),
        })
    st.dataframe(pd.DataFrame(summary_rows), use_container_width=True, hide_index=True)

    for item in nr7_results:
        tf, result = item["timeframe"], item["result"]
        with st.expander(f"{tf} NR7 details", expanded=(tf == "5m")):
            if not result.get("ready"):
                st.info(
                    f"{tf}: need {result.get('required', 9)} completed candles; "
                    f"received {result.get('bars', 0)}."
                )
                continue
            a, b, c = st.columns(3)
            a.metric("NR7 setup", "ACTIVE" if result.get("is_nr7") else "INACTIVE")
            b.metric("Signal", result.get("signal", "WAIT"))
            c.metric("Breakout close", f"${result.get('close', 0):,.2f}")
            st.write(
                f"NR7 high **${result['setup_high']:,.2f}** | "
                f"NR7 low **${result['setup_low']:,.2f}**"
            )
            if result.get("signal") == "BUY" and result.get("entry") is not None:
                st.success(f"Manual bullish NR7 breakout confirmed on {tf}")
                st.write(
                    f"Entry ${result['entry']:,.2f} | SL ${result['sl']:,.2f} | "
                    f"T1 ${result['t1']:,.2f} | T2 ${result['t2']:,.2f} | "
                    f"T3 ${result['t3']:,.2f}"
                )
            elif result.get("signal") == "BREAKDOWN":
                st.warning(f"{tf}: close below NR7 low — bearish breakdown / avoid long.")
            else:
                st.caption(result.get("reason", "No completed NR7 breakout."))

    st.info(
        "15m = broader setup context; 5m = primary breakout; "
        "3m = earlier confirmation; 1m = fast/scalp signal. "
        "A BUY is an ETHUSD underlying signal, not an automatic option order."
    )

with tabs[7]:
    st.subheader("Manual approval log")
    if "eth_approval_log" not in st.session_state: st.session_state.eth_approval_log=[]
    pending=[]
    if eth_bars.shape[0]:
        for label,signal in [
            ("DELTA FLIP",delta_flip(eth_bars,int(delta_len),float(delta_threshold),int(ema_len),20,float(volume_mult),int(atr_len),float(sl_mult))),
            ("NR7 1m",nr7_multi_timeframe(eth_bars,float(nr7_buffer),(1,))[0]["result"]),
            ("NR7 3m",nr7_multi_timeframe(eth_bars,float(nr7_buffer),(3,))[0]["result"]),
            ("NR7 5m",nr7_multi_timeframe(eth_bars,float(nr7_buffer),(5,))[0]["result"]),
            ("NR7 15m",nr7_multi_timeframe(eth_bars,float(nr7_buffer),(15,))[0]["result"]),
        ]:
            if signal.get("signal") in ("BUY","BUY OPTION"):
                pending.append({"strategy":label,"signal":signal["signal"],"entry":signal.get("entry"),"sl":signal.get("sl"),"t1":signal.get("t1"),"t2":signal.get("t2"),"t3":signal.get("t3")})
    if pending:
        for p in pending:
            st.write(p)
            x,y=st.columns(2)
            if x.button(f"Approve {p['strategy']}",key=f"approve_{p['strategy']}"):
                st.session_state.eth_approval_log.append({**p,"decision":"APPROVED","time":now.isoformat()})
            if y.button(f"Reject {p['strategy']}",key=f"reject_{p['strategy']}"):
                st.session_state.eth_approval_log.append({**p,"decision":"REJECTED","time":now.isoformat()})
    else: st.info("No current BUY ideas awaiting manual approval.")
    if st.session_state.eth_approval_log:
        st.dataframe(pd.DataFrame(st.session_state.eth_approval_log),use_container_width=True,hide_index=True)

with tabs[8]:
    st.subheader("Setup & diagnostics")
    st.write("REST base URL: https://api.india.delta.exchange")
    st.write("Public WebSocket: wss://public-socket.india.delta.exchange")
    st.write(f"WebSocket status: {feed_state['status']}")
    st.write(f"Subscribed symbols: {symbols}")
    st.write(f"ETHUSD historical candles: {len(eth_bars)} (1-minute source)")
    st.write("NR7 timeframes: 1m, 3m, 5m, 15m (independently resampled)")
    st.write(f"ETH option contracts in selected chain: {len(chain)}")
    st.write(f"Selected expiry: {expiry_choice}")
    st.write(f"Underlying DELTA FLIP: {underlying_signal.get('signal', 'WAIT')}")
    st.write(f"Option recommendation: {option_recommendation.get('recommendation', 'WAIT')}")
    st.write(f"Maximum option spread: {max_option_spread}%")
    if feed_state["last_error"]: st.error(feed_state["last_error"])
    if api_error: st.error(api_error)
    if chain_error: st.error(chain_error)
    st.info("All market-data endpoints used by this app are public. API key/secret are not needed for this read-only dashboard.")
    st.caption("Signals require completed candles. Stale or missing data is shown as WAIT. No order API is called.")
