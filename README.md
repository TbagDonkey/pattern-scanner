# Pattern Scanner

Scans a crypto watchlist every 15 minutes on GitHub Actions and posts chart-pattern alerts to Discord.

- **Timeframes:** 15m, 30m, 1h, 2h, 4h, 12h, 1D, 2D, 3D, 1W, 1M. Each one is only rescanned when its candle closes.
- **Patterns:** double and triple tops/bottoms, head & shoulders and inverse H&S (with the cloned neckline), rectangles (ranges, with targets both ways), bull/bear flags and pennants (alert on the flag-line break), and regular RSI divergences (70/30).
- **🔥 Stacks:** combinations on the same coin, posted to #patterns-confirmed and listed at the top of LOG.md:
  - a flag or pennant in the direction of a confirmed reversal that hasn't reached its target (e.g. confirmed double bottom + bull flag);
  - a bear setup at the bottom of a live range (breakdown risk), or a bull setup at the top (breakout);
  - a reversal pattern at a range edge pointing back into the range;
  - a lower-timeframe reversal pattern in the pullback / 0.618–0.65 zone of a confirmed setup going the same way;
  - an opposite-direction pattern forming as a setup reaches its target.
- **Lifecycle alerts:** forming → **confirmed** (neckline broken) → **near target** (85% of the measured move) → target hit / invalidated (highs or right shoulder lost).
- **Cross-exchange confluence:** each alert shows how many exchanges and markets (perp and spot) show the same pattern, and which ones don't.
- **Flags:** 🔥 the pattern itself is an RSI divergence · ⚠️ counter-trend on that timeframe (12/25 EMA plus 200 EMA).
- **LOG.md:** rewritten every run with every live setup, so you can open it on your phone at any time.

## Stocks and indexes (kept separate)

Stock, index, commodity and FX perps (TSLA, SPY, gold…) are scanned with the same rules but never mixed with crypto: their alerts go to #tradfi, their board to #tradfi-setups, and they have their own `LOG_TRADFI.md` and `SETUPS_TRADFI.csv`. They're recognised from the exchange's own labels, with `screener → tradfi` in `config.yaml` as a backup list. Without those two webhooks nothing about them is posted. Set `tradfi → enabled: false` to stop scanning them.

## Live setups board (#setups in Discord)

Every live 2h+ setup with its entry zone, stop, target and R:R, grouped by timeframe (highest first, then closest to entry). The board is a few messages in its own channel that the bot **edits in place** every run, so it's always one up-to-date list rather than a new post every 15 minutes. 📍 IN ZONE = price is in the entry zone now. The same list is saved as `SETUPS.csv` in the repo.

- **Entry:** confirmed setups use the 0.618–0.65 of the move off the neckline (neckline retest until price has extended). Forming H&S use the cloned neckline (early entry). Forming double/triple tops use the neckline break. Unbroken ranges get a long line and a short line, entry on the break.
- **Stop:** 0.3% beyond the highs / right shoulder / opposite range edge (`sheet.stop_buffer_pct` in `config.yaml`).
- **Target:** measured move. Flags and pennants aren't listed on their own; 🔗 marks a setup that has one (or another pattern) stacked on it.
- Setups whose price is already through the stop or target drop off automatically.

**Setup:** create a channel called #setups (best made read-only for everyone but the webhook), add a webhook for it, and save its URL as the repo secret `DISCORD_WEBHOOK_SETUPS`. If you delete a board message, the bot reposts the whole board on the next run.

## Setup (about 10 minutes)

1. **Create a repo** on GitHub (public is recommended, see *Minutes* below) and upload everything in this folder, including the hidden `.github` folder.
2. **Discord webhooks:** in Discord, open Server settings → Integrations → Webhooks → New Webhook → pick the channel → Copy Webhook URL. Make one per channel.
3. **Add the secrets:** in the repo, open Settings → Secrets and variables → Actions → New repository secret:
   - `DISCORD_WEBHOOK_FORMING` → #patterns-forming (2h+ setups still forming)
   - `DISCORD_WEBHOOK_CONFIRMED` → #patterns-confirmed (neckline breaks, near target, target hit, invalidated)
   - `DISCORD_WEBHOOK_MOMENTUM` → #zones-momentum (15m/30m/1h setups and RSI divs tied to a live HTF setup)
   - `DISCORD_WEBHOOK_LOG` → #bot-log (venue status, errors, crashes, daily check-in)
   - `DISCORD_WEBHOOK_SETUPS` → #setups (live setups board with entry, stop and target, edited in place)
   - `DISCORD_WEBHOOK_TRADFI` → #tradfi (all stock / index / commodity alerts)
   - `DISCORD_WEBHOOK_TRADFI_SETUPS` → #tradfi-setups (their live setups board)
4. **Allow the workflow to save the log:** open Settings → Actions → General → Workflow permissions → **Read and write**.
5. **First run:** open the Actions tab → *Pattern scan* → Run workflow and tick **Scan every timeframe now**. The first message in Discord lists which exchanges GitHub's servers can reach.

After that it runs on its own every 15 minutes.

## Things to know

- **Geo-blocks:** GitHub runs on US servers. Bybit, Binance, OKX and possibly Hyperliquid refuse US connections, so on GitHub the scanner falls back to whichever venues answer (Bitget, Coinbase, Kraken and so on). The venue status message tells you which. On a UK machine (PC, Pi, VPS) everything works and Bybit becomes the primary again. Moving there is a single setting (see *Running at home*).
- **Watchlist:** Bybit USDT perps over 8M 24h volume, refreshed daily. If Bybit is unreachable, the next source in `config.yaml → screener` is used.
- **Low-timeframe noise control:** 15m/30m/1h setups only alert when they stack onto a higher-timeframe play (in its pullback zone, a flag in its direction, a reversal at its target, or at a range edge). RSI divs are labelled either *Entry confluence* (same direction as the HTF setup) or *Reversal at target* (opposite direction while the HTF setup is near its target).
- **First run:** existing setups are recorded quietly. Only events from the last few candles alert, so you don't get hundreds of old pings.
- **2D / 3D candles** are built from daily candles. If they don't line up with TradingView, change `anchors` in `config.yaml` by a day.
- **Minutes:** public repos get unlimited Actions minutes. Private repos get 2,000 a month, which isn't enough for a 15-minute schedule; on a private repo, change the cron to every 30 minutes and drop 15m.
- **Not yet:** wedges, POC and HTF S/R alerts, and the TradingView indexes (USDT.D, TOTAL, OTHERS).

## See it on TradingView

`tradingview/pattern_scanner.pine` draws the same setups with the same rules and defaults: legs, neckline, cloned neckline, flag lines, target, invalidation and live status labels. In TradingView on desktop or web, open Pine Editor → New → paste the file → Save → Add to chart. If you change a setting in `config.yaml`, change the matching input in the indicator so they stay in step.

It also draws the **trade plan** for every live setup, the same as the #setups board: entry zone box, stop (with the 0.3% buffer), target, an R:R label and a table of the chart's live setups. Every part has a toggle (plans per setup type, zone/SL/TP/label, fib levels, stop buffer, colours, table position), plus optional TradingView alerts when a setup confirms or price closes in an entry zone.

## Tuning

Everything is in `config.yaml`: pivot size, how equal tops must be (in ATR), minimum pattern height, H&S shoulder symmetry, rectangle tolerance, the near-target threshold, the confluence tolerance, and which patterns alert while forming.

## Running at home instead

```bash
pip install -r requirements.txt
export DISCORD_WEBHOOK_CONFIRMED=...   # plus _FORMING, _MOMENTUM, _LOG
python -m scanner.main            # one run; schedule it with cron or Task Scheduler every 15 min
python -m scanner.main --dry-run --all --coins BTC,ETH   # print alerts instead of posting
```

You can also keep GitHub as the scheduler but run the job on your own machine: add a *self-hosted runner* (Settings → Actions → Runners) and change `runs-on: ubuntu-latest` to `runs-on: self-hosted`. That puts the scanner on a UK IP with no other changes.

## Tests

```bash
python -m pytest -q tests                                                 # detector tests on synthetic charts
PYTHONPATH=tests/fake_ccxt:. python -m scanner.main --dry-run --all       # full offline run with simulated exchanges
```
