"""应用配置。所有可变参数集中在 Settings，环境变量 / .env 可覆盖，密钥不进代码。"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    app_name: str = "发票报销助手"
    data_dir: Path = PROJECT_ROOT / "data"
    # 规则配置默认随项目走，不随 DATA_DIR 变化（可用环境变量 RULES_PATH 覆盖）
    rules_path: Path = PROJECT_ROOT / "data" / "config" / "rules.json"

    # 大模型（兼容 OpenAI 接口）。未配置时，依赖模型的功能自动降级并在界面标注。
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_vision_model: str = ""  # 多模态模型，用于扫描件 / 图片；留空则沿用 llm_model
    llm_vision_fallback_model: str = ""  # 低置信度重试“换模型读图”策略使用的备用读图模型（可选）

    # Agent 规划器：auto（有模型用模型，否则确定性流程）| llm | deterministic
    agent_planner: str = "auto"
    agent_max_steps: int = 10
    agent_max_tool_calls: int = 12  # 模型规划阶段最多实际执行/尝试的工具调用次数，超出由确定性流程补跑

    confidence_threshold: float = 0.80
    max_upload_mb: float = 20
    max_zip_files: int = 200  # 单个 zip 最多解压的条目数
    max_zip_uncompressed_mb: float = 200  # 单个 zip 解压后总体积上限，防 zip 炸弹
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]

    # ------------------------------------------------------------------ paths
    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def upload_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def export_dir(self) -> Path:
        return self.data_dir / "exports"

    def ensure_dirs(self) -> None:
        for p in (self.data_dir, self.upload_dir, self.export_dir):
            p.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.ensure_dirs()
    return s


def reset_settings_cache() -> None:
    """测试或切换数据目录时调用。"""
    get_settings.cache_clear()
