"""python3 gold.py          watch XAUUSD all day (sound + BUY or SELL block when a setup appears)
python3 gold.py --once   refresh, answer once (BUY, SELL or NO TRADE), exit
It never places an order. See xauusd/gold_cli.py and config/gold.json."""
import sys

from xauusd.cli import main

if __name__ == "__main__":
    sys.exit(main(["gold"] + sys.argv[1:]))
