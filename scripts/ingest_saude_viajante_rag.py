#!/usr/bin/env python3
"""Coleta, gera embeddings e ingere o corpus Saúde do Viajante no Postgres via Trino.

Tabela: postgres.aurya.athena_viajante_chunks
Embeddings: Amazon Titan Text Embeddings v2 (1024 dimensões, normalizados)
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import boto3
from dotenv import load_dotenv

from scripts.collect_saude_viajante import (
    EMBED_DIM,
    EMBED_MODEL,
    collect_corpus,
)
from src.core.trino import TrinoConnection

load_dotenv()

TABLE = "postgres.aurya.athena_viajante_chunks"
TABLE_NEW = f"{TABLE}_new"
TABLE_OLD = f"{TABLE}_old"
INSERT_BATCH = 20

COLUMNS = [
    "chunk_id",
    "section_id",
    "ordem",
    "url",
    "tab",
    "section_path",
    "display_text",
    "embed_text",
    "embedding",
    "embedding_model",
    "dims",
    "content_hash",
    "fetched_at",
    "page_modified",
    "corpus_version",
]


def _embed(client, text: str) -> list[float]:
    body = json.dumps({"inputText": text, "dimensions": EMBED_DIM, "normalize": True})
    response = client.invoke_model(
        modelId=EMBED_MODEL,
        body=body,
        contentType="application/json",
        accept="application/json",
    )
    return json.loads(response["body"].read())["embedding"]


def _literal(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def _insert(engine, table: str, rows: list[tuple]) -> None:
    for start in range(0, len(rows), INSERT_BATCH):
        batch = rows[start : start + INSERT_BATCH]
        values = ", ".join(
            "(" + ", ".join(_literal(value) for value in row) + ")"
            for row in batch
        )
        sql = f"INSERT INTO {table} ({', '.join(COLUMNS)}) VALUES {values}"
        with engine.begin() as connection:
            connection.exec_driver_sql(sql)


def _load_jsonl(path: Path) -> list[dict]:
    chunks = []
    with path.open(encoding="utf-8") as file:
        for line in file:
            line = line.strip()
            if line:
                chunks.append(json.loads(line))
    return chunks


def _create_table(engine, table: str) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql(f"DROP TABLE IF EXISTS {table}")
        connection.exec_driver_sql(
            f"CREATE TABLE {table} ("
            "chunk_id VARCHAR, section_id VARCHAR, ordem INTEGER, url VARCHAR, tab VARCHAR, "
            "section_path VARCHAR, display_text VARCHAR, embed_text VARCHAR, embedding VARCHAR, "
            "embedding_model VARCHAR, dims INTEGER, content_hash VARCHAR, fetched_at VARCHAR, "
            "page_modified VARCHAR, corpus_version VARCHAR)"
        )


def _swap_tables(engine) -> None:
    with engine.begin() as connection:
        existing = {
            row[0]
            for row in connection.exec_driver_sql("SHOW TABLES FROM postgres.aurya").fetchall()
        }
        connection.exec_driver_sql(f"DROP TABLE IF EXISTS {TABLE_OLD}")
        if TABLE in existing:
            connection.exec_driver_sql(
                f"ALTER TABLE {TABLE} RENAME TO {TABLE.split('.')[-1]}_old"
            )
        connection.exec_driver_sql(
            f"ALTER TABLE {TABLE_NEW} RENAME TO {TABLE.split('.')[-1]}"
        )
        connection.exec_driver_sql(f"DROP TABLE IF EXISTS {TABLE_OLD}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingere o corpus Saúde do Viajante.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "data" / "saude-viajante",
        help="Diretório para snapshots HTML e chunks.jsonl.",
    )
    parser.add_argument(
        "--from-jsonl",
        type=Path,
        default=None,
        help="Usa um chunks.jsonl já coletado em vez de buscar as páginas.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Somente coleta/valida e grava snapshots + JSONL, sem embeddings nem banco.",
    )
    args = parser.parse_args()

    if args.from_jsonl:
        chunks = _load_jsonl(args.from_jsonl)
        print(f"[Ingest] {len(chunks)} chunks carregados de {args.from_jsonl}")
    else:
        chunks = collect_corpus(args.out_dir)

    if args.dry_run:
        print("[Ingest] Dry-run concluído (sem embeddings nem banco).")
        return

    region = os.getenv("AWS_REGION", "us-east-1")
    client = boto3.client("bedrock-runtime", region_name=region)
    rows: list[tuple] = []
    for index, chunk in enumerate(chunks, start=1):
        embedding = _embed(client, chunk["embed_text"])
        rows.append(
            (
                chunk["chunk_id"],
                chunk["section_id"],
                int(chunk["ordem"]),
                chunk["url"],
                chunk["tab"],
                chunk["section_path"],
                chunk["display_text"],
                chunk["embed_text"],
                json.dumps(embedding),
                EMBED_MODEL,
                EMBED_DIM,
                chunk["content_hash"],
                chunk["fetched_at"],
                chunk.get("page_modified", ""),
                chunk["corpus_version"],
            )
        )
        if index % 10 == 0 or index == len(chunks):
            print(f"[Ingest] Embeddings: {index}/{len(chunks)}")

    engine = TrinoConnection.get_engine("iesb")
    _create_table(engine, TABLE_NEW)
    _insert(engine, TABLE_NEW, rows)

    with engine.connect() as connection:
        count = connection.exec_driver_sql(f"SELECT COUNT(*) FROM {TABLE_NEW}").scalar()
    if count != len(rows):
        raise RuntimeError(f"Validação falhou: {count} linhas gravadas, esperado {len(rows)}")

    _swap_tables(engine)

    with engine.connect() as connection:
        active_count = connection.exec_driver_sql(f"SELECT COUNT(*) FROM {TABLE}").scalar()
    print(
        f"[Ingest] OK — {active_count} chunks em {TABLE} "
        f"(versão {chunks[0]['corpus_version']}, {EMBED_MODEL}, {EMBED_DIM}d)"
    )
    print("[Ingest] Reinicie o pod do backend para recarregar o cache do corpus.")


if __name__ == "__main__":
    main()
