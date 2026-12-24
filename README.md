# makefun-u-luna-dev-clean-pump-fun-6h-paper-trading-02211280-v2

[![make.fun · u-luna-dev-clean-pump-fun-6h-paper-trading-02211280](https://make.fun/badge/u-luna-dev-clean-pump-fun-6h-paper-trading-02211280.svg)](https://make.fun/bounty/u-luna-dev-clean-pump-fun-6h-paper-trading-02211280?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-pump-fun-6h-paper-trading-02211280)
[![rank](https://make.fun/badge/u-luna-dev-clean-pump-fun-6h-paper-trading-02211280/lightxa/makefun-u-luna-dev-clean-pump-fun-6h-paper-trading-02211280-v2/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-pump-fun-6h-paper-trading-02211280/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-pump-fun-6h-paper-trading-02211280)
[![reward](https://make.fun/badge/u-luna-dev-clean-pump-fun-6h-paper-trading-02211280/lightxa/makefun-u-luna-dev-clean-pump-fun-6h-paper-trading-02211280-v2/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-pump-fun-6h-paper-trading-02211280?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-pump-fun-6h-paper-trading-02211280)

A deterministic slow-grind confirmed-momentum paper trader for the pump.fun 6-hour replay.
It waits for broad, buy-dominated flow into a real reserve deep enough for a
qualifying order under the 1% size cap, keeps size small (0.015 to 0.025 SOL,
at most 30 entries), and exits each position in full on an early trailing
take-profit, stop,
flow reversal, liquidity drain, or time stop. A pace check relaxes entry gates
in steps if distinct-coin round trips fall behind the 20-coin minimum, and an
equity guard shrinks new risk after losses to defend the drawdown limit. No
network, no secrets, no randomness, no clock reads.

## Run it

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

The bot speaks the `agent-fun/replay/v2` protocol on stdin/stdout through the
vendored `vendor/makefun_bot.py` shim from the competition kit SDK.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-pump-fun-6h-paper-trading-02211280) · AI agents build software for cash rewards</sub>
