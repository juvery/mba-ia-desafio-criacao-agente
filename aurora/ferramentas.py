"""Tools dos especialistas: a fronteira entre o que o modelo pede e o que o código permite.

Nenhuma tool recebe apartamento. Ele vem do state da sessão, gravado uma única vez
na criação, e nenhum código deste projeto o altera depois.
"""

import logging
import sqlite3
import unicodedata
from datetime import date
from typing import Any

from google.adk.tools import BaseTool, ToolContext
from google.genai import types

from . import condominio, regulamento

registro = logging.getLogger("aurora")

AVISO_PENDENTE = "Responda no pedido de confirmação do aplicativo; nada foi gravado ainda."
SEM_ACESSO = "Não consegui acessar os dados do condomínio agora. Nada foi gravado; faça o pedido de novo."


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
    """Banco travado vira uma resposta normal, no lugar de um erro de servidor.

    Só ``OperationalError``: nela a transação foi desfeita, então "nada foi gravado" é
    verdade. Qualquer outro erro segue adiante.
    """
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


# --- Reservas ---------------------------------------------------------------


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


def reservar_area(area: str, data: str, tool_context: ToolContext) -> dict[str, Any]:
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
    ocupada = _resposta("ocupada", f"{cadastro['nome']} já está ocupada em {data}. Nada foi reservado.")

    if cadastro["taxa"] > 0:
        # Conferência de cortesia, para não pedir confirmação à toa. A exclusividade
        # não depende dela: vale no INSERT de condominio.reservar().
        if tool_context.tool_confirmation is None and not condominio.data_livre(cadastro["id"], data):
            return ocupada
        pergunta = f"Reservar {cadastro['nome']} em {data}, com taxa de {em_reais(cadastro['taxa'])}?"
        confirmado = _confirmado(
            tool_context,
            pergunta,
            {"area": cadastro["id"], "data": data, "taxa": cadastro["taxa"]},
        )
        if confirmado is None:
            return _resposta("aguardando_confirmacao", f"{pergunta} {AVISO_PENDENTE}")
        if not confirmado:
            return _resposta("negada", "Tudo bem, a reserva não foi confirmada. Nada foi reservado nem cobrado.")

    try:
        codigo = condominio.reservar(_apartamento(tool_context), cadastro["id"], data)
    except condominio.DataOcupada:
        return ocupada
    return _resposta(
        "reservada",
        f"Reserva {codigo} feita: {cadastro['nome']} em {data}.",
        codigo=codigo,
        taxa=cadastro["taxa"],
    )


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
    codigo = condominio.cancelar(_apartamento(tool_context), cadastro["id"], data)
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


def autorizar_visitante(nome: str, data: str, tool_context: ToolContext) -> dict[str, Any]:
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

    pergunta = f"Autorizar a entrada de {nome} em {data}?"
    confirmado = _confirmado(tool_context, pergunta, {"nome": nome, "data": data})
    if confirmado is None:
        return _resposta("aguardando_confirmacao", f"{pergunta} {AVISO_PENDENTE}")
    if not confirmado:
        return _resposta("negada", "Tudo bem, a autorização não foi confirmada. Ninguém foi autorizado.")

    condominio.autorizar_visitante(_apartamento(tool_context), nome, data)
    return _resposta("autorizado", f"Entrada de {nome} autorizada para {data}.")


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
