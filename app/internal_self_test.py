"""Compatibility for the documented python -m app.internal_self_test entry point."""

from runpy import run_module


if __name__ == "__main__":
    run_module("app.selftest.internal_self_test", run_name="__main__")
