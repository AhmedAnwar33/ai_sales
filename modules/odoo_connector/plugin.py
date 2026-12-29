from __future__ import annotations

from typing import Any

from framework.kernel.hooks import hookimpl
from framework.kernel.registry import ProviderRegistry
from modules.odoo_connector.client import OdooConnectionConfig, OdooConnectorClient
from modules.odoo_connector.routes import api_router


class OdooConnectorPlugin:
    @hookimpl
    def register_providers(self, registry: ProviderRegistry) -> None:
        @registry.register("crm", "odoo19")
        def _build_odoo_client(
            base_url: str,
            database: str,
            api_key: str,
            username: str = "",
            transport: Any = None,
            xmlrpc_executor: Any = None,
        ) -> OdooConnectorClient:
            return OdooConnectorClient(
                OdooConnectionConfig(
                    base_url=base_url,
                    database=database,
                    api_key=api_key,
                    username=username,
                ),
                transport=transport,
                xmlrpc_executor=xmlrpc_executor,
            )

    @hookimpl
    def register_routes(self, app: Any) -> None:
        app.include_router(api_router)


def create_plugin() -> OdooConnectorPlugin:
    return OdooConnectorPlugin()
