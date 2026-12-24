"""Compatibility for the documented python -m app.internal_draft entry point."""

from runpy import run_module


if __name__ == "__main__":
    run_module("app.handler.internal_draft", run_name="__main__")
