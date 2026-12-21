"""Equivalency & synonym dictionary with Active Learning persistence."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from core.config import SYNONYM_DICT_PATH
from core.matcher.normalizer import normalize_course_name


class SynonymDictionary:
    def __init__(self, path: Path = SYNONYM_DICT_PATH):
        self.path = path
        self.equivalencies: dict[str, list[str]] = {}
        self.group_patterns: dict[str, list[str]] = {}
        self.reload()

    def reload(self) -> None:
        if not self.path.exists():
            self.equivalencies = {}
            self.group_patterns = {}
            return
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.equivalencies = {
            normalize_course_name(k): [normalize_course_name(v) for v in vals]
            for k, vals in raw.get("equivalencies", {}).items()
        }
        self.group_patterns = {
            normalize_course_name(k): [normalize_course_name(v) for v in vals]
            for k, vals in raw.get("group_patterns", {}).items()
        }

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "description": "Từ điển chuẩn hóa tên môn học và ánh xạ tương đương học phần (Việt Nam).",
            "equivalencies": self.equivalencies,
            "group_patterns": self.group_patterns,
        }
        self.path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def add_equivalence(self, curriculum_course_name: str, transcript_course_name: str) -> bool:
        """Persist a human-approved equivalence pair (Active Learning)."""
        cur_key = normalize_course_name(curriculum_course_name)
        tr_key = normalize_course_name(transcript_course_name)
        if not cur_key or not tr_key or cur_key == tr_key:
            return False
        existing = self.equivalencies.setdefault(cur_key, [])
        if tr_key not in existing:
            existing.append(tr_key)
            self.save()
            return True
        return False

    def get_synonyms(self, curriculum_course_name: str) -> set[str]:
        key = normalize_course_name(curriculum_course_name)
        syns = {key}
        if key in self.equivalencies:
            syns.update(self.equivalencies[key])
        return syns

    def get_group_prefixes(self, curriculum_course_name: str) -> Optional[list[str]]:
        """Return N-to-1 group matching prefixes if this curriculum course aggregates sub-modules."""
        key = normalize_course_name(curriculum_course_name)
        return self.group_patterns.get(key)
