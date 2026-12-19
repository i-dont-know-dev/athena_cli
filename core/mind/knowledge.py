"""База знаний смысл-ядра: факты, вывод и структурные аналогии.

Факты — простые тройки (subject, relation, object) с основами слов из
core.mind.grammar. Хранятся в data/memory/knowledge.json (data/ защищена от
обновлений). Ничего не заучено про конкретные темы: правила только про форму
(«X — это Y», «X умеет Y», «X живёт в Y»), поэтому база растёт из того, что
говорит человек, что нашлось в словаре/интернете и что вывела логика.
"""

import json
from datetime import datetime
from pathlib import Path

from core import memory
from core.mind import grammar

ROOT = Path(__file__).resolve().parent.parent.parent


def knowledge_file() -> Path:
    """Файл базы знаний: data/memory/knowledge.json (тесты подменяют MEMORY_DIR)."""
    return Path(memory.MEMORY_DIR) / "knowledge.json"

# Сколько фактов хранить (старые вытесняются, кроме выученных правил).
MAX_FACTS = 4000
# Родословная: глубина вывода по «is_a» и «in».
MAX_DEPTH = 6


def _path(path=None) -> Path:
    return Path(path) if path is not None else knowledge_file()


def _clean_fact(item) -> dict:
    if not isinstance(item, dict):
        return {}
    subject = grammar.stem(item.get("subject", ""))
    relation = str(item.get("relation", "")).strip().lower()
    obj = item.get("object", "")
    if not subject or not relation:
        return {}
    if isinstance(obj, str):
        obj = grammar.stem(obj) if obj else ""
    return {
        "subject": subject,
        "relation": relation,
        "object": obj,
        "subject_text": str(item.get("subject_text") or item.get("subject", "")).strip(),
        "object_text": str(item.get("object_text") or item.get("object", "")).strip(),
        "source": str(item.get("source", "user")),
        "confidence": float(item.get("confidence", 0.8)),
        "raw": str(item.get("raw", "")),
        "added": str(item.get("added", "")),
    }


def load_facts(path=None) -> list:
    """Читает факты. Нет файла или битый — пустой список."""
    try:
        data = json.loads(_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(data, dict):
        data = data.get("facts")
    if not isinstance(data, list):
        return []
    facts = []
    for item in data:
        fact = _clean_fact(item)
        if fact:
            facts.append(fact)
    return facts[-MAX_FACTS:]


def save_facts(facts: list, path=None) -> None:
    """Сохраняет факты. Ошибки записи не роняют Athena."""
    payload = {
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "facts": [_clean_fact(f) for f in facts if _clean_fact(f)][-MAX_FACTS:],
    }
    target = _path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
    except OSError:
        pass


class KnowledgeBase:
    """Факты + вывод + аналогии. Всё ключи — основы слов (stem)."""

    def __init__(self, facts=None, path=None):
        self.path = path
        self.facts = [_clean_fact(f) for f in (facts if facts is not None else load_facts(path))]
        self.facts = [f for f in self.facts if f]
        # Правила, выученные от человека: «все X <relation> Y».
        self.rules = []

    # ---------- добавление ----------

    def add(self, subject: str, relation: str, obj, source="user",
            confidence=0.8, raw="", subject_text=None, object_text=None) -> dict:
        """Добавляет факт. Возвращает добавленный факт (или {} для пустого)."""
        fact = _clean_fact({
            "subject": subject, "relation": relation, "object": obj,
            "subject_text": subject_text, "object_text": object_text,
            "source": source, "confidence": confidence, "raw": raw,
            "added": datetime.now().isoformat(timespec="seconds"),
        })
        if not fact:
            return {}
        # Такой же факт уже есть — обновляем источник/уверенность (без дублей).
        for existing in self.facts:
            if (existing["subject"] == fact["subject"]
                    and existing["relation"] == fact["relation"]
                    and existing["object"] == fact["object"]):
                if confidence > existing["confidence"]:
                    existing["confidence"] = fact["confidence"]
                    existing["source"] = fact["source"]
                return existing
        self.facts.append(fact)
        if len(self.facts) > MAX_FACTS:
            # Вытесняем самые старые/менее уверенные факты от людей.
            self.facts.sort(key=lambda f: (f["confidence"], f.get("added", "")))
            self.facts = self.facts[-MAX_FACTS:]
        return fact

    def add_statement(self, text: str, source="user", confidence=0.9) -> list:
        """Разбирает утверждение на факты и добавляет их. Возвращает список."""
        added = []
        for parsed in grammar.parse_statement(text):
            fact = self.add(parsed["subject"], parsed["relation"], parsed["object"],
                            source=source, confidence=confidence, raw=parsed.get("raw", ""),
                            subject_text=parsed.get("subject", ""),
                            object_text=parsed.get("object", ""))
            if fact:
                added.append(fact)
        return added

    def save(self) -> None:
        save_facts(self.facts, self.path)

    # ---------- поиск ----------

    def find(self, subject: str, relation: str = None) -> list:
        """Факты про субъект (необязательно — только с данной связью)."""
        key = grammar.stem(subject)
        found = [f for f in self.facts if f["subject"] == key]
        if relation:
            found = [f for f in found if f["relation"] == relation]
        return sorted(found, key=lambda f: -f["confidence"])

    def find_by_object(self, obj, relation: str = None) -> list:
        key = grammar.stem(obj)
        found = [f for f in self.facts if f["object"] == key]
        if relation:
            found = [f for f in found if f["relation"] == relation]
        return sorted(found, key=lambda f: -f["confidence"])

    def find_verb(self, verb: str, obj=None) -> list:
        """Факты с глагольной связью «verb:<основа>» (кто ест мышей)."""
        rel = "verb:" + grammar.stem_verb(verb)
        found = [f for f in self.facts if f["relation"] == rel]
        if obj:
            key = grammar.stem(obj)
            found = [f for f in found if not f["object"] or f["object"] == key]
        return sorted(found, key=lambda f: -f["confidence"])

    # ---------- вывод ----------

    def is_a_chain(self, subject: str, limit=MAX_DEPTH) -> list:
        """Цепочка «X — это Y»: [кот, животное, ...]."""
        chain = []
        current = grammar.stem(subject)
        seen = set()
        while current and current not in seen and len(chain) < limit:
            seen.add(current)
            chain.append(current)
            facts = self.find(current, "is_a")
            if not facts or not facts[0]["object"]:
                break
            current = facts[0]["object"]
        return chain

    def is_a(self, subject: str, obj: str) -> bool:
        """True, если subject — это obj (сам или через цепочку is_a)."""
        return grammar.stem(obj) in self.is_a_chain(subject)

    def inherit(self, subject: str) -> list:
        """Все факты, которые наследуются по «is_a» (свойства класса)."""
        inherited = []
        for ancestor in self.is_a_chain(subject)[1:]:
            for fact in self.facts:
                if fact["subject"] == ancestor and fact["relation"] != "is_a":
                    inherited.append(fact)
        return inherited

    def facts_for(self, subject: str) -> list:
        """Свои факты + унаследованные (с пометкой chain для объяснения)."""
        own = self.find(subject)
        result = [dict(f) for f in own]
        keys = {(f["subject"], f["relation"], f["object"]) for f in result}
        for fact in self.inherit(subject):
            key = (fact["subject"], fact["relation"], fact["object"])
            if key not in keys:
                inherited = dict(fact)
                inherited["inherited_from"] = fact["subject"]
                result.append(inherited)
                keys.add(key)
        return result

    def where(self, subject: str):
        """Где находится субъект: (место, откуда узнали) или (None, None)."""
        for fact in self.facts_for(subject):
            if fact["relation"] == "in" and fact["object"]:
                return fact["object"], fact.get("inherited_from") or fact["subject"]
        return None, None

    def can(self, subject: str) -> list:
        """Что умеет субъект (своё + унаследованное)."""
        result = []
        for fact in self.facts_for(subject):
            if fact["relation"] == "can" and fact["object"]:
                result.append(fact)
        return result

    def has(self, subject: str) -> list:
        """Что есть у субъекта (своё + унаследованное)."""
        return [f for f in self.facts_for(subject) if f["relation"] == "has" and f["object"]]

    # ---------- аналогии (V3) ----------

    def signature(self, subject: str) -> dict:
        """Сигнатура структуры понятия: {связь: объект} по своим фактам."""
        sig = {}
        for fact in self.find(subject):
            if fact["relation"] == "is_a":
                continue
            sig[fact["relation"]] = fact["object"]
        return sig

    def analogies(self, subject: str, min_common: int = 2) -> list:
        """Похожие по структуре понятия: [(имя, общие связи, отличия)].

        Аналогия — это перенос структуры: если у X и Y совпадают хотя бы
        min_common связей (умеет/живёт/есть/имеет свойство), Y чем-то похож
        на X. Новые понятия можно понимать через уже знакомые.
        """
        mine = self.signature(subject)
        if len(mine) < min_common:
            return []
        others = {}
        for fact in self.facts:
            if fact["relation"] == "is_a":
                continue
            others.setdefault(fact["subject"], {})[fact["relation"]] = fact["object"]
        result = []
        for other, sig in others.items():
            if other == grammar.stem(subject):
                continue
            common = [rel for rel in mine if rel in sig and sig[rel] == mine[rel]]
            if len(common) >= min_common:
                diff = {rel: sig[rel] for rel in sig if rel not in mine or sig[rel] != mine[rel]}
                result.append((other, common, diff))
        result.sort(key=lambda item: -len(item[1]))
        return result

    # ---------- низкоуровневое ----------

    def all_subjects(self) -> list:
        """Все известные субъекты (уникальные)."""
        seen = []
        for fact in self.facts:
            if fact["subject"] and fact["subject"] not in seen:
                seen.append(fact["subject"])
        return seen

    def has_any(self, subject: str) -> bool:
        key = grammar.stem(subject)
        return any(f["subject"] == key or f["object"] == key for f in self.facts)
