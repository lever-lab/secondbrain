"""DIY capture adapters: translate any personal source into CaptureEntry objects."""

from .base import CaptureAdapter, ingest_from_adapter

__all__ = ["CaptureAdapter", "ingest_from_adapter"]
