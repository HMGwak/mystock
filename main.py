"""Thin entry point delegating to mystock.presentation.cli:main."""

from mystock.presentation.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
