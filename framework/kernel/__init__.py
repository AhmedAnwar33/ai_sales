"""Pure platform kernel: contracts, ports, manifests, action/path resolver, pluggy hooks, event bus."""

from framework.kernel.context import OrgContext, RequestContext
from framework.kernel.errors import AppError
from framework.kernel.events import DomainEvent, EventBus
from framework.kernel.hooks import HOOK_NAMESPACE, PlatformHookSpec, hookimpl, hookspec
from framework.kernel.manifest import ActionDefinition, ActionRegistry, ModuleManifest
from framework.kernel.ports import (
    AgentRuntimePort,
    CRMPort,
    LLMGatewayPort,
    NotificationPort,
    ToolSafetyClass,
)
from framework.kernel.registry import ProviderRegistry

__all__ = [
    "HOOK_NAMESPACE",
    "ActionDefinition",
    "ActionRegistry",
    "AgentRuntimePort",
    "AppError",
    "CRMPort",
    "DomainEvent",
    "EventBus",
    "LLMGatewayPort",
    "ModuleManifest",
    "NotificationPort",
    "OrgContext",
    "PlatformHookSpec",
    "ProviderRegistry",
    "RequestContext",
    "ToolSafetyClass",
    "hookimpl",
    "hookspec",
]
