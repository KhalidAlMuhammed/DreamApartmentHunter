"""Typed config from environment variables.

Every required variable is enforced at startup — Config.from_env() raises if
anything is missing, which means containers fail fast instead of dying mid-run.
See .env.example for the full list.
"""
import logging
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    database_url: str
    gemini_api_key: str
    gemini_model: str
    telegram_bot_token: str
    telegram_chat_id: str
    parallel_api_key: str | None
    min_score: int
    user_agent: str
    reddit_user_agent: str
    log_level: str

    @classmethod
    def from_env(cls) -> "Config":
        def req(name: str) -> str:
            v = os.environ.get(name)
            if not v:
                raise RuntimeError(f"Missing required env var: {name}")
            return v

        return cls(
            database_url=req("DATABASE_URL"),
            gemini_api_key=req("GEMINI_API_KEY"),
            gemini_model=os.environ.get("GEMINI_MODEL", "gemini-3-flash-preview"),
            telegram_bot_token=req("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=req("TELEGRAM_CHAT_ID"),
            parallel_api_key=os.environ.get("PARALLEL_API_KEY") or None,
            min_score=int(os.environ.get("MIN_SCORE", "7")),
            user_agent=os.environ.get(
                "USER_AGENT", "Mozilla/5.0 (compatible; DearmNYC/1.0)"
            ),
            reddit_user_agent=os.environ.get(
                "REDDIT_USER_AGENT", "DearmNYC/1.0 (apartment-hunt-bot)"
            ),
            log_level=os.environ.get("LOG_LEVEL", "INFO"),
        )


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s :: %(message)s",
    )
