from delta_api import expiry_from_option_symbol, normalize_option_ticker

def test_expiry_parser():
    assert str(expiry_from_option_symbol("C-ETH-3000-271226")) == "2026-12-27"

def test_option_ticker_normalization():
    row={"symbol":"P-ETH-2500-271226","product_id":9,"close":"12.5","strike_price":"2500",
         "volume":"100","oi":"300","quotes":{"best_bid":"12","best_ask":"13"},
         "greeks":{"delta":"-0.4","gamma":"0.02"}}
    n=normalize_option_ticker(row)
    assert n["side"]=="PE" and n["strike"]==2500
    assert n["ltp"]==12.5 and n["gamma"]==0.02
