"""
Centralized FastAPI Dependency Injection Hub.

Exports and manages lifecycle for:
- Database Sessions (SessionLocal with guaranteed cleanup)
- Authentication & JWT Token Verification (OAuth2 Bearer)
- Role-based Authorization (Admin & Property Ownership)
- External Service Providers (Ollama LocalLLMProvider)
"""

from __future__ import annotations

import os
from typing import Generator
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.database import SessionLocal, get_db as _base_get_db
from app.models import Property, User
from app.security import (
    decode_access_token,
    oauth2_scheme,
    get_current_user as _base_get_current_user,
    require_property_owner as _base_require_property_owner,
)
from app.services.llm import (
    GeminiProvider,
    LLMProvider,
    LocalLLMProvider,
    OpenAICompatibleProvider,
)


def get_db() -> Generator[Session, None, None]:
    """
    Provide transactional database session per request with guaranteed cleanup.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


get_current_user = _base_get_current_user


def get_optional_user(
    db: Session = Depends(get_db),
    token: str | None = Depends(OAuth2PasswordBearer(tokenUrl="auth/login", auto_error=False)),
) -> User | None:
    """
    Extract user when Bearer token is provided, otherwise return None without raising 401.
    """
    if not token:
        return None
    try:
        payload = decode_access_token(token)
        user_id = int(payload.get("sub", 0))
        return db.query(User).filter(User.id == user_id).first()
    except Exception:
        return None


def get_current_admin(
    current_user: User = Depends(_base_get_current_user),
) -> User:
    """
    Assert that the authenticated user possesses admin privileges.
    """
    if getattr(current_user, "role", "user") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required",
        )
    return current_user


def require_property_owner(
    property_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Property:
    """
    Assert that the property exists and the current user owns it (or is admin).
    """
    return _base_require_property_owner(
        property_id=property_id,
        current_user=current_user,
        db=db,
    )


def get_llm_provider() -> LLMProvider:
    """
    Provide configured LLM provider instance:
    - Respects explicit LLM_PROVIDER (gemini | openai | openai_compatible | ollama | auto)
    - In auto mode: GeminiProvider (valid GEMINI_API_KEY) -> OpenAICompatibleProvider (LLM/OPENAI API key or base URL) -> LocalLLMProvider (OLLAMA_HOST)
    """
    selected = (os.getenv("LLM_PROVIDER") or "auto").strip().lower()
    gemini_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    openai_key = (os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY") or "").strip()
    llm_base_url = (os.getenv("LLM_BASE_URL") or os.getenv("OPENAI_BASE_URL") or "").strip()

    if selected == "gemini":
        return GeminiProvider()
    if selected in {"openai", "openai_compatible"}:
        return OpenAICompatibleProvider()
    if selected == "ollama":
        return LocalLLMProvider()

    if gemini_key and not gemini_key.startswith("AQ."):
        return GeminiProvider()
    if openai_key or llm_base_url:
        return OpenAICompatibleProvider()
    return LocalLLMProvider()
