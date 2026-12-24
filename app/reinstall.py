"""Compatibility for the documented python -m app.reinstall entry point."""

from runpy import run_module


if __name__ == "__main__":
    run_module("app.install.reinstall", run_name="__main__")
