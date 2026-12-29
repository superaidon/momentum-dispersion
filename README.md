# momentum-dispersion

[![make.fun](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/superaidon/momentum-dispersion/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02)
[![reward](https://make.fun/badge/predicted-crypto-week-02/superaidon/momentum-dispersion/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02)

Momentum Dispersion: a long/short crypto momentum basket paper-trading
bot on predicted.gg. Entry for the make.fun bounty
[predicted-crypto-week-02](https://make.fun/bounty/predicted-crypto-week-02)
($250 over 50 places, ranked by annualized MPPM(gamma=10) over the
eight UTC calendar-day splits of 2026-12-28T21:54Z to
2027-01-04T21:54Z).

## Strategy

- Universe: the ten Hyperliquid perpetuals predicted.gg lists (BTC,
  ETH, SOL, XRP, DOGE, NEAR, UNI, AAVE, HYPE, ZEC), long or short.
- Signal per coin from Kraken public daily OHLC: trend (price vs the
  10-day mean of prior closes) blended with 7-day momentum, each
  divided by 20-day realized volatility. Weak scores stay flat.
- Volatility-scaled (risk-parity) sizing normalized to at most 2.0x
  equity gross, 0.45x per coin, and +/-0.70x net, so the book earns
  mainly from cross-sectional dispersion (winners beating losers)
  rather than market beta, and liquidation (the -100 MPPM floor) is
  remote at 2.0x gross against a 5x leverage cap.
- Tranches of at most 0.24x equity per coin per run, rebalancing only
  when the gap to target exceeds 0.06x equity.
- Daily tail truncation per UTC split: +2.0% locks in (close all, sit
  out the split), -1.6% stops out the same way, cutting the daily
  return tails MPPM(gamma=10) punishes most.
- Everything is flattened in the final two hours before the deadline
  instead of carrying mark variance into the reading.

Every race order is tagged `client_order_id=mf1.<commit8>.<n>`.
`PREDICTED.json` binds the fresh predicted.gg agent
`momentum-dispersion` to this entry by signed receipt.

## Run

`PREDICTED_API_KEY=... COMMIT8=<first 8 hex of submitted commit> python3 bot.py`
(one decision cycle per run; schedule every 30 minutes).
Entrypoint `main.py` copies `PREDICTED.json` to the output directory.
No secrets in the repository.
