"""Execução das conversas: sessão persistida, Runner e confirmações."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import uuid4
from weakref import WeakValueDictionary

from google.adk.agents.run_config import RunConfig
from google.adk.apps import App
from google.adk.events import Event
from google.adk.flows.llm_flows.functions import REQUEST_CONFIRMATION_FUNCTION_CALL_NAME
from google.adk.runners import Runner
from google.adk.sessions import Session
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types

from .agentes import assistente, especialista_reservas, especialista_visitantes
from .condominio import Operacao
from .config import BANCO_SESSOES
from .ferramentas import EM_ANDAMENTO, mensagens_das_tools

APP = "residencial_aurora"
USUARIO = "morador"  # o contrato identifica a conversa só pelo session_id
CONFIG = RunConfig(max_llm_calls=20)  # teto de chamadas ao modelo por mensagem
MARCA_DA_OPERACAO = "operacao"  # só as aprovações com ela podem ser recuperadas


class SessoesEmOrdem(SqliteSessionService):
    """Sessão em SQLite com a ordem de gravação preservada na leitura.

    O serviço do ADK ordena os eventos pelo timestamp e desempata pelo id, que é
    aleatório. O pedido de confirmação e a resposta da tool saem quase juntos, então
    o empate acontece e a ordem relida muda. Aqui cada evento fica sempre depois do
    anterior.
    """

    async def append_event(self, session: Session, event: Event) -> Event:
        if not event.partial:
            event.timestamp = max(event.timestamp, session.last_update_time + 1e-5)
        return await super().append_event(session, event)


BANCO_SESSOES.parent.mkdir(exist_ok=True)
servico_de_sessoes = SessoesEmOrdem(str(BANCO_SESSOES))

runner_principal = Runner(
    app=App(name=APP, root_agent=assistente), session_service=servico_de_sessoes
)

# Quem retoma uma confirmação é o agente que a pediu. O Runner principal escolheria o
# agente pelo último evento da sessão e, se errasse, a aprovação seria aceita sem executar
# nada. Um Runner por especialista tira essa escolha do caminho: nele só há um agente.
runners_de_retomada = {
    agente.name: Runner(
        app=App(name=APP, root_agent=agente.clone()), session_service=servico_de_sessoes
    )
    for agente in (especialista_reservas, especialista_visitantes)
}


# Uma execução por vez em cada sessão: a segunda resposta à mesma confirmação espera a
# primeira terminar e já a encontra respondida. A recuperação usa a mesma trava.
_travas: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


def trava(session_id: str) -> asyncio.Lock:
    return _travas.setdefault(session_id, asyncio.Lock())


@dataclass(frozen=True)
class Pendencia:
    id: str
    chamada: str
    agente: str
    acao: str
    detalhes: dict[str, Any]


async def criar_sessao(apartamento: str) -> str:
    """Cria a sessão; é o único lugar do projeto que grava o apartamento no state."""
    sessao = await servico_de_sessoes.create_session(
        app_name=APP, user_id=USUARIO, state={"apartamento": apartamento}
    )
    return sessao.id


async def buscar_sessao(session_id: str) -> Session | None:
    return await servico_de_sessoes.get_session(
        app_name=APP, user_id=USUARIO, session_id=session_id
    )


def _pedidos_de_confirmacao(sessao: Session) -> dict[str, Pendencia]:
    return {
        chamada.id: Pendencia(
            id=chamada.id,
            chamada=chamada.args["originalFunctionCall"]["id"],
            agente=evento.author,
            acao=chamada.args["originalFunctionCall"]["name"],
            detalhes=chamada.args["toolConfirmation"]["payload"],
        )
        for evento in sessao.events
        for chamada in evento.get_function_calls()
        if chamada.name == REQUEST_CONFIRMATION_FUNCTION_CALL_NAME
        and chamada.id in (evento.long_running_tool_ids or ())
    }


def pendencias(sessao: Session) -> list[Pendencia]:
    """Pedidos de confirmação gravados na sessão que ainda não têm resposta."""
    respondidos = {
        resposta.id
        for evento in sessao.events
        if evento.author == "user"
        for resposta in evento.get_function_responses()
    }
    return [p for p in _pedidos_de_confirmacao(sessao).values() if p.id not in respondidos]


def operacao(sessao: Session, pedido: Pendencia) -> Operacao:
    return Operacao(
        sessao=sessao.id,
        confirmacao=pedido.id,
        agente=pedido.agente,
        apartamento=sessao.state["apartamento"],
        acao=pedido.acao,
        detalhes=pedido.detalhes,
    )


def aprovacoes_em_aberto(sessao: Session | None) -> list[Operacao]:
    """Aprovações gravadas na sessão que ainda não têm um resultado definitivo nela.

    As feitas antes de existir a recuperação não têm a marca e ficam de fora: nelas, o morador já
    foi orientado a refazer o pedido.
    """
    if sessao is None:
        return []
    pedidos = _pedidos_de_confirmacao(sessao)
    abertas: dict[str, Pendencia] = {}
    for evento in sessao.events:
        abertas.pop((evento.custom_metadata or {}).get(MARCA_DA_OPERACAO), None)
        for resposta in evento.get_function_responses():
            conteudo = resposta.response or {}
            if evento.author != "user":
                if conteudo.get("status") != EM_ANDAMENTO:
                    abertas = {i: p for i, p in abertas.items() if p.chamada != resposta.id}
            elif (
                resposta.id in pedidos
                and conteudo.get("confirmed") is True
                and MARCA_DA_OPERACAO in (conteudo.get("payload") or {})
            ):
                abertas[resposta.id] = pedidos[resposta.id]
    return [operacao(sessao, pedido) for pedido in abertas.values()]


async def registrar_desfecho(sessao: Session, aprovada: Operacao, resultado: dict[str, Any]) -> None:
    """Grava na conversa o resultado de uma aprovação concluída depois, pela recuperação."""
    await servico_de_sessoes.append_event(
        sessao,
        Event(
            author=aprovada.agente,
            invocation_id=f"recuperacao-{uuid4()}",
            content=types.ModelContent(resultado["mensagem"]),
            custom_metadata={MARCA_DA_OPERACAO: aprovada.confirmacao, "resultado": resultado},
        ),
    )


async def enviar_mensagem(session_id: str, texto: str) -> str:
    """Manda o texto ao agente principal. Texto nunca vira resposta de confirmação."""
    return await _executar(runner_principal, session_id, types.UserContent(texto))


async def responder_confirmacao(session_id: str, pendencia: Pendencia, confirmado: bool) -> str:
    """Devolve a resposta do morador ao especialista que pediu a confirmação."""
    resposta = types.Part(
        function_response=types.FunctionResponse(
            id=pendencia.id,
            name=REQUEST_CONFIRMATION_FUNCTION_CALL_NAME,
            # A marca volta para a tool em ``tool_confirmation.payload`` e identifica a operação.
            response={"confirmed": confirmado, "payload": {MARCA_DA_OPERACAO: pendencia.id}},
        )
    )
    return await _executar(
        runners_de_retomada[pendencia.agente], session_id, types.UserContent([resposta])
    )


async def _executar(runner: Runner, session_id: str, mensagem: types.Content) -> str:
    eventos: AsyncIterator[Event] = runner.run_async(
        user_id=USUARIO, session_id=session_id, new_message=mensagem, run_config=CONFIG
    )
    textos: list[str] = []
    mensagem_da_tool = ""
    async for evento in eventos:
        if evento.partial or not evento.content:
            continue
        # O Gemini pode dividir a resposta em várias partes; pensamentos ficam de fora.
        texto = "".join(p.text for p in evento.content.parts or [] if p.text and not p.thought)
        if texto.strip():
            textos.append(texto.strip())
        mensagem_da_tool = mensagens_das_tools(evento.content.parts) or mensagem_da_tool
    # Sem texto do modelo (pausa para confirmação ou resposta vazia), vale o que a tool disse.
    return "\n".join(textos) or mensagem_da_tool
