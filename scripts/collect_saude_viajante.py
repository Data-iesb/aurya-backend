#!/usr/bin/env python3
"""Coleta e estruturação do corpus "Saúde do Viajante" (Ministério da Saúde).

Gera snapshots HTML, um JSONL de seções/chunks e valida a estrutura extraída.
Não faz embeddings nem acessa o banco — isso fica no script de ingestão.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup, Tag

BASE_URL = "https://www.gov.br/saude/pt-br/assuntos/saude-de-a-a-z/s/saude-do-viajante"
USER_AGENT = "DataIESB-AthenaViajante/1.0 (+https://dataiesb.com)"

SOURCES: list[dict[str, Any]] = [
    {"slug": "saude-do-viajante", "tab": "Saúde do Viajante", "url": BASE_URL, "tables": 0},
    {"slug": "cuidados-basicos", "tab": "Cuidados Básicos", "url": f"{BASE_URL}/cuidados-basicos", "tables": 0},
    {"slug": "cuidados-gerais", "tab": "Cuidados Gerais", "url": f"{BASE_URL}/cuidados-gerais", "tables": 0},
    {"slug": "brasileiros-no-exterior", "tab": "Brasileiros no Exterior", "url": f"{BASE_URL}/brasileiros-no-exterior", "tables": 0},
    {"slug": "proteja-se", "tab": "Proteja-se!", "url": f"{BASE_URL}/proteja-se", "tables": 1},
    {"slug": "durante-sua-estadia", "tab": "Durante sua Estadia", "url": f"{BASE_URL}/durante-sua-estadia", "tables": 0},
    {"slug": "gestantes-e-mulheres-em-idade-fertil", "tab": "Gestantes e Mulheres em Idade Fértil", "url": f"{BASE_URL}/gestantes-e-mulheres-em-idade-fertil", "tables": 0},
    {"slug": "cdam", "tab": "CDAM", "url": f"{BASE_URL}/cdam", "tables": 1},
    {"slug": "centros-de-apoio-a-saude-do-viajante", "tab": "Centros de Apoio à Saúde do Viajante", "url": f"{BASE_URL}/centros-de-apoio-a-saude-do-viajante", "tables": 1},
    {"slug": "vacina-para-viajantes", "tab": "Vacina para Viajantes", "url": f"{BASE_URL}/vacina-para-viajantes", "tables": 1},
]

EMBED_MODEL = "amazon.titan-embed-text-v2:0"
EMBED_DIM = 1024

MIN_PAGE_CHARS = 800
MIN_TOTAL_CHARS = 20000

INPUT_HEADING_CLASSES = {"civp", "titulo-final"}
BLOCK_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "ul", "ol", "table"}


def _normalize_inline(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()


def _source_by_slug(slug: str) -> dict[str, Any]:
    for source in SOURCES:
        if source["slug"] == slug:
            return source
    raise KeyError(slug)


def fetch_html(url: str, timeout: int = 30) -> tuple[str, dict[str, str]]:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if status != 200:
                raise RuntimeError(f"HTTP {status} ao buscar {url}")
            charset = response.headers.get_content_charset() or "utf-8"
            headers = {k.lower(): v for k, v in response.headers.items()}
            return response.read().decode(charset, "replace"), headers
    except (HTTPError, URLError) as exc:
        raise RuntimeError(f"Falha ao buscar {url}: {exc}") from exc


def _remove_boilerplate(content: Tag) -> None:
    for element in content.select(".linha-discreta, script, style, noscript"):
        element.decompose()

    for row in list(content.find_all("div", class_="row", recursive=False)):
        text = _normalize_inline(row.get_text(" ", strip=True))
        if not text:
            row.decompose()
            continue
        if "Vaccine Safety Net" in text or text.startswith("Ouvidoria-Geral do SUS"):
            row.decompose()
            continue
        # Linha de navegação das abas (somente links, sem conteúdo textual própria).
        if not row.find(list(BLOCK_TAGS)) and row.find("a"):
            row.decompose()


def _cell_text(cell: Tag) -> str:
    block_elements = [
        child
        for child in cell.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6"])
        if not child.find_parent(["p", "h1", "h2", "h3", "h4", "h5", "h6"])
    ]
    if not block_elements:
        return _normalize_inline(cell.get_text(" ", strip=True))
    parts = [_normalize_inline(element.get_text(" ", strip=True)) for element in block_elements]
    return "\n".join(part for part in parts if part)


def _table_text(table: Tag) -> tuple[str, str]:
    rows: list[list[str]] = []
    for tr in table.find_all("tr"):
        cells = [_cell_text(cell) for cell in tr.find_all(["td", "th"], recursive=False)]
        if any(cells):
            rows.append(cells)

    if not rows:
        return "", ""

    if len(rows) == 1:
        text = "\n\n".join(cell for cell in rows[0] if cell)
        return text, text

    lines: list[str] = []
    for row in rows:
        if len(row) == 2:
            line = f"{row[0]}: {row[1]}"
        else:
            line = " — ".join(cell for cell in row if cell)
        if line.strip():
            lines.append(line)
    text = "\n".join(lines)
    return text, text


def _extract_blocks(content: Tag) -> list[tuple[str, Any]]:
    _remove_boilerplate(content)
    blocks: list[tuple[str, Any]] = []

    def walk(node: Tag) -> None:
        for child in node.children:
            if not isinstance(child, Tag):
                continue
            if child.name in ("script", "style", "noscript", "nav", "footer", "header", "form", "aside"):
                continue
            classes = set(child.get("class", []))

            if child.name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                text = _normalize_inline(child.get_text(" ", strip=True))
                if text:
                    blocks.append(("heading", (int(child.name[1]), text)))
                continue

            if classes & INPUT_HEADING_CLASSES:
                text = _normalize_inline(child.get_text(" ", strip=True))
                if text:
                    blocks.append(("heading", (2, text)))
                continue

            if child.name == "p" or "importante" in classes:
                text = _normalize_inline(child.get_text(" ", strip=True))
                if text:
                    blocks.append(("paragraph", text))
                continue

            if child.name in ("ul", "ol"):
                items = [
                    _normalize_inline(li.get_text(" ", strip=True))
                    for li in child.find_all("li", recursive=False)
                ]
                items = [item for item in items if item]
                if items:
                    blocks.append(("list", items))
                continue

            if child.name == "table":
                display, embed = _table_text(child)
                if display:
                    blocks.append(("table", (display, embed)))
                continue

            walk(child)

    walk(content)
    return blocks


def _render_blocks(blocks: list[tuple[str, Any]]) -> tuple[str, str]:
    display_parts: list[str] = []
    embed_parts: list[str] = []
    for kind, value in blocks:
        if kind == "paragraph":
            display_parts.append(value)
            embed_parts.append(value)
        elif kind == "list":
            rendered = "\n".join(f"- {item}" for item in value)
            display_parts.append(rendered)
            embed_parts.append(rendered)
        elif kind == "table":
            display, embed = value
            display_parts.append(display)
            embed_parts.append(embed)
    return "\n\n".join(display_parts).strip(), "\n\n".join(embed_parts).strip()


def extract_chunks(html: str, source: dict[str, Any], fetched_at: str, page_modified: str) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    content = soup.select_one("#content") or soup.select_one("main#main-content")
    if content is None:
        raise RuntimeError(f"Seletor de conteúdo não encontrado em {source['url']}")

    blocks = _extract_blocks(content)
    table_count = sum(1 for kind, _ in blocks if kind == "table")
    expected_tables = source.get("tables")
    if expected_tables is not None and table_count != expected_tables:
        raise RuntimeError(
            f"Tabelas em {source['slug']}: esperado {expected_tables}, encontrado {table_count}"
        )

    sections: list[dict[str, Any]] = []
    stack: dict[int, str] = {}
    current_path: list[str] = []
    current_blocks: list[tuple[str, Any]] = []
    page_title = source["tab"]

    def flush() -> None:
        if not current_blocks:
            return
        display_text, embed_body = _render_blocks(current_blocks)
        if not display_text:
            return
        section_path = " › ".join(current_path)
        sections.append(
            {
                "url": source["url"],
                "tab": source["tab"],
                "page_title": page_title,
                "section_path": section_path,
                "display_text": display_text,
                "embed_text": "\n".join(
                    part for part in (source["tab"], section_path, embed_body) if part
                ),
                "fetched_at": fetched_at,
                "page_modified": page_modified,
            }
        )

    for kind, value in blocks:
        if kind == "heading":
            level, text = value
            if level == 1:
                page_title = text
                continue
            flush()
            current_blocks = []
            stack[level] = text
            for other_level in [lv for lv in stack if lv > level]:
                del stack[other_level]
            current_path = [stack[lv] for lv in sorted(stack)]
        else:
            current_blocks.append((kind, value))
    flush()

    if not sections:
        raise RuntimeError(f"Nenhuma seção extraída de {source['url']}")

    total_chars = sum(len(section["display_text"]) for section in sections)
    if total_chars < MIN_PAGE_CHARS:
        raise RuntimeError(
            f"Conteúdo extraído de {source['slug']} pequeno demais ({total_chars} chars)"
        )

    return sections


def collect_corpus(out_dir: Path | None = None, timeout: int = 30) -> list[dict[str, Any]]:
    """Baixa e estrutura todas as páginas; opcionalmente salva snapshots e JSONL."""
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    corpus_version = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    snapshots_dir = out_dir / "snapshots" if out_dir else None
    if snapshots_dir:
        snapshots_dir.mkdir(parents=True, exist_ok=True)

    chunks: list[dict[str, Any]] = []
    pages: list[dict[str, Any]] = []
    total_chars = 0

    for index, source in enumerate(SOURCES, start=1):
        html, headers = fetch_html(source["url"], timeout=timeout)
        page_modified = headers.get("last-modified", "")
        if snapshots_dir:
            snapshot_path = snapshots_dir / f"{index:02d}-{source['slug']}.html"
            snapshot_path.write_text(html, encoding="utf-8")

        sections = extract_chunks(html, source, fetched_at, page_modified)
        pages.append(
            {
                "slug": source["slug"],
                "tab": source["tab"],
                "url": source["url"],
                "page_modified": page_modified,
                "sections": len(sections),
                "chars": sum(len(section["display_text"]) for section in sections),
            }
        )
        for ordinal, section in enumerate(sections):
            display_text = section["display_text"]
            total_chars += len(display_text)
            chunk_id = hashlib.sha1(
                f"{section['url']}|{section['section_path']}|{ordinal}".encode("utf-8")
            ).hexdigest()[:16]
            content_hash = hashlib.sha256(
                f"{section['tab']}\n{section['section_path']}\n{display_text}".encode("utf-8")
            ).hexdigest()
            ordem = len(chunks) + 1
            chunks.append(
                {
                    "chunk_id": chunk_id,
                    "section_id": f"V{ordem:02d}",
                    "ordem": ordem,
                    "url": section["url"],
                    "tab": section["tab"],
                    "page_title": section["page_title"],
                    "section_path": section["section_path"],
                    "display_text": display_text,
                    "embed_text": section["embed_text"],
                    "fetched_at": section["fetched_at"],
                    "page_modified": section["page_modified"],
                    "content_hash": content_hash,
                    "corpus_version": corpus_version,
                }
            )

    if total_chars < MIN_TOTAL_CHARS:
        raise RuntimeError(f"Total de conteúdo extraído pequeno demais ({total_chars} chars)")

    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        chunks_path = out_dir / "chunks.jsonl"
        with chunks_path.open("w", encoding="utf-8") as file:
            for chunk in chunks:
                file.write(json.dumps(chunk, ensure_ascii=False) + "\n")
        (out_dir / "pages.json").write_text(
            json.dumps(
                {
                    "fetched_at": fetched_at,
                    "corpus_version": corpus_version,
                    "total_chars": total_chars,
                    "pages": pages,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    print(
        f"[Coleta] {len(SOURCES)} páginas | {len(chunks)} seções | {total_chars} caracteres | versão {corpus_version}"
    )
    for page in pages:
        print(f"  - {page['tab']}: {page['sections']} seções, {page['chars']} chars")
    return chunks


def main() -> None:
    parser = argparse.ArgumentParser(description="Coleta o corpus Saúde do Viajante.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "data" / "saude-viajante",
        help="Diretório para snapshots HTML, chunks.jsonl e pages.json.",
    )
    args = parser.parse_args()
    collect_corpus(args.out_dir)


if __name__ == "__main__":
    main()
