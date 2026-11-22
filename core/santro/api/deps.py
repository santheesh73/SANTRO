"""FastAPI dependencies: access to the wired :class:`~santro.services.Services`."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request
from starlette.requests import HTTPConnection

from santro.services import Services


def get_services(request: Request) -> Services:
    services: Services = request.app.state.services
    return services


def services_for(connection: HTTPConnection) -> Services:
    """Same as :func:`get_services` for WebSockets."""
    services: Services = connection.app.state.services
    return services


ServicesDep = Annotated[Services, Depends(get_services)]
