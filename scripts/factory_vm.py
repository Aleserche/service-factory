#!/usr/bin/env python3
"""Workstation CLI entry point for the Docker VM runner wrapper."""

from __future__ import annotations

from service_factory.vm_runner import main

if __name__ == "__main__":
    raise SystemExit(main())
