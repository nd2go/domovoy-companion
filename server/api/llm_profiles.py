"""LLM Profiles API routes.

CRUD operations for LLM model profiles with connection testing.
API keys are never sent to the frontend - only `has_api_key: bool` is exposed.
"""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from typing import Literal

import litellm
from fastapi import APIRouter, Depends, HTTPException
from litellm.exceptions import APIConnectionError, AuthenticationError, NotFoundError
from loguru import logger
from pydantic import BaseModel, SecretStr, ValidationError

from homebox_companion.ai.vision_backend import get_vision_backend
from homebox_companion.ai.vision_contract import VisionBackendError
from homebox_companion.ai.vision_profiles import current_profile, profile_backend, resolve_vision_profile
from homebox_companion.ai.worker_client import CodexBackend
from homebox_companion.core import config
from homebox_companion.core.persistent_settings import (
    ModelProfile,
    PersistentSettings,
    ProfileStatus,
    clear_settings_cache,
    load_settings,
    mutate_settings,
)

from ..dependencies import require_auth

router = APIRouter(dependencies=[Depends(require_auth)])


# ============================================================================
# Response Models (safe for frontend - no secrets)
# ============================================================================


class ProfileResponse(BaseModel):
    """Profile data safe for frontend display."""

    name: str
    model: str
    backend: str
    has_api_key: bool
    api_base: str | None
    status: str


class ProfileListResponse(BaseModel):
    """List of profiles for frontend."""

    profiles: list[ProfileResponse]


class ProfileCreateRequest(BaseModel):
    """Request to create a new profile."""

    name: str
    model: str = ""
    backend: Literal["litellm", "codex_cli"] | None = None
    api_key: str | None = None
    api_base: str | None = None
    status: ProfileStatus = ProfileStatus.OFF


class ProfileUpdateRequest(BaseModel):
    """Request to update an existing profile.

    For api_key:
    - None/missing = keep existing key unchanged
    - "sk-xxx" = set new key
    """

    new_name: str | None = None
    model: str | None = None
    backend: Literal["litellm", "codex_cli"] | None = None
    api_key: str | None = None
    api_base: str | None = None
    status: ProfileStatus | None = None


class TestConnectionRequest(BaseModel):
    """Request to test a profile connection."""

    # Optional override for testing before saving
    model: str | None = None
    backend: Literal["litellm", "codex_cli"] | None = None
    api_key: str | None = None
    api_base: str | None = None


class TestConnectionResponse(BaseModel):
    """Response from connection test."""

    success: bool
    message: str
    model_info: dict | None = None


# ============================================================================
# Helper Functions
# ============================================================================


def _profile_to_response(profile: ModelProfile) -> ProfileResponse:
    """Convert internal profile to safe frontend response."""
    return ProfileResponse(
        name=profile.name,
        model=profile.model,
        backend=profile_backend(profile),
        has_api_key=profile.api_key is not None and profile_backend(profile) == "litellm",
        api_base=profile.api_base if profile_backend(profile) == "litellm" else None,
        status=profile.status.value,
    )


def _find_profile(settings: PersistentSettings, name: str) -> tuple[int, ModelProfile]:
    """Find profile by name, raise 404 if not found."""
    for i, p in enumerate(settings.llm_profiles):
        if p.name == name:
            return i, p
    raise HTTPException(status_code=404, detail=f"Profile '{name}' not found")


@router.get("/llm/readiness")
async def active_readiness() -> dict:
    """Check configuration and host login without a model request."""
    profile = resolve_vision_profile()
    token = current_profile.set(profile)
    try:
        try:
            async with asyncio.timeout(15):
                state = await get_vision_backend().readiness()
            if state.backend != profile.backend:
                raise VisionBackendError("invalid_response")
            result = state.model_dump()
            result["reason"] = None if state.ready else "not_ready"
        except TimeoutError:
            result = {"backend": profile.backend, "ready": False, "reason": "timeout"}
        except VisionBackendError as error:
            result = {"backend": profile.backend, "ready": False, "reason": error.reason, "message": error.user_message}
        return {
            **result,
            "model": profile.model,
            "profile_revision": profile.revision,
            "timeout_seconds": min(300, max(1, config.settings.llm_timeout)),
            "max_parallelism": 30 if profile.backend == "litellm" else 1,
            "chat_available": config.settings.chat_enabled and profile.backend == "litellm",
        }
    finally:
        current_profile.reset(token)


def _mutate_profiles(mutate: Callable[[PersistentSettings], None]) -> PersistentSettings:
    """Preserve the public validation error while committing one transaction."""
    try:
        return mutate_settings(mutate)
    except ValidationError:
        raise HTTPException(
            status_code=400, detail="Profiles must have exactly one primary and at most one fallback"
        ) from None


# ============================================================================
# Endpoints
# ============================================================================


@router.get("/llm/profiles", response_model=ProfileListResponse)
async def list_profiles() -> ProfileListResponse:
    """List all LLM profiles (API keys masked)."""
    clear_settings_cache()
    settings = load_settings()

    profiles = [_profile_to_response(p) for p in settings.llm_profiles]
    return ProfileListResponse(profiles=profiles)


@router.post("/llm/profiles", response_model=ProfileResponse, status_code=201)
async def create_profile(request: ProfileCreateRequest) -> ProfileResponse:
    """Create a new LLM profile."""

    if request.backend == "codex_cli" and request.status == ProfileStatus.FALLBACK:
        raise HTTPException(status_code=422, detail="Codex cannot be an automatic fallback")

    def mutate(settings: PersistentSettings) -> None:
        # Check for duplicate name
        for p in settings.llm_profiles:
            if p.name == request.name:
                raise HTTPException(status_code=409, detail=f"Profile '{request.name}' already exists")

        # If this is the first profile, make it active
        status = request.status
        if not settings.llm_profiles:
            status = ProfileStatus.PRIMARY
            logger.info("First profile created, setting as primary")

        new_profile = ModelProfile(
            name=request.name,
            model=request.model,
            backend=request.backend,
            api_key=SecretStr(request.api_key) if request.api_key else None,
            api_base=request.api_base,
            status=status,
        )

        if status in (ProfileStatus.PRIMARY, ProfileStatus.FALLBACK):
            for profile in settings.llm_profiles:
                if profile.status == status:
                    profile.status = ProfileStatus.OFF

        settings.llm_profiles.append(new_profile)

    settings = _mutate_profiles(mutate)
    logger.info("LLM profile mutation saved: create_profile")
    return _profile_to_response(_find_profile(settings, request.name)[1])


@router.put("/llm/profiles/{name}", response_model=ProfileResponse)
async def update_profile(name: str, request: ProfileUpdateRequest) -> ProfileResponse:
    """Update an existing LLM profile."""

    def mutate(settings: PersistentSettings) -> None:
        _, profile = _find_profile(settings, name)

        # Handle renaming
        if request.new_name is not None and request.new_name != name:
            # Check for duplicate name
            for p in settings.llm_profiles:
                if p.name == request.new_name:
                    raise HTTPException(status_code=409, detail=f"Profile '{request.new_name}' already exists")
            profile.name = request.new_name
            logger.info(f"Renamed LLM profile: {name} -> {request.new_name}")

        # Update fields if provided
        if request.model is not None:
            profile.model = request.model

        if request.backend is not None:
            profile.backend = request.backend
        if request.api_base is not None:
            profile.api_base = request.api_base if request.api_base else None

        # Handle api_key specially
        if request.api_key is not None:
            if request.api_key == "":
                profile.api_key = None  # Clear the key
            else:
                profile.api_key = SecretStr(request.api_key)

        if request.status is not None:
            new_status = request.status

            # If setting to active, deactivate others
            if new_status == ProfileStatus.PRIMARY:
                for p in settings.llm_profiles:
                    if p.status == ProfileStatus.PRIMARY:
                        p.status = ProfileStatus.OFF

            # If setting to fallback, remove other fallbacks
            if new_status == ProfileStatus.FALLBACK:
                for p in settings.llm_profiles:
                    if p.status == ProfileStatus.FALLBACK:
                        p.status = ProfileStatus.OFF

            profile.status = new_status

    settings = _mutate_profiles(mutate)
    logger.info("LLM profile mutation saved: update_profile")
    return _profile_to_response(_find_profile(settings, request.new_name if request.new_name is not None else name)[1])


@router.delete("/llm/profiles/{name}", status_code=204)
async def delete_profile(name: str) -> None:
    """Delete an LLM profile."""

    def mutate(settings: PersistentSettings) -> None:
        idx, profile = _find_profile(settings, name)
        was_active = profile.status == ProfileStatus.PRIMARY

        # Remove the profile by index
        del settings.llm_profiles[idx]

        # If deleted the active profile, activate the first remaining one
        if was_active and settings.llm_profiles:
            settings.llm_profiles[0].status = ProfileStatus.PRIMARY
            logger.info(f"Activated '{settings.llm_profiles[0].name}' after deleting primary profile")

    _mutate_profiles(mutate)
    logger.info("LLM profile mutation saved: delete_profile")


@router.post("/llm/profiles/{name}/activate", response_model=ProfileResponse)
async def activate_profile(name: str) -> ProfileResponse:
    """Set a profile as the active one."""

    def mutate(settings: PersistentSettings) -> None:
        _, profile = _find_profile(settings, name)

        # Deactivate current primary
        for p in settings.llm_profiles:
            if p.status == ProfileStatus.PRIMARY:
                p.status = ProfileStatus.OFF

        # Activate the target profile (already in the list, mutated in-place)
        profile.status = ProfileStatus.PRIMARY

    settings = _mutate_profiles(mutate)
    logger.info("LLM profile mutation saved: activate_profile")
    return _profile_to_response(_find_profile(settings, name)[1])


@router.post("/llm/profiles/{name}/test", response_model=TestConnectionResponse)
async def test_profile_connection(name: str, request: TestConnectionRequest | None = None) -> TestConnectionResponse:
    """Test connection to an LLM profile.

    Optionally override settings for testing before saving.
    """

    clear_settings_cache()
    settings = load_settings()

    _, profile = _find_profile(settings, name)

    kind = request.backend if request and request.backend is not None else profile_backend(profile)
    if kind != "litellm":
        pinned = replace(
            resolve_vision_profile(), backend=kind, model=(request.model if request else profile.model) or None
        )
        token = current_profile.set(pinned)
        try:
            async with asyncio.timeout(15):
                state = await CodexBackend().readiness() if kind == "codex_cli" else None
            return TestConnectionResponse(
                success=bool(state and state.ready), message="Ready" if state and state.ready else "Not ready"
            )
        except TimeoutError, VisionBackendError:
            return TestConnectionResponse(success=False, message="Codex is not ready. Check the host worker and login.")
        finally:
            current_profile.reset(token)

    # Use overrides if provided, otherwise use saved values
    model = request.model if request and request.model else profile.model
    api_key = (
        request.api_key
        if request and request.api_key
        else (profile.api_key.get_secret_value() if profile.api_key else None)
    )
    api_base = request.api_base if request and request.api_base else profile.api_base

    try:
        # Simple completion test
        response = await litellm.acompletion(
            model=model,
            messages=[{"role": "user", "content": "Say 'connection successful' in exactly two words."}],
            api_key=api_key,
            api_base=api_base,
            max_tokens=10,
            timeout=15,
        )

        model_info = {
            "model": response.model,
            "provider": getattr(response, "_hidden_params", {}).get("custom_llm_provider", "unknown"),
        }

        return TestConnectionResponse(
            success=True,
            message="Connection successful",
            model_info=model_info,
        )

    except AuthenticationError:
        logger.warning(f"Authentication failed testing profile {name}")
        return TestConnectionResponse(
            success=False,
            message="Authentication failed. Check your API key.",
        )

    except NotFoundError:
        logger.warning(f"Model not found testing profile {name}")
        return TestConnectionResponse(
            success=False,
            message=f"Model '{model}' not found. Check the model name.",
        )

    except APIConnectionError:
        logger.warning(f"Connection error testing profile {name}")
        return TestConnectionResponse(
            success=False,
            message=f"Could not connect to API. Check api_base URL: {api_base or 'default'}",
        )

    except Exception as e:
        logger.error(f"Error testing profile {name}: {type(e).__name__}")
        return TestConnectionResponse(
            success=False,
            message="Connection test failed. Check the provider configuration.",
        )
