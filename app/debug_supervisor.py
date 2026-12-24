"""Compatibility for the documented python -m app.debug_supervisor entry point."""

from runpy import run_module


if __name__ == "__main__":
    run_module("app.runtime.debug_supervisor", run_name="__main__")
