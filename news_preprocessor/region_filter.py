"""Filter articles by locally stored Korean administrative place names."""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata

VERSION = "nationwide-region-prefilter-v1"
ALIASES = "서울 서울시 부산 대구 인천 광주 대전 울산 세종시 경기도 강원 충북 충남 전북 전남 경북 경남 제주 수원 성남 의정부 안양 부천 평택 안산 과천 남양주 시흥 의왕 하남 안성 김포 파주 포천 춘천 강릉 속초 충주 천안 아산 군산 익산 목포 여수 순천 포항 창원 김해 서귀포 여의도 광화문 홍대 잠실 강남 강북 강동 강서 목동 성수 압구정 이태원 한남 명동 신촌 합정 망원 노량진 사당 청량리 왕십리 뚝섬 반포 신림 신도림 종로 청계천 경복궁 창덕궁 덕수궁 숭례문 남대문 동대문 서울역 용산역".split()


@lru_cache(maxsize=1)
def _keywords() -> tuple[str, ...]:
    path = Path(__file__).with_name("region_names_nationwide.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    names = data.get("names")
    if not isinstance(names, list) or len(names) < 3000 or not all(isinstance(name, str) and len(name) >= 2 for name in names):
        raise ValueError("전국 지명 사전이 없거나 불완전합니다")
    return tuple(sorted(set(names) | set(ALIASES), key=lambda name: (-len(name), name)))


def _content(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    return re.sub(r"[\[(][^\]\)\n]{1,100}=[^\]\)\n]{1,100}[\])]", " ", text)


def classify_region(title: str, body: str) -> dict:
    text = _content(title) + "\n" + _content(body)
    match = next((name for name in _keywords() if name in text), None)
    return {"exclude": match is None, "reason": "region_reference" if match else "region_uncertain",
            "matches": [match] if match else []}
