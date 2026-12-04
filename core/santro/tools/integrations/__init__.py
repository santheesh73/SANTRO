"""Async API clients for external services, shared by tool servers and (P9) watchers.

They speak plain HTTPS through an ``httpx.AsyncClient`` the caller owns, take credentials from
:mod:`santro.config.secrets`, and raise :class:`~santro.tools.sdk.ToolError` with contract codes.
"""
