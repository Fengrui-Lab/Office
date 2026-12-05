from __future__ import annotations

import os

from openai import OpenAI

from smartoffice.agents.llm.json_decision_client import JsonDecisionClient

QWEN_API_BASE = os.getenv(
    "QWEN_API_BASE",
    os.getenv("DASHSCOPE_API_BASE", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
)


class QwenClient(JsonDecisionClient):
    llm_class: str = "QwenClient"
    decision_provider_label = "Qwen"
    decision_extra_body = {"enable_thinking": False}

    def __init__(
        self, model, temperature=0.1, api_key=None, *, enable_thinking=None, **kwargs
    ):
        super().__init__(model, temperature, **kwargs)
        self.provider = "qwen"
        self.enable_thinking = enable_thinking
        # Match the VLLM-compatible client: permit offline construction for
        # configuration/tests, while a real endpoint still rejects EMPTY.
        self.api_key = (
            api_key
            or os.getenv("QWEN_API_KEY")
            or os.getenv("DASHSCOPE_API_KEY")
            or "EMPTY"
        )
        self.base_url = kwargs.get("base_url") or QWEN_API_BASE
        self.api_client = OpenAI(
            api_key=self.api_key,
            base_url=self.base_url,
            timeout=self.request_timeout,
        )

    def chat_completion(self, messages, tools=None):
        thinking_options = {}
        if self.enable_thinking is not None:
            thinking_options = {"extra_body": {"enable_thinking": self.enable_thinking}}
        return self.api_client.chat.completions.create(
            model=self.model,
            messages=messages,
            tools=tools,
            temperature=self.temperature,
            **self.output_token_options(),
            **self.tool_call_options(tools),
            **thinking_options,
        )

    def to_dict(self):
        return {
            "llm_class": self.llm_class,
            "model": self.model,
            "temperature": self.temperature,
            "base_url": self.base_url,
            "parallel_tool_calls": self.parallel_tool_calls,
            "max_output_tokens": self.max_output_tokens,
        }
