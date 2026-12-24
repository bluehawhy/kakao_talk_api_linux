"""Compatibility for the documented python -m app.named_chat entry point."""

from runpy import run_module


if __name__ == "__main__":
    run_module("app.handler.named_chat", run_name="__main__")
