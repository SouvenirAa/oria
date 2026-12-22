"""只读取 Oria 自身配置，不加载参考工程的环境文件。"""

import os
from pathlib import Path
from typing import Annotated, Literal

from dotenv import dotenv_values
from pydantic import BaseModel, Field, PrivateAttr, SecretStr

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DefaultTemperature = Literal["default"] | Annotated[float, Field(ge=0, le=2, allow_inf_nan=False)]
DefaultOutputTokens = Literal["default"] | Annotated[int, Field(gt=0)]


class Settings(BaseModel):
    runtime_environment: Literal["development", "integration", "production"] = "development"
    deployment_id: str = "oria-development"
    integration_auth_enabled: bool = False
    integration_auth_token: SecretStr | None = None
    integration_auth_subject: str = "integration-user"
    worker_model_calls_enabled: bool = True
    worker_poll_seconds: float = Field(default=1, ge=0.1, le=30)
    content_root: str = str(PROJECT_ROOT / "data")

    agent_allow_model_calls: bool = True
    agent_model_grant_file: str | None = None
    routing_allow_model_calls: bool = True
    routing_model_grant_file: str | None = None
    retrieval_allow_model_calls: bool = True
    langfuse_export_enabled: bool = False
    langfuse_base_url: str = "https://cloud.langfuse.com"
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_hmac_key: SecretStr | None = None
    langfuse_project_ref: str = Field(default="oria", pattern=r"^[A-Za-z0-9_.-]{1,80}$")
    langfuse_queue_size: int = Field(default=2048, ge=64, le=8192)
    langfuse_flush_seconds: float = Field(default=5, gt=0, le=30)
    langfuse_export_timeout_seconds: float = Field(default=3, gt=0, le=10)
    langfuse_export_max_retries: int = Field(default=2, ge=0, le=2)
    oidc_issuer: str | None = None
    oidc_audience: str | None = None
    oidc_jwks_url: str | None = None
    oidc_jwks_cache_seconds: int = Field(default=300, ge=1, le=3600)
    oidc_timeout_seconds: float = Field(default=5, gt=0, le=30)
    chat_api_key: SecretStr | None = None
    chat_base_url: str = "https://api.deepseek.com"
    chat_model: str = ""
    custom_model_encryption_key: SecretStr | None = None
    _custom_chat_id: str | None = PrivateAttr(default=None)
    _custom_chat_window: int | None = PrivateAttr(default=None)
    _custom_chat_own_key: bool = PrivateAttr(default=False)
    chat_thinking: Literal["default", "enabled", "disabled"] = "default"
    chat_temperature: DefaultTemperature = "default"
    chat_max_output_tokens: DefaultOutputTokens = "default"
    expert_max_output_tokens: int | None = Field(default=None, gt=0, le=8192)
    chat_request_timeout_seconds: float = Field(default=600, gt=0, le=600)
    # New interactive coordinator runs; persisted deadlines and automation limits
    # remain immutable. A provider request still has its own shorter permit.
    agent_execution_timeout_seconds: int = Field(default=600, ge=30, le=600)
    chat_connect_timeout_seconds: float = Field(default=5, gt=0, le=300)
    chat_max_retries: int = Field(default=0, ge=0, le=3)
    query_translation_enabled: bool = False
    query_translation_api_key: SecretStr | None = None
    query_translation_base_url: str = "https://api.deepseek.com"
    query_translation_model: str = ""
    query_translation_thinking: Literal["disabled"] = "disabled"
    query_translation_temperature: DefaultTemperature = 0
    query_translation_max_output_tokens: DefaultOutputTokens = "default"
    query_translation_request_timeout_seconds: float = Field(default=60, gt=0, le=600)
    query_translation_connect_timeout_seconds: float = Field(default=5, gt=0, le=300)
    query_translation_concurrency: int = Field(default=2, ge=1, le=8)
    query_translation_max_retries: int = Field(default=0, ge=0, le=3)
    query_translation_target_language: Literal["en"] = "en"
    database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://oria:oria_dev@127.0.0.1:55433/oria"
    )
    qdrant_url: str = "http://127.0.0.1:16333"
    redis_url: SecretStr = SecretStr("redis://127.0.0.1:56380/0")
    hybrid_recall_enabled: bool = True
    embedding_api_key: SecretStr | None = None
    embedding_base_url: str = "https://dashscope.aliyuncs.com/api/v1/services"
    embedding_model: Literal["text-embedding-v4", "qwen3.7-text-embedding"] = "qwen3.7-text-embedding"
    embedding_candidate_model: Literal["text-embedding-v4", "qwen3.7-text-embedding"] = "text-embedding-v4"
    embedding_dimension: int = Field(default=1024, ge=1024, le=1024)
    embedding_concurrency: int = Field(default=4, ge=1, le=8)
    embedding_timeout_seconds: float = Field(default=45, gt=0, le=300)
    rerank_active_profile: Literal["main", "candidate"] = "main"
    rerank_provider: Literal["dashscope", "siliconflow"] = "dashscope"
    rerank_api_key: SecretStr | None = None
    rerank_base_url: str = "https://dashscope.aliyuncs.com/api/v1/services"
    rerank_model: str = Field(default="qwen3-rerank", min_length=1)
    rerank_candidate_provider: Literal["dashscope", "siliconflow"] = "siliconflow"
    rerank_candidate_api_key: SecretStr | None = None
    rerank_candidate_base_url: str = "https://api.siliconflow.cn/v1"
    rerank_candidate_model: str = Field(default="BAAI/bge-reranker-v2-m3", min_length=1)
    rerank_max_candidates: int = Field(default=40, ge=1, le=40)
    # Deprecated, accepted only so old .env files still load. It controls no
    # runtime budget; use the three explicit fields below instead.
    rerank_timeout_seconds: float | None = Field(default=None, gt=0, le=300)
    rerank_request_timeout_seconds: float = Field(default=30, gt=0, le=300)
    rerank_connect_timeout_seconds: float = Field(default=5, gt=0, le=300)
    rerank_online_budget_seconds: float = Field(default=3, gt=0, le=300)
    rerank_concurrency: int = Field(default=4, ge=1, le=8)

    def for_active_rerank(self) -> "Settings":
        """Resolve one explicit profile; credentials never fall back across hosts."""
        if self.rerank_active_profile == "main":
            return self
        return self.model_copy(update={
            "rerank_provider": self.rerank_candidate_provider,
            "rerank_api_key": self.rerank_candidate_api_key,
            "rerank_base_url": self.rerank_candidate_base_url,
            "rerank_model": self.rerank_candidate_model,
        })


def load_settings(env_file: Path | None = PROJECT_ROOT / ".env") -> Settings:
    values = dict(dotenv_values(env_file)) if env_file is not None and os.environ.get("ORIA_LOAD_DOTENV", "1") != "0" else {}
    values.update(os.environ)
    return Settings.model_validate({
        name: values[key]
        for name in Settings.model_fields
        if values.get(key := f"ORIA_{name.upper()}") is not None
    })
