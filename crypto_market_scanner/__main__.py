"""Allow ``python -m crypto_market_scanner``."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
