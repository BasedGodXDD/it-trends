from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import re
from typing import Iterable


@dataclass(frozen=True)
class Topic:
    id: str
    name: str
    category: str
    description: str
    keywords: tuple[str, ...]
    stackoverflow_tag: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "description": self.description,
            "keywords": list(self.keywords),
            "stackoverflow_tag": self.stackoverflow_tag,
        }


DEFAULT_TOPICS = (
    Topic("ai-agents", "AI-агенты", "Данные", "Системы, которые выполняют многошаговые задачи с помощью моделей и инструментов.", ("ai agent", "ai agents", "agentic ai", "agentic workflow"), "ai-agents"),
    Topic("mcp", "Model Context Protocol", "Разработка", "Открытый протокол подключения моделей к внешним инструментам и данным.", ("model context protocol", "mcp server", "mcp")),
    Topic("rag", "Retrieval-Augmented Generation", "Данные", "Поиск релевантных документов перед генерацией ответа языковой моделью.", ("retrieval augmented generation", "retrieval-augmented generation", "rag")),
    Topic("local-llm", "Локальные языковые модели", "Данные", "Запуск языковых моделей локально или на собственном оборудовании.", ("local llm", "local language model", "small language model", "ollama"), "large-language-model"),
    Topic("python", "Python", "Разработка", "Язык и его экосистема для разработки, данных и автоматизации.", ("python",), "python"),
    Topic("javascript", "JavaScript", "Разработка", "Основной язык интерактивных веб-приложений и серверных инструментов.", ("javascript",), "javascript"),
    Topic("typescript", "TypeScript", "Разработка", "Типизированный JavaScript и инструменты для крупных веб-приложений.", ("typescript",), "typescript"),
    Topic("rust", "Rust", "Разработка", "Системный язык с контролем памяти во время компиляции.", ("rust",), "rust"),
    Topic("go", "Go", "Разработка", "Компилируемый язык, часто используемый для сетевых сервисов и инфраструктуры.", ("golang",), "go"),
    Topic("nodejs", "Node.js", "Разработка", "Среда выполнения JavaScript для серверных приложений и инструментов.", ("node.js", "nodejs"), "node.js"),
    Topic("sqlite", "SQLite", "Данные", "Встраиваемая реляционная база данных без отдельного серверного процесса.", ("sqlite",), "sqlite"),
    Topic("react", "React", "Разработка", "Библиотека для построения пользовательских интерфейсов.", ("react.js", "reactjs", "react"), "reactjs"),
    Topic("nextjs", "Next.js", "Разработка", "Фреймворк React для приложений с серверным рендерингом и маршрутизацией.", ("next.js", "nextjs"), "next.js"),
    Topic("kubernetes", "Kubernetes", "Инфраструктура", "Оркестрация контейнеров и управление распределёнными приложениями.", ("kubernetes", "k8s"), "kubernetes"),
    Topic("postgresql", "PostgreSQL", "Данные", "Реляционная база данных с расширяемой системой типов и индексирования.", ("postgresql", "postgres"), "postgresql"),
    Topic("clickhouse", "ClickHouse", "Данные", "Колоночная аналитическая база данных для больших объёмов событий.", ("clickhouse",), "clickhouse"),
    Topic("webassembly", "WebAssembly", "Разработка", "Компактный формат модулей для запуска кода в браузере и за его пределами.", ("webassembly", "wasm"), "webassembly"),
    Topic("webgpu", "WebGPU", "Разработка", "Веб-интерфейс к графическим и вычислительным возможностям GPU.", ("webgpu",), "webgpu"),
    Topic("passkeys", "Passkeys", "Безопасность", "Аутентификация с криптографическими ключами вместо паролей.", ("passkeys", "passkey", "fido2"), "passkeys"),
    Topic("platform-engineering", "Platform engineering", "Инфраструктура", "Внутренние платформы и инструменты самообслуживания для инженерных команд.", ("platform engineering", "internal developer platform", "developer platform")),
    Topic("opentelemetry", "OpenTelemetry", "Инфраструктура", "Открытые стандарты сбора метрик, трассировок и логов.", ("opentelemetry", "otel"), "opentelemetry"),
    Topic("vector-databases", "Векторные базы данных", "Данные", "Хранилища и индексы для поиска по векторным представлениям.", ("vector database", "vector databases", "vector search"), "vector-database"),
    Topic("supply-chain-security", "Безопасность цепочки поставок", "Безопасность", "Проверка происхождения зависимостей, сборок и программных артефактов.", ("software supply chain", "supply chain security", "sbom", "slsa"), "supply-chain"),
    Topic("edge-computing", "Edge computing", "Инфраструктура", "Выполнение вычислений ближе к устройствам и пользователям.", ("edge computing", "edge runtime", "edge deployment")),
    Topic("open-source-ai", "Открытые модели ИИ", "Данные", "Модели с открытыми весами и инструментами для локального развёртывания.", ("open weight model", "open weights", "open source llm", "qwen", "llama.cpp")),
    Topic("local-first", "Local-first приложения", "Продукты", "Приложения, которые работают на устройстве пользователя и синхронизируются между собой.", ("local-first", "local first", "offline-first", "offline first")),
    Topic("green-software", "Green software", "Продукты", "Практики измерения и снижения энергопотребления программ и инфраструктуры.", ("green software", "sustainable software", "software carbon intensity")),
    Topic("design-tokens", "Дизайн-токены", "Продукты", "Общие значения дизайн-системы, используемые в макетах и интерфейсном коде.", ("design tokens", "design token", "w3c design tokens")),
)

CATEGORIES = ("Разработка", "Данные", "Инфраструктура", "Безопасность", "Продукты")
_DISCOVERY_STOPLIST = {
    "app", "awesome", "code", "developer", "example", "framework", "github",
    "library", "open-source", "package", "project", "repo", "sample", "software",
    "template", "tool", "tools", "tutorial", "web",
}


@lru_cache(maxsize=256)
def _pattern_for(keyword: str) -> re.Pattern[str]:
    words = [re.escape(part) for part in re.split(r"[\s_-]+", keyword.strip()) if part]
    if not words:
        return re.compile(r"(?!x)x")
    phrase = r"[\s_-]+".join(words)
    return re.compile(rf"(?<![a-z0-9]){phrase}(?![a-z0-9])", re.IGNORECASE)


def matching_topic_ids(text: str, topics: Iterable[Topic]) -> set[str]:
    normalized = text.lower()
    matches: set[str] = set()
    for topic in topics:
        if any(_pattern_for(keyword).search(normalized) for keyword in topic.keywords):
            matches.add(topic.id)
    return matches


def discover_tag_topics(
    tag_counts: dict[str, dict[str, dict[str, int]]],
    known_topics: Iterable[Topic],
    minimum_recent_signals: int = 3,
    limit: int = 20,
) -> list[tuple[Topic, dict[str, dict[str, int]]]]:
    known = list(known_topics)
    candidates: list[tuple[str, int, dict[str, dict[str, int]]]] = []
    for slug, source_counts in tag_counts.items():
        normalized = slug.casefold()
        recent = sum(values.get("recent", 0) for values in source_counts.values())
        active_sources = sum(
            values.get("recent", 0) > 0
            for values in source_counts.values()
        )
        if (
            len(normalized) < 3
            or len(normalized) > 40
            or normalized in _DISCOVERY_STOPLIST
            or recent < minimum_recent_signals
            or (active_sources < 2 and recent < 10)
            or matching_topic_ids(normalized.replace("-", " "), known)
        ):
            continue
        candidates.append((normalized, recent, source_counts))

    discovered: list[tuple[Topic, dict[str, dict[str, int]]]] = []
    for slug, _, source_counts in sorted(candidates, key=lambda item: (-item[1], item[0]))[:limit]:
        words = re.sub(r"[._+-]+", " ", slug).split()
        label = " ".join(word.upper() if len(word) <= 2 else word.capitalize() for word in words)
        text = f" {slug.replace('-', ' ')} "
        if any(word in text for word in (" security ", " auth ", " crypto ", " cve ")):
            category = "Безопасность"
        elif any(word in text for word in (" ai ", " llm ", " data ", " database ", " vector ", " model ")):
            category = "Данные"
        elif any(word in text for word in (" cloud ", " infra ", " server ", " container ", " deploy ", " runtime ")):
            category = "Инфраструктура"
        elif any(word in text for word in (" design ", " ui ", " ux ", " product ")):
            category = "Продукты"
        else:
            category = "Разработка"
        has_stackoverflow_signal = sum(
            source_counts.get("stackoverflow", {}).get(period, 0)
            for period in ("recent", "previous")
        ) > 0
        topic = Topic(
            id=f"discovered-{slug}",
            name=label,
            category=category,
            description="Тема автоматически выделена по меткам публичных источников.",
            keywords=(slug, slug.replace("-", " ")),
            stackoverflow_tag=slug if has_stackoverflow_signal else None,
        )
        discovered.append((topic, source_counts))
    return discovered


def topic_from_user_input(
    topic_id: str,
    name: str,
    category: str,
    description: str,
    keywords: list[str],
    stackoverflow_tag: str | None = None,
) -> Topic:
    cleaned: list[str] = []
    seen: set[str] = set()
    for keyword in [name, *keywords]:
        value = keyword.strip()
        if value and value.casefold() not in seen:
            cleaned.append(value)
            seen.add(value.casefold())
    return Topic(
        id=topic_id,
        name=name.strip(),
        category=category,
        description=description.strip() or f"Собственная тема для наблюдения: {name.strip()}.",
        keywords=tuple(cleaned),
        stackoverflow_tag=stackoverflow_tag.strip().lower() if stackoverflow_tag else None,
    )
