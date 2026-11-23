"""Tool servers. Every ``<name>_server.py`` module here is discovered by
:mod:`santro.tools.registry` and run as an MCP stdio subprocess (``python -m``).

Owners (contract §12): ``fs``, ``shell``, ``browser``, ``github``, ``google`` — Claude Code;
``notes``, ``media``, ``web``, ``apps`` (+ their ``_os`` adapters) — Codex.
"""
