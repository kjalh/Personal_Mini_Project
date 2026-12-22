"""서버 설정. 값은 모두 환경 변수(.env)에서 읽어요. 코드에 주소·키를 직접 쓰지 않아요."""

from datetime import time
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVER_DIR = Path(__file__).resolve().parents[2]

# localhost와 같은 Wi-Fi(사설 IP)의 모든 포트. Expo 웹(8081)과 휴대폰 브라우저에서 부를 수 있어요.
LOCAL_NETWORK_ORIGINS = (
    r"^https?://(localhost|127\.0\.0\.1|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+)(:\d+)?$"
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=SERVER_DIR / ".env", env_file_encoding="utf-8", extra="ignore")

    # DB (Supabase PostgreSQL)
    database_url: str

    # CORS
    cors_origin_regex: str = LOCAL_NETWORK_ORIGINS

    # 인증 (KAN-88)
    jwt_secret: str = Field(default="", repr=False)
    personal_admin_login: str = ""
    jwt_access_token_minutes: int = Field(default=60, gt=0, le=1440)

    # 로봇
    robot_bridge_url: str = "ws://localhost:9090"
    use_simulator: bool = True
    robot_command_timeout_seconds: float = Field(default=5, gt=0, le=60)
    robot_heartbeat_timeout_seconds: float = Field(default=10, ge=5, le=120)
    # 이 전압(V)보다 낮아지면 배터리 부족 알림 (로봇 코드 MIN_VOLT와 같은 기준)
    robot_low_battery_voltage: float = Field(default=10.0, gt=0, le=100, allow_inf_nan=False)
    robot_schedule_enabled: bool = False
    patrol_path_min_step_m: float = Field(default=0.5, gt=0, allow_inf_nan=False)
    patrol_path_max_points: int = Field(default=5000, ge=1, le=100000)
    # 로봇이 보내는 지나갈 경로·지나간 경로(patrol_route/patrol_trail) 한 메시지의 점 개수 상한
    robot_live_path_max_points: int = Field(default=20000, ge=1, le=100000)

    # 사진 저장 폴더
    photo_dir: Path = Path("./storage/photos")

    # R2 비공개 사진 저장소. 키 값은 repr·로그에 노출하지 않아요.
    r2_account_id: str = Field(default="", repr=False)
    r2_endpoint: str = Field(default="", repr=False)
    r2_access_key_id: SecretStr = SecretStr("")
    r2_secret_access_key: SecretStr = SecretStr("")
    r2_bucket_name: str = ""
    photo_max_bytes: int = Field(default=5 * 1024 * 1024, ge=1, le=20 * 1024 * 1024)

    # 운영 에이전트 LLM
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = ""
    llm_timeout_seconds: float = Field(default=20, gt=0, le=60)
    # Langfuse 추적 (토큰·비용·걸린 시간). 두 키가 다 있을 때만 켜져요
    langfuse_public_key: str = Field(default="", repr=False)
    langfuse_secret_key: SecretStr = SecretStr("")
    langfuse_base_url: str = "https://cloud.langfuse.com"
    # 순찰 시간 예측 기본값 (기록이 없을 때). 로봇 실제 속도가 정해지면 바꿔요 (KAN-105)
    patrol_default_speed_mps: float = Field(default=0.3, gt=0, le=5)
    patrol_default_dwell_seconds: float = Field(default=10, ge=0, le=600)
    # "제안 받기" 연속 실행 간격(분). 같은 로봇은 이 시간 안에 다시 실행할 수 없어요 (0이면 제한 없음)
    advisor_min_interval_minutes: int = Field(default=10, ge=0, le=1440)
    # 에이전트 주기 실행. 켜면 매일 일일 보고를, 매주 한 번 운영 개선 제안을 만들어요 (한국 시간)
    agent_enabled: bool = False
    agent_daily_report_at: time = time(22, 0)
    agent_advisor_weekday: Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"] = "mon"
    agent_advisor_at: time = time(9, 0)

    # Expo 푸시. 실제 발송은 운영 설정에서 명시적으로 켜요.
    expo_push_enabled: bool = False
    expo_push_base_url: str = "https://exp.host/--/api/v2/push"
    expo_push_access_token: SecretStr = SecretStr("")
    expo_push_timeout_seconds: float = Field(default=10, gt=0, le=30)

    @field_validator("database_url")
    @classmethod
    def use_psycopg_driver(cls, v: str) -> str:
        """Supabase에서 복사한 postgresql:// 주소를 SQLAlchemy가 psycopg 3 드라이버로 쓰도록 바꿔요."""
        for prefix in ("postgresql://", "postgres://"):
            if v.startswith(prefix):
                return "postgresql+psycopg://" + v[len(prefix) :]
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
