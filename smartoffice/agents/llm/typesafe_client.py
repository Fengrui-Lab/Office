"""TypeSafe System One client for Jev decisions."""

# cspell:words typesafe

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from typing import TYPE_CHECKING

from .base_llm import BaseLLM, InvalidDecisionResponse

if TYPE_CHECKING:
    from typesafe_sdk import Content, Question, SystemOneResponse


class TypeSafeJevClient(BaseLLM):
    """Send named questions about state and return the SDK's typed answers."""

    llm_class = "TypeSafeJevClient"
    provider = "typesafe"

    def __init__(
        self,
        model: str = "jev-latest",
        *,
        api_key: str | None = None,
        api_key_env: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
    ) -> None:
        try:
            from typesafe_sdk import RetryPolicy, TypeSafeClient
            from typesafe_sdk.constants import (
                BASE_URL_ENV,
                DEFAULT_BASE_URL,
                DEFAULT_TIMEOUT,
            )
        except ModuleNotFoundError as exc:
            if exc.name != "typesafe_sdk":
                raise
            raise ImportError("Install typesafe-sdk to use TypeSafe Jev") from exc

        timeout_options = {} if timeout is None else {"timeout": timeout}
        super().__init__(model, temperature=0.0, **timeout_options)
        if self.request_timeout is None:
            self.request_timeout = DEFAULT_TIMEOUT
        if not math.isfinite(self.request_timeout) or self.request_timeout <= 0:
            raise ValueError("TypeSafe timeout must be positive and finite")
        if max_retries is not None and (
            type(max_retries) is not int or max_retries < 0
        ):
            raise ValueError("TypeSafe max_retries must be a nonnegative integer")

        endpoint = base_url or os.getenv(BASE_URL_ENV, "").strip() or DEFAULT_BASE_URL
        self.base_url = endpoint.rstrip("/")
        if api_key is None and api_key_env is not None:
            api_key = os.getenv(api_key_env, "").strip()
            if not api_key:
                raise ValueError(f"Missing TypeSafe credential in {api_key_env}")
        if api_key is not None and not api_key.strip():
            raise ValueError("TypeSafe api_key must be nonempty")
        if api_key is None and self.base_url != DEFAULT_BASE_URL:
            # Keep the hosted credential scoped to the hosted service.
            api_key = "local-no-auth"

        self.api_client = TypeSafeClient(
            model=self.model,
            api_key=api_key,
            base_url=self.base_url,
            timeout=self.request_timeout,
            retry=None if max_retries is None else RetryPolicy(max_retries=max_retries),
        )

    def system_one(
        self, state: Content, questions: Mapping[str, Question]
    ) -> SystemOneResponse:
        from typesafe_sdk import TypeSafeAPIResponseValidationError

        try:
            return self.api_client.system_one(state=state, questions=questions)
        except TypeSafeAPIResponseValidationError:
            raise InvalidDecisionResponse(
                "TypeSafe returned an invalid System One response"
            ) from None

    def close(self) -> None:
        self.api_client.close()

    def chat_completion(self, messages, tools=None):
        raise NotImplementedError("Use system_one(state, questions) for Jev decisions")
