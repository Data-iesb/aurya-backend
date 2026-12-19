"""RAG da Athena Copa do Mundo Feminina, cuidados com a saúde (corpus Saúde do Viajante).

O corpus é pequeno (~30 mil caracteres): na v1 todas as seções são carregadas do
Postgres (schema ``aurya``, via Trino) e enviadas em ordem no prompt. Os embeddings
são gerados na ingestão para uma eventual v2 com busca vetorial.
"""

from __future__ import annotations

import re
from functools import lru_cache
from html import escape
from typing import Any

from src.core.trino import TrinoConnection

TABLE = "postgres.aurya.athena_viajante_chunks"
EMBED_MODEL = "amazon.titan-embed-text-v2:0"
EMBED_DIM = 1024

_SECTION_ID_RE = re.compile(r"\[(V\d+)\]")


def _section_label(section: dict[str, Any]) -> str:
    path = section["section_path"]
    return f"{section['tab']} › {path}" if path else section["tab"]


@lru_cache(maxsize=1)
def load_sections() -> tuple[dict[str, Any], ...]:
    """Carrega todas as seções do corpus em ordem (cache até restart do pod)."""
    engine = TrinoConnection.get_engine("iesb")
    with engine.connect() as connection:
        rows = connection.exec_driver_sql(
            "SELECT section_id, chunk_id, ordem, url, tab, section_path, display_text, "
            "embedding_model, dims "
            f"FROM {TABLE} ORDER BY ordem"
        ).fetchall()

    if not rows:
        raise RuntimeError(f"Corpus vazio em {TABLE}")

    sections: list[dict[str, Any]] = []
    for row in rows:
        section = {
            "section_id": str(row[0]),
            "chunk_id": str(row[1]),
            "ordem": int(row[2]),
            "url": str(row[3]),
            "tab": str(row[4]),
            "section_path": str(row[5] or ""),
            "display_text": str(row[6]),
            "embedding_model": str(row[7]),
            "dims": int(row[8]),
        }
        if section["embedding_model"] != EMBED_MODEL or section["dims"] != EMBED_DIM:
            raise RuntimeError(
                "Modelo/dimensões dos embeddings diferentes do esperado: "
                f"{section['embedding_model']} / {section['dims']}"
            )
        sections.append(section)

    print(f"[RAG:viajante] {len(sections)} seções carregadas do banco")
    return tuple(sections)


def build_prompt_context(sections: tuple[dict[str, Any], ...]) -> str:
    parts: list[str] = []
    for section in sections:
        label = _section_label(section)
        parts.append(
            f'<secao id="{escape(section["section_id"], quote=True)}" '
            f'aba="{escape(section["tab"], quote=True)}" '
            f'caminho="{escape(label, quote=True)}">\n'
            f'{section["display_text"]}\n'
            "</secao>"
        )
    return "<secoes>\n" + "\n\n".join(parts) + "\n</secoes>"


def resolve_citations(answer: str, sections: tuple[dict[str, Any], ...]) -> str:
    """Troca [V07] por (Fonte: Aba › Seção) e acrescenta os links consultados."""
    by_id = {section["section_id"]: section for section in sections}
    cited: list[str] = []
    invalid: list[str] = []

    def replace(match: re.Match[str]) -> str:
        section_id = match.group(1)
        section = by_id.get(section_id)
        if not section:
            invalid.append(section_id)
            return ""
        if section_id not in cited:
            cited.append(section_id)
        return f"(Fonte: {_section_label(section)})"

    text = _SECTION_ID_RE.sub(replace, answer)
    text = re.sub(r"[ \t]{2,}", " ", text).strip()

    if invalid:
        print(f"[RAG:viajante] Citações inválidas removidas: {', '.join(sorted(set(invalid)))}")

    if cited:
        lines = [f"- {_section_label(by_id[sid])}: {by_id[sid]['url']}" for sid in cited]
        text += "\n\nFontes consultadas:\n" + "\n".join(lines)

    return text
