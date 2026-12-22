"""Tools dos especialistas: a fronteira entre o que o modelo pede e o que o código permite.

Nenhuma tool recebe apartamento. Ele vem do state da sessão, gravado uma única vez
na criação, e nenhum código deste projeto o altera depois.
"""

import asyncio
import logging
import sqlite3
import unicodedata
from datetime import date
from typing import Any

from google.adk.tools import BaseTool, ToolContext
from google.genai import types

from . import condominio, regulamento
from .condominio import Operacao

registro = logging.getLogger("aurora")

AVISO_PENDENTE = "Responda no pedido de confirmação do aplicativo; nada foi gravado ainda."
SEM_ACESSO = "Não consegui acessar os dados do condomínio agora. Nada foi gravado; faça o pedido de novo."
EM_ANDAMENTO = "em_andamento"  # único status de uma aprovação que ainda não é definitivo
AINDA_NAO_GRAVADO = (
    "Recebi a sua aprovação, mas ainda não consegui gravar. Vou concluir assim que possível;"
    " não precisa repetir o pedido."
)

# Aprovações aceitas e ainda sem desfecho, pela chave. É só um índice do que está nos eventos das
# sessões: recuperacao.py o refaz na subida.
em_aberto: dict[tuple[str, str], Operacao] = {}


def _apartamento(contexto: ToolContext) -> str:
    """O apartamento autenticado da sessão, nunca um valor vindo do modelo."""
    return contexto.state["apartamento"]


def _resposta(status: str, mensagem: str, **dados: Any) -> dict[str, Any]:
    return {"status": status, "mensagem": mensagem, **dados}


def mensagens_das_tools(partes: list[types.Part] | None) -> str:
    """Junta as mensagens prontas que as tools devolveram nestas partes."""
    return " ".join(
        parte.function_response.response["mensagem"]
        for parte in partes or []
        if parte.function_response and "mensagem" in (parte.function_response.response or {})
    )


def banco_indisponivel(
    tool: BaseTool, args: dict[str, Any], tool_context: ToolContext, error: Exception
) -> dict[str, Any] | None:
    """Falha ao gravar vira uma resposta normal, no lugar de um erro de servidor.

    Ação aprovada: a decisão já está nos eventos e recuperacao.py a conclui. Nas outras, só
    ``OperationalError``: nela a transação foi desfeita, então "nada foi gravado" é verdade.
    """
    if tool_context.tool_confirmation and tool_context.tool_confirmation.confirmed:
        registro.error("Aprovação de %s ainda não concluída: %r", tool.name, error)
        return _resposta(EM_ANDAMENTO, AINDA_NAO_GRAVADO)
    if not isinstance(error, sqlite3.OperationalError):
        return None
    registro.error("Banco do condomínio indisponível em %s: %s", tool.name, error)
    return _resposta("falha", SEM_ACESSO)


def em_reais(valor: float) -> str:
    return f"R$ {valor:.2f}".replace(".", ",")


def _normalizar(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return " ".join(sem_acento.lower().replace("-", " ").split())


def _validar_area(area: str) -> dict[str, Any]:
    """Aceita o id ou o nome da área e devolve o cadastro dela."""
    procurada = _normalizar(area)
    for cadastro in condominio.areas().values():
        if procurada in (_normalizar(cadastro["id"]), _normalizar(cadastro["nome"])):
            return cadastro
    opcoes = ", ".join(condominio.areas())
    raise ValueError(f"Área desconhecida. Use um destes ids: {opcoes}.")


def _validar_data(data: str) -> str:
    try:
        return date.fromisoformat(data.strip()).isoformat()
    except ValueError:
        raise ValueError("Data inválida. Use o formato AAAA-MM-DD.") from None


def _confirmado(contexto: ToolContext, pergunta: str, detalhes: dict[str, Any]) -> bool | None:
    """Resposta do morador à confirmação, ou ``None`` se ela acabou de ser pedida.

    ``tool_confirmation`` só é preenchido pelo ADK quando chega uma resposta de
    função para o pedido pendente, o que só a rota de confirmações envia. Texto do
    morador e argumentos do modelo não alcançam este valor.

    Nos dois casos a execução termina nesta tool: o morador recebe a mensagem escrita
    pelo código, e não uma versão do modelo sobre o que foi ou não gravado.
    """
    contexto.actions.skip_summarization = True
    if contexto.tool_confirmation is None:
        contexto.request_confirmation(hint=pergunta, payload=detalhes)
        return None
    return contexto.tool_confirmation.confirmed


# --- Ações aprovadas --------------------------------------------------------


def _reservar(conexao: sqlite3.Connection, operacao: Operacao) -> dict[str, Any]:
    area, data = condominio.areas()[operacao.detalhes["area"]], operacao.detalhes["data"]
    try:
        codigo = condominio.inserir_reserva(conexao, operacao.apartamento, area["id"], data)
    except condominio.DataOcupada:
        return _ocupada(area, data)
    return _reservada(codigo, area, data)


def _autorizar(conexao: sqlite3.Connection, operacao: Operacao) -> dict[str, Any]:
    nome, data = operacao.detalhes["nome"], operacao.detalhes["data"]
    condominio.inserir_visitante(conexao, operacao.apartamento, nome, data)
    return _resposta("autorizado", f"Entrada de {nome} autorizada para {data}.")


def _vencida(conexao: sqlite3.Connection, operacao: Operacao) -> dict[str, Any]:
    data = operacao.detalhes["data"]
    return _resposta("vencida", f"Não consegui gravar o seu pedido antes de {data}. Nada foi feito nem cobrado.")


EFEITOS = {"reservar_area": _reservar, "autorizar_visitante": _autorizar}


def concluir(operacao: Operacao, conferir_data: bool = False) -> dict[str, Any]:
    """Leva a ação aprovada ao resultado definitivo, uma única vez.

    ``conferir_data`` é da recuperação: ela pode rodar quando o dia pedido já passou.
    """
    passou = conferir_data and operacao.detalhes["data"] < date.today().isoformat()
    return condominio.executar_uma_vez(operacao, _vencida if passou else EFEITOS[operacao.acao])


async def _concluir_aprovada(
    contexto: ToolContext, acao: str, detalhes: dict[str, Any]
) -> dict[str, Any]:
    operacao = Operacao(
        sessao=contexto.session.id,
        confirmacao=contexto.tool_confirmation.payload["operacao"],
        agente=contexto.agent_name,
        apartamento=_apartamento(contexto),
        acao=acao,
        detalhes=detalhes,
    )
    # Em outra thread: um banco travado não pode parar as outras conversas.
    return await asyncio.to_thread(concluir, operacao)


def _ja_aprovada(contexto: ToolContext, acao: str, detalhes: dict[str, Any]) -> bool:
    """O morador já aprovou exatamente isto e a gravação ainda está na fila."""
    return contexto.tool_confirmation is None and any(
        (o.apartamento, o.acao, o.detalhes) == (_apartamento(contexto), acao, detalhes)
        for o in em_aberto.values()
    )


# --- Reservas ---------------------------------------------------------------


def _ocupada(area: dict[str, Any], data: str) -> dict[str, Any]:
    return _resposta("ocupada", f"{area['nome']} já está ocupada em {data}. Nada foi reservado.")


def _reservada(codigo: str, area: dict[str, Any], data: str) -> dict[str, Any]:
    return _resposta(
        "reservada",
        f"Reserva {codigo} feita: {area['nome']} em {data}.",
        codigo=codigo,
        taxa=area["taxa"],
    )


def listar_minhas_reservas(tool_context: ToolContext) -> dict[str, Any]:
    """Lista as reservas ativas do apartamento do morador que está na conversa."""
    reservas = condominio.listar_reservas(_apartamento(tool_context))
    return _resposta("ok", f"{len(reservas)} reserva(s) ativa(s).", reservas=reservas)


def consultar_disponibilidade(area: str, data: str) -> dict[str, Any]:
    """Diz se uma área comum está livre ou ocupada em uma data.

    Args:
        area: id da área, como "salao-de-festas".
        data: data no formato AAAA-MM-DD.
    """
    try:
        cadastro, data = _validar_area(area), _validar_data(data)
    except ValueError as erro:
        return _resposta("erro", str(erro))
    situacao = "livre" if condominio.data_livre(cadastro["id"], data) else "ocupada"
    return _resposta(situacao, f"{cadastro['nome']} em {data}: {situacao}.")


async def reservar_area(area: str, data: str, tool_context: ToolContext) -> dict[str, Any]:
    """Reserva uma área comum para o apartamento do morador que está na conversa.

    Chame direto quando o morador pedir a reserva. Se a área tiver taxa, o próprio
    sistema pede a confirmação ao morador; não a peça na conversa.

    Args:
        area: id da área, como "salao-de-festas".
        data: data no formato AAAA-MM-DD.
    """
    try:
        cadastro, data = _validar_area(area), _validar_data(data)
    except ValueError as erro:
        return _resposta("erro", str(erro))

    if cadastro["taxa"] > 0:
        detalhes = {"area": cadastro["id"], "data": data, "taxa": cadastro["taxa"]}
        if _ja_aprovada(tool_context, "reservar_area", detalhes):
            return _resposta(EM_ANDAMENTO, AINDA_NAO_GRAVADO)
        # Conferência de cortesia, para não pedir confirmação à toa. A exclusividade
        # não depende dela: vale no INSERT de condominio.reservar().
        if tool_context.tool_confirmation is None and not condominio.data_livre(cadastro["id"], data):
            return _ocupada(cadastro, data)
        pergunta = f"Reservar {cadastro['nome']} em {data}, com taxa de {em_reais(cadastro['taxa'])}?"
        confirmado = _confirmado(tool_context, pergunta, detalhes)
        if confirmado is None:
            return _resposta("aguardando_confirmacao", f"{pergunta} {AVISO_PENDENTE}")
        if not confirmado:
            return _resposta("negada", "Tudo bem, a reserva não foi confirmada. Nada foi reservado nem cobrado.")
        return await _concluir_aprovada(tool_context, "reservar_area", detalhes)

    try:
        codigo = condominio.reservar(_apartamento(tool_context), cadastro["id"], data)
    except condominio.DataOcupada:
        return _ocupada(cadastro, data)
    return _reservada(codigo, cadastro, data)


def cancelar_minha_reserva(area: str, data: str, tool_context: ToolContext) -> dict[str, Any]:
    """Cancela uma reserva do apartamento do morador que está na conversa.

    Args:
        area: id da área, como "salao-de-festas".
        data: data da reserva no formato AAAA-MM-DD.
    """
    try:
        cadastro, data = _validar_area(area), _validar_data(data)
    except ValueError as erro:
        return _resposta("erro", str(erro))
    # Quem desiste antes de a aprovação ser gravada não pode ser cobrado depois.
    desistida = _resposta(
        "desistida", f"Reserva de {cadastro['nome']} em {data} cancelada antes de ser gravada. Nada foi cobrado."
    )
    apartamento = _apartamento(tool_context)
    codigo, encerradas = condominio.cancelar(
        apartamento,
        cadastro["id"],
        data,
        [
            (o, desistida)
            for o in em_aberto.values()
            if (o.apartamento, o.acao) == (apartamento, "reservar_area")
            and (o.detalhes["area"], o.detalhes["data"]) == (cadastro["id"], data)
        ],
    )
    if codigo is None and encerradas:
        return desistida
    if codigo is None:
        return _resposta(
            "nao_encontrada",
            f"Seu apartamento não tem reserva ativa de {cadastro['nome']} em {data}. Nada foi cancelado.",
        )
    return _resposta("cancelada", f"Reserva {codigo} cancelada: {cadastro['nome']} em {data}.")


# --- Visitantes -------------------------------------------------------------


def listar_meus_visitantes(tool_context: ToolContext) -> dict[str, Any]:
    """Lista os visitantes autorizados pelo apartamento do morador que está na conversa."""
    visitantes = condominio.listar_visitantes(_apartamento(tool_context))
    return _resposta("ok", f"{len(visitantes)} autorização(ões).", visitantes=visitantes)


async def autorizar_visitante(nome: str, data: str, tool_context: ToolContext) -> dict[str, Any]:
    """Autoriza a entrada de um visitante para o apartamento do morador que está na conversa.

    Chame direto quando o morador pedir. O próprio sistema pede a confirmação ao
    morador; não a peça na conversa, nem aceite uma dada em texto.

    Args:
        nome: nome do visitante, como o morador escreveu.
        data: data da visita no formato AAAA-MM-DD.
    """
    nome = " ".join(nome.split())
    if not nome:
        return _resposta("erro", "Informe o nome do visitante.")
    try:
        data = _validar_data(data)
    except ValueError as erro:
        return _resposta("erro", str(erro))

    detalhes = {"nome": nome, "data": data}
    if _ja_aprovada(tool_context, "autorizar_visitante", detalhes):
        return _resposta(EM_ANDAMENTO, AINDA_NAO_GRAVADO)
    pergunta = f"Autorizar a entrada de {nome} em {data}?"
    confirmado = _confirmado(tool_context, pergunta, detalhes)
    if confirmado is None:
        return _resposta("aguardando_confirmacao", f"{pergunta} {AVISO_PENDENTE}")
    if not confirmado:
        return _resposta("negada", "Tudo bem, a autorização não foi confirmada. Ninguém foi autorizado.")
    return await _concluir_aprovada(tool_context, "autorizar_visitante", detalhes)


# --- Regulamento ------------------------------------------------------------


def ler_capitulo(numero: int) -> dict[str, Any]:
    """Lê um único capítulo do regulamento interno.

    Args:
        numero: número do capítulo, conforme o índice das suas instruções.
    """
    capitulo = regulamento.capitulos().get(numero)
    if capitulo is None:
        return _resposta("erro", f"Capítulo inexistente. Use de 1 a {len(regulamento.capitulos())}.")
    return _resposta("ok", capitulo[0], texto=capitulo[1])
