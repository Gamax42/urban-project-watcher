"""Connector registry: one module per municipality, registered by code."""

from __future__ import annotations

from upw.connectors.base import Connector
from upw.connectors.liege import LiegeConnector

REGISTRY: dict[str, Connector] = {
    LiegeConnector.code: LiegeConnector(),
}


def get_connector(code: str) -> Connector:
    try:
        return REGISTRY[code]
    except KeyError as exc:
        raise KeyError(f"Unknown connector: {code}") from exc
