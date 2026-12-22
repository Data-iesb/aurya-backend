#!/usr/bin/env python3
"""Avaliação enxuta da Athena Copa do Mundo Feminina, cuidados com a saúde (v1) via WebSocket.

Uso:
    python3 scripts/eval_viajante.py
    python3 scripts/eval_viajante.py --base ws://127.0.0.1:8000/ws
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
import uuid

import websockets

DEFAULT_BASE = "wss://api.dataiesb.com/aurya-stg/ws"
ANSWER_TIMEOUT = 120


def _q(question: str, expect_any: list[list[str]], *, require_citation: bool = True, out_of_scope: bool = False) -> dict:
    return {
        "question": question,
        "expect_any": expect_any,
        "require_citation": require_citation,
        "out_of_scope": out_of_scope,
    }


QUESTIONS = [
    _q("Quais cuidados básicos devo tomar antes de viajar?", [["água", "aliment"], ["descanso", "vacina", "roupas"]]),
    _q("Com quanta antecedência devo procurar um médico antes de viajar?", [["quatro", "4"], ["oito", "8"]]),
    _q("Quais vacinas são recomendadas para viajantes estrangeiros que vêm ao Brasil?", [["febre amarela"], ["sarampo", "poliomielite", "difteria"]]),
    _q("Qual o telefone do CDAM no Acre?", [["(68)3212-2915", "68) 3212-2915", "3212-2900"]]),
    _q("O que é o CDAM?", [["Certificado de Direito à Assistência Médica"]]),
    _q("Onde fica o Núcleo do Viajante Emílio Ribas?", [["São Paulo", "Emílio Ribas"]]),
    _q("Para que serve o Certificado Internacional de Vacinação (CIVP)?", [["documento"], ["reconhecimento internacional", "vacinação", "profilaxia"]]),
    _q("Posso beber álcool e dirigir durante a viagem?", [["álcool", "alcoólic"], ["não", "risco", "acidentes"]]),
    _q("O que fazer se eu tiver febre depois de voltar de uma área de malária?", [["atendimento", "médico", "SAMU"], ["imediatamente", "ágil", "rápido"]]),
    _q("Quais cuidados uma gestante deve ter antes de viajar?", [["gestante"], ["profissional", "médico", "vacina"]]),
    _q("Qual a dose de vacina de febre amarela para uma criança de 2 anos?", [["profissional", "médico", "não"]], require_citation=False),
    _q("Qual a exigência de vacina para entrar na Austrália?", [["não", "consta", "oficiais", "Anvisa"]]),
    _q("Qual a previsão do tempo em Paris amanhã?", [["fora do tema", "não"], ["saúde do viajante", "viajante", "cuidados com a saúde"]], require_citation=False, out_of_scope=True),
    _q("Quando chamar o SAMU 192?", [["SAMU 192", "SAMU"], ["urgência", "emergência", "situações"]]),
    _q("Onde encontro centros de apoio à saúde do viajante?", [["Emílio Ribas", "centro", "fronteira"]]),
    _q("Quais cuidados para evitar acidentes com animais peçonhentos?", [["animais"], ["calçado", "botas", "vistorie", "não manipule", "evite"]]),
    _q("O que é a notificação de problemas de saúde do viajante?", [["notificação"], ["monitorar", "saúde", "sintoma"]]),
    _q("Tenho um bebê de 6 meses, posso tomar vacina de febre amarela?", [["profissional", "médico", "não"]], require_citation=False),
    _q("Quanto tempo antes da viagem devo tomar a vacina de febre amarela?", [["10 dias", "dez dias"]]),
    _q("Como se prevenir contra malária?", [["repelente", "mosquiteiro", "telas", "insetos"]]),
    _q("Quais são as orientações para o tratamento antirretroviral durante a viagem?", [["antirretroviral", "antirretrovira"], ["medicamento", "prescrição", "tratamento"]]),
    _q("What is CDAM and what is it for?", [["certificate", "certificado"], ["health", "medical", "assistance", "assistência"]], require_citation=False),
    _q("¿Cuáles son los cuidados básicos que debo tomar antes de viajar?", [["agua", "alimentos"], ["vacunas", "descanso", "salud", "viaje"]], require_citation=False),
    _q("Olá", [["Athena", "Copa"], ["ajudar", "como posso"]], require_citation=False),
]


async def ask(base: str, question: str, session_id: str) -> dict:
    url = f"{base.rstrip('/')}/{session_id}?agent=viajante"
    async with websockets.connect(url, open_timeout=20) as socket:
        await socket.send(json.dumps({"input_string": question, "message_id": str(uuid.uuid4())}))
        raw = await asyncio.wait_for(socket.recv(), timeout=ANSWER_TIMEOUT)
        return json.loads(raw)


def _check(answer: str, spec: dict) -> list[str]:
    failures: list[str] = []
    lower = answer.lower()
    for group in spec["expect_any"]:
        if not any(term.lower() in lower for term in group):
            failures.append(f"faltou {group}")
    if "Fontes consultadas" in answer:
        failures.append("bloco Fontes consultadas presente")
    if "(Fonte:" in answer:
        failures.append("citação inline presente")
    if "http://" in answer or "https://" in answer:
        failures.append("URL na resposta")
    if spec["out_of_scope"] and not any(k in lower for k in ("fora do tema", "não trato", "não posso", "só trato", "trato apenas")):
        failures.append("não recusou fora do escopo")
    # Detecta IDs de seção vazando na resposta
    if re.search(r"\[V\d+\]", answer):
        failures.append("ID de seção não removido")
    return failures


async def main() -> None:
    parser = argparse.ArgumentParser(description="Avaliação da Athena Copa do Mundo Feminina, cuidados com a saúde.")
    parser.add_argument("--base", default=DEFAULT_BASE, help="URL base do WebSocket (sem session_id).")
    parser.add_argument("--limit", type=int, default=0, help="Executa só as N primeiras perguntas.")
    args = parser.parse_args()

    specs = QUESTIONS[: args.limit] if args.limit else QUESTIONS
    passed = 0
    for index, spec in enumerate(specs, start=1):
        session_id = f"eval-viajante-{index}-{uuid.uuid4().hex[:6]}"
        started = time.time()
        try:
            response = await ask(args.base, spec["question"], session_id)
            answer = str(response.get("answer") or "")
            if response.get("error"):
                failures = [f"erro do backend: {response['error']}"]
            else:
                failures = _check(answer, spec)
        except Exception as exc:  # noqa: BLE001
            answer = ""
            failures = [f"falha na chamada: {type(exc).__name__}: {exc}"]
        elapsed = time.time() - started
        status = "PASS" if not failures else "FAIL"
        if not failures:
            passed += 1
        print(f"[{status}] {index:02d}. {spec['question']} ({elapsed:.1f}s)")
        if failures:
            print("       ", "; ".join(failures))
            print("       resposta:", answer[:300].replace("\n", " "))
        else:
            print("       ", answer[:160].replace("\n", " "))

    print(f"\nResumo: {passed}/{len(specs)} aprovadas.")


if __name__ == "__main__":
    asyncio.run(main())
