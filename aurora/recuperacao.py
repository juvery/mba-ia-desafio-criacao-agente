"""Conclusão das aprovações que ficaram no meio do caminho.

A decisão do morador é gravada em ``sessoes.db`` antes da ação, que grava em ``condominio.db``. Se o
banco falhar ou o processo cair entre os dois, a aprovação continua localizável pelos eventos. Aqui
ela é concluída em código, com os dados que o morador aprovou, sem chamar o modelo.
"""

import asyncio
import logging
import sqlite3
from contextlib import closing

from google.adk.sessions import Session

from . import conversas, ferramentas
from .condominio import Operacao
from .config import BANCO_SESSOES
from .ferramentas import em_aberto

registro = logging.getLogger("aurora")

OPERACOES_POR_RODADA = 20
ESPERA_INICIAL, ESPERA_MAXIMA = 1.0, 30.0  # segundos entre rodadas; dobra a cada uma

_tarefa: asyncio.Task[None] | None = None


async def aprovar(sessao: Session, pendencia: conversas.Pendencia) -> str:
    """Executa a aprovação e, se ela não chegar ao fim, deixa a conclusão agendada.

    Quem chama já tem a trava da sessão.
    """
    operacao = conversas.operacao(sessao, pendencia)
    em_aberto[operacao.chave] = operacao
    try:
        return await conversas.responder_confirmacao(sessao.id, pendencia, True)
    finally:
        try:
            atual = await conversas.buscar_sessao(sessao.id)
            if operacao not in conversas.aprovacoes_em_aberto(atual):
                em_aberto.pop(operacao.chave, None)
        finally:
            iniciar()


async def retomar() -> None:
    """Na subida: localiza as aprovações sem desfecho e começa a concluí-las."""
    for session_id in await asyncio.to_thread(_sessoes_com_aprovacao):
        for operacao in conversas.aprovacoes_em_aberto(await conversas.buscar_sessao(session_id)):
            em_aberto[operacao.chave] = operacao
    iniciar()


def _sessoes_com_aprovacao() -> list[str]:
    if not BANCO_SESSOES.exists():
        return []
    with closing(sqlite3.connect(BANCO_SESSOES, timeout=10)) as conexao:
        if not conexao.execute("SELECT 1 FROM sqlite_master WHERE name = 'events'").fetchone():
            return []
        linhas = conexao.execute(
            "SELECT DISTINCT session_id FROM events WHERE event_data LIKE ?",
            (f'%"{conversas.MARCA_DA_OPERACAO}"%',),
        )
        return [session_id for (session_id,) in linhas]


def iniciar() -> None:
    """Põe a recuperação para rodar se há o que concluir e ela está parada."""
    global _tarefa
    if em_aberto and (_tarefa is None or _tarefa.done()):
        _tarefa = asyncio.create_task(_recuperar())


async def parar() -> None:
    if _tarefa and not _tarefa.done():
        _tarefa.cancel()
        await asyncio.gather(_tarefa, return_exceptions=True)


async def _recuperar() -> None:
    espera = ESPERA_INICIAL
    while em_aberto:
        await _rodada()
        if em_aberto:
            await asyncio.sleep(espera)
            espera = min(espera * 2, ESPERA_MAXIMA)


async def _rodada() -> None:
    for operacao in list(em_aberto.values())[:OPERACOES_POR_RODADA]:
        # Vai para o fim da fila: se falhar, não segura as outras.
        em_aberto[operacao.chave] = em_aberto.pop(operacao.chave, operacao)
        trava = conversas.trava(operacao.sessao)
        if trava.locked():
            continue  # há uma mensagem em andamento nessa sessão; fica para a próxima rodada
        async with trava:
            try:
                await _concluir(operacao)
            except sqlite3.OperationalError as erro:
                registro.warning("Banco indisponível na recuperação, nova tentativa em breve: %s", erro)
                return  # as outras falhariam do mesmo jeito
            except Exception:
                registro.exception("Falha ao concluir a operação %s", operacao.chave)


async def _concluir(operacao: Operacao) -> None:
    sessao = await conversas.buscar_sessao(operacao.sessao)
    # A sessão relida decide: ela pode ter sido apagada, ou o desfecho já estar gravado.
    if operacao in conversas.aprovacoes_em_aberto(sessao):
        resultado = await asyncio.to_thread(ferramentas.concluir, operacao, conferir_data=True)
        await conversas.registrar_desfecho(sessao, operacao, resultado)
        registro.info("Operação %s concluída: %s", operacao.chave, resultado["status"])
    em_aberto.pop(operacao.chave, None)
