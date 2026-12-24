"""Compatibility for the documented python -m app.closed_room_target entry point."""

from runpy import run_module


if __name__ == "__main__":
    run_module("app.handler.closed_room_target", run_name="__main__")
