"""Explicit model/data-plane configuration for private deployments."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class ModelRuntime:
    mode: str
    endpoint: Optional[str]
    api_key: Optional[str]

    @classmethod
    def from_env(cls) -> "ModelRuntime":
        mode = os.getenv("CONFERENCE_MODEL_MODE", "public").strip().lower()
        endpoint = os.getenv("CONFERENCE_MODEL_URL") or (os.getenv("DEEPSEEK_API_URL") if mode == "public" else None)
        api_key = os.getenv("CONFERENCE_MODEL_API_KEY") or (os.getenv("DEEPSEEK_API_KEY") if mode == "public" else None)
        config = cls(mode, endpoint, api_key)
        config.validate()
        return config

    def validate(self):
        if self.mode not in {"mock", "public", "private"}:
            raise ValueError("CONFERENCE_MODEL_MODE must be mock, public, or private")
        if self.mode == "mock":
            return
        if not self.endpoint:
            raise RuntimeError(f"{self.mode} model mode requires CONFERENCE_MODEL_URL")
        if not self.api_key:
            raise RuntimeError(f"{self.mode} model mode requires CONFERENCE_MODEL_API_KEY")


__all__ = ["ModelRuntime"]
