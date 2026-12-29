"""Web gateway layer: FastAPI app factory, Odoo 18+ /app/* router, /admin Starlette-Admin, /api/v1/*."""

from framework.web.app import create_app

__all__ = ["create_app"]
