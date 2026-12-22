"""API do assistente. Suba com: uv run python -m aurora.api"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from weakref import WeakValueDictionary

import uvicorn
from fastapi import FastAPI, HTTPException
from google.adk.agents.invocation_context import LlmCallsLimitExceededError
from google.adk.sessions import Session
from google.genai.errors import APIError
from pydantic import BaseModel, Field

from . import condominio, conversas
from .config import HOST, PORTA, exigir_chave

registro = logging.getLogger("aurora")


@asynccontextmanager
async def _ciclo_de_vida(_: FastAPI) -> AsyncIterator[None]:
    condominio.preparar()
    yield


app = FastAPI(title="Assistente do Residencial Aurora", lifespan=_ciclo_de_vida)

# Uma execução por vez em cada sessão: a segunda resposta à mesma confirmação espera a
# primeira terminar e já a encontra respondida.
_travas: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


class NovaSessao(BaseModel):
    apartamento: str


class SessaoCriada(BaseModel):
    session_id: str


class Mensagem(BaseModel):
    texto: str = Field(min_length=1)


class RespostaConfirmacao(BaseModel):
    id: str
    confirmado: bool = Field(strict=True)  # só true e false do JSON; "on" e 1 recebem 422


class ConfirmacaoPendente(BaseModel):
    id: str
    acao: str
    detalhes: dict[str, Any]


class RespostaAssistente(BaseModel):
    resposta: str
    confirmacoes_pendentes: list[ConfirmacaoPendente]


class Reserva(BaseModel):
    codigo: str
    area: str
    data: str


class Visitante(BaseModel):
    nome: str
    data: str


async def _sessao_ou_404(session_id: str) -> Session:
    sessao = await conversas.buscar_sessao(session_id)
    if sessao is None:
        raise HTTPException(404, "Sessão não encontrada.")
    return sessao


def _apartamento_ou_404(apartamento: str) -> str:
    if apartamento not in condominio.apartamentos():
        raise HTTPException(404, "Apartamento não encontrado.")
    return apartamento


@asynccontextmanager
async def _falhas_do_modelo() -> AsyncIterator[None]:
    """Troca falhas do Gemini por um 503 explicado, em vez de um 500 genérico."""
    try:
        yield
    except (APIError, LlmCallsLimitExceededError) as erro:
        registro.error("Falha ao chamar o modelo: %s", erro)
        raise HTTPException(
            503, "O modelo não respondeu agora. Tente de novo em instantes."
        ) from erro


async def _montar_resposta(session_id: str, texto: str) -> RespostaAssistente:
    abertas = conversas.pendencias(await _sessao_ou_404(session_id))
    return RespostaAssistente(
        resposta=texto,
        confirmacoes_pendentes=[
            ConfirmacaoPendente(id=p.id, acao=p.acao, detalhes=p.detalhes) for p in abertas
        ],
    )


@app.post("/sessoes", status_code=201)
async def criar_sessao(corpo: NovaSessao) -> SessaoCriada:
    apartamento = _apartamento_ou_404(corpo.apartamento)
    return SessaoCriada(session_id=await conversas.criar_sessao(apartamento))


@app.post("/sessoes/{session_id}/mensagens")
async def enviar_mensagem(session_id: str, corpo: Mensagem) -> RespostaAssistente:
    async with _travas.setdefault(session_id, asyncio.Lock()):
        await _sessao_ou_404(session_id)
        async with _falhas_do_modelo():
            texto = await conversas.enviar_mensagem(session_id, corpo.texto)
        return await _montar_resposta(session_id, texto)


@app.post("/sessoes/{session_id}/confirmacoes")
async def responder_confirmacao(session_id: str, corpo: RespostaConfirmacao) -> RespostaAssistente:
    async with _travas.setdefault(session_id, asyncio.Lock()):
        abertas = conversas.pendencias(await _sessao_ou_404(session_id))
        pendencia = next((p for p in abertas if p.id == corpo.id), None)
        if pendencia is None:
            raise HTTPException(409, "Não existe confirmação pendente com esse id nesta sessão.")
        async with _falhas_do_modelo():
            texto = await conversas.responder_confirmacao(session_id, pendencia, corpo.confirmado)
        return await _montar_resposta(session_id, texto)


@app.get("/sessoes/{session_id}/eventos")
async def listar_eventos(session_id: str) -> list[dict[str, Any]]:
    sessao = await _sessao_ou_404(session_id)
    return [evento.model_dump(mode="json", exclude_none=True) for evento in sessao.events]


# Rotas de verificação: leem o banco direto, sem passar pelo modelo.


@app.get("/apartamentos/{apartamento}/reservas")
def listar_reservas(apartamento: str) -> list[Reserva]:
    return [Reserva(**r) for r in condominio.listar_reservas(_apartamento_ou_404(apartamento))]


@app.get("/apartamentos/{apartamento}/visitantes")
def listar_visitantes(apartamento: str) -> list[Visitante]:
    return [Visitante(**v) for v in condominio.listar_visitantes(_apartamento_ou_404(apartamento))]


if __name__ == "__main__":
    exigir_chave()
    uvicorn.run(app, host=HOST, port=PORTA)
