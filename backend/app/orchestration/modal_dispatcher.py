"""Durable, VM-independent Modal consumer trigger adapters.

Ensures `EXECUTION_PROVIDER=modal` never falsely acknowledges queued jobs without
an actual durable execution handoff (H1):
  - `AzureContainerAppsJobTrigger`: starts an Azure Container Apps Job via ARM REST API
    using Managed Identity (runs `scripts/modal_job_consumer.py --local-engine` outside the
    backend HTTP process and scales to zero when the queue is drained).
  - `WebhookModalConsumerTrigger`: dispatches an authenticated opaque trigger to an
    external durable consumer endpoint.
  - Fail-closed `UnconfiguredModalConsumerTrigger`: raises `ModalConsumerUnavailableError`
    when `EXECUTION_PROVIDER=modal` is enabled without a durable consumer target.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from backend.app.config.settings import Settings, settings as default_settings

ARM_API_VERSION = "2024-03-01"
AZURE_IMDS_TOKEN_URL = "http://169.254.169.254/metadata/identity/oauth2/token"


class ModalConsumerUnavailableError(RuntimeError):
    """Raised when Modal execution is selected without a working durable consumer trigger."""


@dataclass(frozen=True)
class ConsumerTriggerResult:
    triggered: bool
    trigger_mode: str
    execution_id: str | None = None
    detail: str = ""


class ModalConsumerTrigger(Protocol):
    def trigger_consumer(self, *, job_id: str) -> ConsumerTriggerResult: ...


class UnconfiguredModalConsumerTrigger:
    """Fail-closed trigger used when Modal mode has no configured durable consumer."""

    def trigger_consumer(self, *, job_id: str) -> ConsumerTriggerResult:
        raise ModalConsumerUnavailableError(
            "MODAL_CONSUMER_TRIGGER_MODE is not configured. Configure 'azure_aca_job' "
            "(AZURE_MODAL_CONSUMER_JOB_NAME) or 'webhook' (MODAL_CONSUMER_WEBHOOK_URL) "
            "before accepting Modal validation jobs."
        )


class AzureContainerAppsJobTrigger:
    """Starts an Azure Container Apps Job execution via ARM Managed Identity."""

    def __init__(
        self,
        *,
        subscription_id: str,
        resource_group: str,
        job_name: str,
        managed_identity_client_id: str = "",
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self.subscription_id = subscription_id.strip()
        self.resource_group = resource_group.strip()
        self.job_name = job_name.strip()
        self.managed_identity_client_id = managed_identity_client_id.strip()
        self._http_client = http_client
        self.timeout_seconds = timeout_seconds
        if not (self.subscription_id and self.resource_group and self.job_name):
            raise ModalConsumerUnavailableError(
                "Azure Container Apps Job trigger requires AZURE_SUBSCRIPTION_ID, "
                "AZURE_RESOURCE_GROUP, and AZURE_MODAL_CONSUMER_JOB_NAME."
            )

    def _acquire_arm_token(self) -> str:
        endpoint = os.getenv("IDENTITY_ENDPOINT", "").strip()
        identity_header = os.getenv("IDENTITY_HEADER", "").strip()
        params: dict[str, str] = {
            "api-version": "2018-02-01",
            "resource": "https://management.azure.com/",
        }
        if self.managed_identity_client_id:
            params["client_id"] = self.managed_identity_client_id
        headers = {"Metadata": "true"}
        if endpoint and identity_header:
            params["api-version"] = "2019-08-01"
            headers = {"X-IDENTITY-HEADER": identity_header}
        else:
            endpoint = AZURE_IMDS_TOKEN_URL
        if self._http_client is not None:
            resp = self._http_client.get(endpoint, params=params, headers=headers, timeout=self.timeout_seconds)
        else:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                resp = client.get(endpoint, params=params, headers=headers)
        resp.raise_for_status()
        token = str(resp.json().get("access_token") or "").strip()
        if not token:
            raise ModalConsumerUnavailableError("Azure Managed Identity did not return an ARM access token.")
        return token

    def trigger_consumer(self, *, job_id: str) -> ConsumerTriggerResult:
        token = self._acquire_arm_token()
        url = (
            f"https://management.azure.com/subscriptions/{self.subscription_id}"
            f"/resourceGroups/{self.resource_group}/providers/Microsoft.App"
            f"/jobs/{self.job_name}/start?api-version={ARM_API_VERSION}"
        )
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        try:
            if self._http_client is not None:
                resp = self._http_client.post(url, headers=headers, json={}, timeout=self.timeout_seconds)
            else:
                with httpx.Client(timeout=self.timeout_seconds) as client:
                    resp = client.post(url, headers=headers, json={})
            resp.raise_for_status()
            data: dict[str, Any] = resp.json() if resp.content else {}
            execution_id = str(data.get("name") or data.get("id") or f"aca_{int(time.time())}")
            return ConsumerTriggerResult(
                triggered=True,
                trigger_mode="azure_aca_job",
                execution_id=execution_id,
                detail=f"Started Azure Container Apps Job {self.job_name} for opaque job_id={job_id}",
            )
        except Exception as exc:
            raise ModalConsumerUnavailableError(f"Failed to start Azure Container Apps Job {self.job_name}: {exc}") from exc


class WebhookModalConsumerTrigger:
    """Dispatches an HMAC-signed opaque trigger to an external durable Modal consumer endpoint."""

    def __init__(
        self,
        *,
        webhook_url: str,
        webhook_secret: str,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self.webhook_url = webhook_url.strip()
        self.webhook_secret = webhook_secret.strip()
        self._http_client = http_client
        self.timeout_seconds = timeout_seconds
        if not self.webhook_url or not self.webhook_secret:
            raise ModalConsumerUnavailableError(
                "Webhook Modal consumer trigger requires MODAL_CONSUMER_WEBHOOK_URL and MODAL_CONSUMER_WEBHOOK_SECRET."
            )

    def trigger_consumer(self, *, job_id: str) -> ConsumerTriggerResult:
        payload_bytes = json.dumps({"job_id": job_id}, separators=(",", ":")).encode("utf-8")
        signature = hmac.new(self.webhook_secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()
        headers = {
            "Content-Type": "application/json",
            "X-CodeDNA-Trigger-Signature": signature,
        }
        try:
            if self._http_client is not None:
                resp = self._http_client.post(
                    self.webhook_url, headers=headers, content=payload_bytes, timeout=self.timeout_seconds
                )
            else:
                with httpx.Client(timeout=self.timeout_seconds) as client:
                    resp = client.post(self.webhook_url, headers=headers, content=payload_bytes)
            resp.raise_for_status()
            data = resp.json() if resp.content else {}
            execution_id = str(data.get("execution_id") or data.get("id") or f"wh_{job_id}")
            return ConsumerTriggerResult(
                triggered=True,
                trigger_mode="webhook",
                execution_id=execution_id,
                detail=f"Dispatched durable consumer webhook for opaque job_id={job_id}",
            )
        except Exception as exc:
            raise ModalConsumerUnavailableError(f"Failed to trigger Modal consumer webhook: {exc}") from exc


def build_modal_consumer_trigger(cfg: Settings | None = None) -> ModalConsumerTrigger:
    """Build the configured durable Modal consumer trigger (fail-closed if unconfigured)."""
    c = cfg or default_settings
    mode = (c.modal_consumer_trigger_mode or "unconfigured").strip().lower()
    if mode == "azure_aca_job":
        return AzureContainerAppsJobTrigger(
            subscription_id=c.azure_subscription_id,
            resource_group=c.azure_resource_group,
            job_name=c.azure_modal_consumer_job_name,
            managed_identity_client_id=c.azure_managed_identity_client_id,
        )
    if mode == "webhook":
        return WebhookModalConsumerTrigger(
            webhook_url=c.modal_consumer_webhook_url,
            webhook_secret=c.modal_consumer_webhook_secret,
        )
    return UnconfiguredModalConsumerTrigger()
