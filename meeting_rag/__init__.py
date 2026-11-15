"""Independent, provenance-preserving meeting retrieval baseline."""

from .chunks import MeetingChunk, build_chunks
from .service import RagService

__all__ = ["MeetingChunk", "build_chunks", "RagService"]
