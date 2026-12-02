"""Use the corporate router for category classification and weekly briefings."""
from contextlib import contextmanager
from dataclasses import dataclass
import math
import os
from pathlib import Path
import re

from openai import OpenAI
import yaml

DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "llm-router.yaml"


@dataclass(frozen=True)
class BriefingSettings:
    model: str
    api_key_env: str
    api_base: str
    timeout: float
    max_retries: int


def load_settings(path=None):
    path = Path(path or os.getenv("TOWNMAP_BRIEFING_CONFIG") or DEFAULT_CONFIG)
    try:
        router = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except yaml.YAMLError:
        raise ValueError("브리핑 YAML 형식이 올바르지 않습니다") from None
    if not isinstance(router, dict):
        raise ValueError("llm-router.yaml 설정이 올바르지 않습니다")
    groups, providers = router.get("groups"), router.get("providers")
    if not isinstance(groups, list) or not isinstance(providers, list):
        raise ValueError("llm-router.yaml에 groups와 providers가 필요합니다")
    selected = [g for g in groups if isinstance(g, dict) and g.get("name") == router.get("default_group")]
    if len(selected) != 1:
        raise ValueError("llm-router.yaml의 default_group을 확인하세요")
    group = selected[0]
    selected = [p for p in providers if isinstance(p, dict) and p.get("name") == group.get("primary")]
    if len(selected) != 1:
        raise ValueError("llm-router.yaml의 primary provider를 확인하세요")
    provider = selected[0]
    model = provider.get("litellm_model")
    if not isinstance(model, str) or not model.startswith("openai/"):
        raise ValueError("브리핑 provider는 openai/ 접두사의 호환 모델이어야 합니다")
    params = group.get("default_params") or {}
    if not isinstance(params, dict):
        raise ValueError("llm-router.yaml의 default_params를 확인하세요")
    data = {"model": model.removeprefix("openai/"), "api_base": provider.get("api_base"),
            "api_key_env": provider.get("api_key_env"),
            "timeout": params.get("timeout", 120), "max_retries": params.get("max_retries", 2)}
    if not isinstance(data["model"], str) or not data["model"].strip():
        raise ValueError("브리핑 model이 필요합니다")
    if not isinstance(data["api_key_env"], str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", data["api_key_env"]):
        raise ValueError("api_key_env에는 키 값 대신 환경변수 이름을 지정하세요")
    if not isinstance(data["api_base"], str) or not data["api_base"].startswith("https://"):
        raise ValueError("브리핑 api_base에는 HTTPS 서버 주소가 필요합니다")
    if (isinstance(data["timeout"], bool) or not isinstance(data["timeout"], (int, float))
            or not math.isfinite(data["timeout"]) or data["timeout"] <= 0):
        raise ValueError("브리핑 timeout은 양수여야 합니다")
    if type(data["max_retries"]) is not int or data["max_retries"] < 0:
        raise ValueError("브리핑 max_retries는 0 이상의 정수여야 합니다")
    return BriefingSettings(**data)


class BriefingModel:
    def __init__(self, client, settings):
        self.client = client
        self.settings = settings

    @property
    def cache_identity(self):
        return {"provider": "private_api", "model": self.settings.model,
                "api_base": self.settings.api_base}

    def request(self, prompt, payload, schema, max_tokens):
        import json
        response = self.client.chat.completions.create(
            model=self.settings.model, temperature=0, max_tokens=max_tokens,
            extra_body={"chat_template_kwargs": {"thinking": False}},
            response_format={"type": "json_object"},
            messages=[{"role": "system", "content": prompt},
                      {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
        )
        if not response.choices or response.choices[0].finish_reason != "stop":
            raise ValueError("브리핑 응답이 미완료입니다")
        if getattr(response.choices[0].message, "refusal", None):
            raise ValueError("브리핑 모델이 응답을 거절했습니다")
        content = response.choices[0].message.content
        if not isinstance(content, str) or not content.strip():
            raise ValueError("브리핑 응답 내용이 없습니다")
        return schema.model_validate_json(content)


@contextmanager
def open_briefing_model():
    from townmap_config import _load_local_env
    _load_local_env()
    settings = load_settings()
    key = os.getenv(settings.api_key_env, "").strip()
    if not key:
        raise ValueError(f"사내 브리핑용 {settings.api_key_env} 환경변수가 필요합니다 (.env 또는 현재 터미널에 설정)")
    with OpenAI(api_key=key, base_url=settings.api_base,
                timeout=settings.timeout, max_retries=settings.max_retries) as client:
        yield BriefingModel(client, settings)
