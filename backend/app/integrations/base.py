"""Base protocols and registry for reusable external integrations."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Protocol, runtime_checkable


class IntegrationReadiness(str, Enum):
    """Honest operational readiness of an external integration."""

    READY = "ready"
    CONFIGURED_AWAITING_CREDENTIALS = "configured_awaiting_credentials"
    FOUNDATION_ONLY = "foundation_only"
    DISABLED = "disabled"


@dataclass(frozen=True)
class IntegrationStatus:
    """Sanitized status descriptor returned by /api/v1/integrations/status."""

    integration_id: str
    display_name: str
    category: str
    readiness: IntegrationReadiness
    enabled: bool
    summary: str
    capabilities: List[str] = field(default_factory=list)
    missing_configuration: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "integration_id": self.integration_id,
            "display_name": self.display_name,
            "category": self.category,
            "readiness": self.readiness.value,
            "enabled": self.enabled,
            "summary": self.summary,
            "capabilities": list(self.capabilities),
            "missing_configuration": list(self.missing_configuration),
        }


@runtime_checkable
class IntegrationConnector(Protocol):
    """Common contract for all CodeDNA external integrations."""

    integration_id: str
    display_name: str
    category: str

    def get_status(self) -> IntegrationStatus:
        """Return honest, secret-free readiness and capability status."""
        ...


class IntegrationRegistry:
    """Registry of available external integration connectors."""

    def __init__(self) -> None:
        self._connectors: Dict[str, IntegrationConnector] = {}

    def register(self, connector: IntegrationConnector) -> None:
        if connector.integration_id in self._connectors:
            raise ValueError(f"Duplicate integration_id: {connector.integration_id}")
        self._connectors[connector.integration_id] = connector

    def get(self, integration_id: str) -> IntegrationConnector | None:
        return self._connectors.get(integration_id)

    def list_statuses(self) -> List[Dict[str, Any]]:
        return [
            connector.get_status().as_dict()
            for connector in self._connectors.values()
        ]
