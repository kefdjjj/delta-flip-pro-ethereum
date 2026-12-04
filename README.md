# DELTA FLIP PRO — ETHEREUM EDITION

A separate Streamlit dashboard for Delta Exchange India ETH markets.

## Included
- ETHUSD perpetual futures market scanner.
- ETH call/put option-chain view, expiry selector and ATM CE/PE selection.
- DELTA FLIP PRO calculation on ETHUSD OHLCV candles.
- Breakout + volume + EMA confirmation.
- 1m/3m/5m/15m trend table, Supertrend and price-only historical backtest.
- Trend Stress / Heikin Ashi engulfing approximation and regression correlation.
- NR7 breakout monitor.
- Manual approval log.
- Public WebSocket for ETHUSD and selected ETH option candles/tickers.
- Read-only: no order placement, edit, cancellation or account endpoints.

## Delta Exchange API details
- India REST: `https://api.india.delta.exchange`
- India public WebSocket: `wss://public-socket.india.delta.exchange`
- ETH perpetual symbol: `ETHUSD`
- Option chain uses `GET /v2/tickers?contract_types=call_options,put_options&underlying_asset_symbols=ETH&expiry_date=DD-MM-YYYY`.
- Historical candles use `GET /v2/history/candles` with `symbol`, `resolution`, `start`, and `end`.
- Public market data does not require an API key.

The app uses the India API host. If your Delta account is on Delta Global rather than Delta India, do not use these credentials/host interchangeably; the API environments differ.

## Run locally
1. Extract the ZIP.
2. Install Python 3.10+.
3. Run `start.bat` on Windows, or:
   ```bash
   python -m pip install -r requirements.txt
   python -m streamlit run app.py
   ```
4. No API key is required for this public-data dashboard.

## Deploy
Upload the project to a GitHub repository and deploy `app.py` with Streamlit Community Cloud. The app is read-only and uses public endpoints.

## Important data / strategy notes
- ETHUSD perpetual OHLCV is exchange candle data from Delta. Delta Flip's directional delta is an estimate from candle close location and OHLCV, not true bid/ask aggressor delta.
- The Delta public WebSocket `candlestick_1m` channel updates candle OHLCV; app only uses completed one-minute candles for strategy calculations.
- Option chain data is obtained from the public ticker endpoint; selected option candles use their own option symbols and are subscribed to on the public WebSocket.
- NR7 uses the prior completed candle as the setup bar if it is the narrowest range in the latest seven-bar window; the next completed close must break the range.
- Backtest is price-only ETHUSD perpetual EMA(9/21) + 15-bar breakout, ATR stop and 2R target. It excludes fees, funding, slippage and latency; it is not a performance guarantee.
- GEX is gamma × open interest as a simple exposure proxy; it is not dealer positioning.
- Manual approval only. No trading API calls are implemented.
- Digital asset derivatives and leverage carry substantial risk. Test on demo / paper workflow before making decisions.

- Added SQLite candle persistence for ETHUSD and selected ETH option symbols. This persists while the deployment filesystem is retained; hosted app filesystems may be ephemeral on rebuild/redeploy.
