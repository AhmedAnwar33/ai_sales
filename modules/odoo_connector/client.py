from __future__ import annotations

import asyncio
import xmlrpc.client
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx

from framework.kernel.errors import AppError


@dataclass(slots=True)
class OdooConnectionConfig:
    base_url: str
    database: str
    api_key: str
    username: str = ""
    timeout_seconds: float = 15.0


class OdooConnectorClient:
    """
    Odoo 19 native `/json/2/<model>/<method>` adapter implementing `CRMPort`,
    with automatic fallback to legacy XML-RPC (`/xmlrpc/2/common` + `/xmlrpc/2/object`)
    when connecting to Odoo 17/18 instances that return 404/405 on `/json/2`.
    """

    def __init__(
        self,
        config: OdooConnectionConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        xmlrpc_executor: Any | None = None,
    ) -> None:
        self.config = config
        self._transport = transport
        self._xmlrpc_executor = xmlrpc_executor

    @property
    def _clean_base(self) -> str:
        return self.config.base_url.rstrip("/")

    async def call_model(
        self,
        model: str,
        method: str,
        *,
        payload: dict[str, Any],
    ) -> tuple[Any, str]:
        """Call Odoo 19 `/json/2/<model>/<method>` and gracefully fall back to XML-RPC on 404/405."""
        url = f"{self._clean_base}/json/2/{model}/{method}"
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "X-Odoo-Database": self.config.database,
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(transport=self._transport, timeout=self.config.timeout_seconds) as client:
            resp = await client.post(url, headers=headers, json=payload)

        if resp.status_code == 200:
            return resp.json(), "json2"

        if resp.status_code in {404, 405}:
            xml_result = await self._call_xmlrpc(model, method, payload=payload)
            return xml_result, "xmlrpc_fallback"

        raise AppError(
            "odoo.request_failed",
            status_code=502,
            params={"status_code": resp.status_code, "model": model, "method": method},
        )

    async def _call_xmlrpc(self, model: str, method: str, *, payload: dict[str, Any]) -> Any:
        if self._xmlrpc_executor is not None:
            return await self._xmlrpc_executor(self.config, model, method, payload)

        def _sync_rpc() -> Any:
            common = xmlrpc.client.ServerProxy(f"{self._clean_base}/xmlrpc/2/common", allow_none=True)
            uid = common.authenticate(
                self.config.database,
                self.config.username,
                self.config.api_key,
                {},
            )
            if not uid:
                raise AppError("odoo.xmlrpc_auth_failed", status_code=401)
            models = xmlrpc.client.ServerProxy(f"{self._clean_base}/xmlrpc/2/object", allow_none=True)
            if method == "create":
                vals = payload.get("vals_list") or [payload]
                return models.execute_kw(self.config.database, uid, self.config.api_key, model, method, [vals])
            if method == "read":
                ids = payload.get("ids") or []
                fields_list = payload.get("fields") or ["id", "name"]
                return models.execute_kw(
                    self.config.database, uid, self.config.api_key, model, method, [ids], {"fields": fields_list}
                )
            return models.execute_kw(
                self.config.database, uid, self.config.api_key, model, method, [payload]
            )

        return await asyncio.to_thread(_sync_rpc)

    async def upsert_record(self, *, org_id: UUID, model: str, payload: dict[str, Any]) -> str:
        """CRMPort implementation: create/upsert record in Odoo and return external ID string."""
        data, _protocol = await self.call_model(
            model,
            "create",
            payload={"vals_list": [{**payload, "x_aifw_org_id": str(org_id)}]},
        )
        if isinstance(data, list) and data:
            return str(data[0])
        if isinstance(data, dict) and "id" in data:
            return str(data["id"])
        return str(data)

    async def read_crm_leads(self, external_ids: list[int]) -> tuple[list[dict[str, Any]], str]:
        """Read live crm.lead stage/probability/revenue states back from Odoo 19 (/json/2 or XML-RPC)."""
        if not external_ids:
            return [], "noop"
        data, protocol = await self.call_model(
            "crm.lead",
            "read",
            payload={
                "ids": external_ids,
                "fields": ["id", "name", "stage_id", "probability", "expected_revenue", "active"],
            },
        )
        rows = data if isinstance(data, list) else []
        return [dict(r) for r in rows if isinstance(r, dict)], protocol
