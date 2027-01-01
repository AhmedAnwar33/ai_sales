"""Facade re-exporting AI Sales Studio API (`studio_api_routes.py`) & Web UI (`studio_web_routes.py`) routers."""

from __future__ import annotations

from modules.ai_sales.studio_api_routes import (
    CreateSequenceReq,
    ImportWebsiteReq,
    StudioCampaignReq,
    UpdateSettingsReq,
    studio_api_router,
)
from modules.ai_sales.studio_web_routes import studio_web_router

__all__ = [
    "CreateSequenceReq",
    "ImportWebsiteReq",
    "StudioCampaignReq",
    "UpdateSettingsReq",
    "studio_api_router",
    "studio_web_router",
]
