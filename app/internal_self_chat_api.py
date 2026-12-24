"""Compatibility for the documented python -m app.internal_self_chat_api entry point."""

from runpy import run_module


if __name__ == "__main__":
    run_module("app.selftest.internal_self_chat_api", run_name="__main__")
