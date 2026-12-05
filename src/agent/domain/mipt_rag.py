"""Small deterministic RAG over the numbered MIPT policy documents."""

from __future__ import annotations

import re
from pathlib import Path

from .mipt_models import InfoResult, RuleMatch

STOP_WORDS = {
    "или",
    "если",
    "это",
    "как",
    "что",
    "все",
    "всегда",
    "после",
    "можно",
    "вас",
    "нас",
    "для",
    "при",
    "эти",
    "этот",
    "вариант",
}


def _terms(text: str) -> set[str]:
    words = re.findall(r"[a-zа-я0-9]+", text.casefold().replace("ё", "е"))
    return {word[:5] for word in words if len(word) >= 4 and word not in STOP_WORDS}


class TravelRulesRAG:
    def __init__(self, documents_dir: str | Path):
        self.documents_dir = Path(documents_dir)
        self.rules = self._load_rules()
        if not self.rules:
            raise FileNotFoundError(f"В {self.documents_dir} не найдены правила")

    def _load_rules(self) -> list[RuleMatch]:
        rules = []
        for path in sorted(self.documents_dir.glob("*.md")):
            section = "Общие правила"
            for line in path.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if stripped.startswith("##"):
                    section = stripped.lstrip("#").strip()
                    continue
                match = re.match(r"^(\d+)\.\s+(.+)$", stripped)
                if match:
                    rules.append(
                        RuleMatch(
                            document=path.name,
                            section=section,
                            text=match.group(2),
                            score=0,
                        )
                    )
        return rules

    def search(self, query: str, limit: int = 4) -> list[RuleMatch]:
        query_terms = _terms(query)
        matches = []
        for rule in self.rules:
            terms = _terms(f"{rule.section} {rule.text}")
            score = len(query_terms & terms)
            if score:
                matches.append(rule.model_copy(update={"score": score}))
        matches.sort(key=lambda item: (-item.score, item.document, item.text))
        return matches[:limit]

    def answer(self, query: str) -> InfoResult:
        normalized = query.casefold().replace("ё", "е")
        matches = self.search(query, limit=6)
        if "отмен" in normalized:
            selected = [rule for rule in matches if "отмен" in rule.text.casefold()][:3]
        elif "ночн" in normalized and "прилет" in normalized:
            selected = [
                rule
                for rule in matches
                if "Ночным прилётом" in rule.text or "семей с детьми" in rule.text
            ][:2]
        elif "тур" in normalized and ("лучш" in normalized or "выгодн" in normalized):
            selected = [
                rule
                for rule in self.rules
                if rule.document == "04_package_tours.md"
                and ("10%" in rule.text or "не может быть выбран" in rule.text)
            ]
        elif "тур" in normalized:
            selected = [rule for rule in matches if "тур" in rule.text.casefold()][:3]
        else:
            selected = matches[:2]
        if not selected:
            selected = matches[:2]
        if not selected:
            return InfoResult(
                answer="В предоставленных документах нет правила, которое однозначно отвечает на вопрос."
            )
        answer = " ".join(rule.text for rule in selected)
        return InfoResult(answer=answer, sources=selected)
