"""Environment configuration shared by the API and import command."""

from dataclasses import dataclass
import os
from pathlib import Path

from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    app_mode: str = "live"
    ai_provider: str = "openai"
    model_name: str = "gpt-4o-mini"
    openai_api_key: str | None = None
    openai_base_url: str | None = None
    bedrock_model_id: str = ""
    aws_region: str = "us-east-1"
    aws_access_key_id: str | None = None
    aws_secret_access_key: str | None = None
    aws_session_token: str | None = None
    aws_profile: str | None = None
    redis_url: str = "redis://127.0.0.1:6379/0"
    redis_namespace: str = "nextpick:python"
    catalog_source: str = "unified"
    max_products: int = 10000
    max_context_messages: int = 30
    max_session_messages: int = 200
    max_agent_steps: int = 16
    model_timeout_seconds: float = 90
    mysql_host: str | None = None
    mysql_port: int = 3306
    mysql_user: str = "nextpick"
    mysql_password: str = "nextpick_password"
    mysql_database: str = "nextpick"
    orders_sqlite_path: str = str(ROOT / ".local-data/orders.db")
    kafka_bootstrap_servers: str | None = None

    @classmethod
    def from_env(cls):
        load_dotenv(ROOT / ".env", override=False)
        return cls(
            app_mode=os.getenv("APP_MODE", "live"),
            ai_provider=os.getenv("AI_PROVIDER", "openai"),
            model_name=os.getenv("MODEL_NAME", "gpt-4o-mini"),
            openai_api_key=os.getenv("OPENAI_API_KEY"),
            openai_base_url=os.getenv("OPENAI_BASE_URL") or None,
            bedrock_model_id=os.getenv("BEDROCK_MODEL_ID", ""),
            aws_region=os.getenv("BEDROCK_AWS_REGION", os.getenv("AWS_DEFAULT_REGION", "us-east-1")),
            aws_access_key_id=os.getenv("BEDROCK_AWS_ACCESS_KEY_ID") or os.getenv("AWS_ACCESS_KEY_ID"),
            aws_secret_access_key=os.getenv("BEDROCK_AWS_SECRET_ACCESS_KEY") or os.getenv("AWS_SECRET_ACCESS_KEY"),
            aws_session_token=os.getenv("AWS_SESSION_TOKEN"),
            aws_profile=os.getenv("AWS_PROFILE"),
            redis_url=os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"),
            redis_namespace=os.getenv("PYTHON_REDIS_NAMESPACE", "nextpick:python"),
            catalog_source=os.getenv("CATALOG_SOURCE", "unified"),
            max_products=int(os.getenv("MAX_PRODUCTS", "10000")),
            max_context_messages=int(os.getenv("MAX_CONTEXT_MESSAGES", "30")),
            max_session_messages=int(os.getenv("MAX_SESSION_MESSAGES", "200")),
            max_agent_steps=int(os.getenv("MAX_AGENT_STEPS", "16")),
            model_timeout_seconds=float(os.getenv("MODEL_TIMEOUT_SECONDS", "90")),
            mysql_host=os.getenv("MYSQL_HOST") or None,
            mysql_port=int(os.getenv("MYSQL_PORT", "3306")),
            mysql_user=os.getenv("MYSQL_USER", "nextpick"),
            mysql_password=os.getenv("MYSQL_PASSWORD", "nextpick_password"),
            mysql_database=os.getenv("MYSQL_DATABASE", "nextpick"),
            orders_sqlite_path=os.getenv("ORDERS_SQLITE_PATH", str(ROOT / ".local-data/orders.db")),
            kafka_bootstrap_servers=os.getenv("KAFKA_BOOTSTRAP_SERVERS") or None,
        )

    def validate(self):
        if self.app_mode not in {"live", "demo"}:
            raise ValueError("APP_MODE 必须为 live 或 demo。")
        if self.ai_provider not in {"openai", "aws-bedrock"}:
            raise ValueError("AI_PROVIDER 必须为 openai 或 aws-bedrock。")
        if self.max_products < 1 or self.max_context_messages < 1 or self.max_session_messages < 2:
            raise ValueError("商品与会话数量配置必须为正数。")
        if self.max_agent_steps < 2 or self.model_timeout_seconds <= 0:
            raise ValueError("MAX_AGENT_STEPS 与 MODEL_TIMEOUT_SECONDS 配置无效。")
        if self.app_mode == "demo":
            return
        if self.ai_provider == "openai" and not self.openai_api_key:
            raise ValueError("live 模式需要 OPENAI_API_KEY；离线演示请显式设置 APP_MODE=demo。")
        if self.ai_provider == "aws-bedrock":
            if not self.bedrock_model_id:
                raise ValueError("Bedrock live 模式需要 BEDROCK_MODEL_ID。")
            if not ((self.aws_access_key_id and self.aws_secret_access_key) or self.aws_profile):
                raise ValueError("Bedrock live 模式需要 AWS 凭据或 AWS_PROFILE。")

    @property
    def storage_prefix(self):
        # Demo data and real-catalog state are deliberately separate.
        return f"{self.redis_namespace}:{self.app_mode}"
