from __future__ import annotations

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.kernel.events import DomainEvent, EventBus
from framework.kernel.hooks import HOOK_NAMESPACE, PlatformHookSpec, hookimpl, hookspec
from framework.kernel.loader import LoadedModule, ModuleLoader, discover_manifests, resolve_dependency_order
from framework.kernel.manifest import ActionDefinition, ActionRegistry, ModuleManifest
from framework.kernel.ports import (
    AgentRuntimePort,
    CRMPort,
    LLMGatewayPort,
    NotificationPort,
    ToolSafetyClass,
)
from framework.kernel.registry import ProviderRegistry

PLATFORM_VERSION = "1.7.0rc1"

__all__ = [
    "HOOK_NAMESPACE",
    "PLATFORM_VERSION",
    "ActionDefinition",
    "ActionRegistry",
    "AgentRuntimePort",
    "AppError",
    "CRMPort",
    "DomainEvent",
    "EventBus",
    "LLMGatewayPort",
    "LoadedModule",
    "ModuleLoader",
    "ModuleManifest",
    "NotificationPort",
    "OrgContext",
    "PlatformHookSpec",
    "ProviderRegistry",
    "ToolSafetyClass",
    "discover_manifests",
    "hookimpl",
    "hookspec",
    "resolve_dependency_order",
]
