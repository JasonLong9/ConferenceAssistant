"""Explicit model/data-plane configuration for private deployments."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Optional


SILICONFLOW_URL = "https://api.siliconflow.cn/v1/chat/completions"
SILICONFLOW_MODEL = "Qwen/Qwen3.5-4B"
XING_MODEL = "XingChenAGI/Xing4.1-Preview"
SILICONFLOW_MODES = frozenset({"siliconflow", "xing"})
ZHIPU_URL = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
ZHIPU_MODEL = "glm-4.7-flash"
PROVIDERS = {
    "siliconflow": (SILICONFLOW_URL, SILICONFLOW_MODEL, "SILICONFLOW_API_KEY"),
    "xing": (SILICONFLOW_URL, XING_MODEL, "SILICONFLOW_API_KEY"),
    "zhipu": (ZHIPU_URL, ZHIPU_MODEL, "ZHIPU_API_KEY"),
}


@dataclass(frozen=True)
class ModelRuntime:
    mode: str
    endpoint: Optional[str]
    api_key: Optional[str] = field(repr=False)
    model: str = "deepseek-chat"

    @classmethod
    def from_env(cls, mode=None) -> "ModelRuntime":
        mode = (mode or os.getenv("CONFERENCE_MODEL_MODE", "public")).strip().lower()
        if mode in PROVIDERS:
            url, model, key_name = PROVIDERS[mode]
            config = cls(mode, url, os.getenv(key_name), model)
            config.validate()
            return config
        endpoint = os.getenv("CONFERENCE_MODEL_URL") or (os.getenv("DEEPSEEK_API_URL") if mode == "public" else None)
        api_key = os.getenv("CONFERENCE_MODEL_API_KEY") or (os.getenv("DEEPSEEK_API_KEY") if mode == "public" else None)
        config = cls(mode, endpoint, api_key)
        config.validate()
        return config

    def validate(self):
        if self.mode not in {"mock", "public", "private", *PROVIDERS}:
            raise ValueError("Invalid CONFERENCE_MODEL_MODE")
        if self.mode in PROVIDERS and not self.api_key:
            raise RuntimeError(f"{self.mode} requires {PROVIDERS[self.mode][2]}")
        if self.mode == "mock":
            return
        if not self.endpoint:
            raise RuntimeError(f"{self.mode} model mode requires CONFERENCE_MODEL_URL")
        if not self.api_key:
            raise RuntimeError(f"{self.mode} model mode requires CONFERENCE_MODEL_API_KEY")


__all__ = ["ModelRuntime"]
