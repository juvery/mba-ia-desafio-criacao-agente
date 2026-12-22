"""Dados do condomínio: leitura do estado inicial e gravação em SQLite.

As regras que não podem depender do modelo ficam aqui, no esquema do banco:

- ``uma_reserva_por_area_e_data``: índice único parcial que impede duas reservas
  ativas para a mesma área e data, no instante da gravação;
- ``codigo`` como chave primária: reservas canceladas mudam de status e nunca são
  apagadas, então um código nunca se repete;
- ``operacoes``: o resultado de cada ação aprovada, gravado na mesma transação da ação. A chave
  é a confirmação respondida, então repetir a execução devolve o resultado, sem novo efeito.
"""

import json
import secrets
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cache
from typing import Any

from .config import BANCO_CONDOMINIO, PASTA_DADOS

ESQUEMA = """
CREATE TABLE IF NOT EXISTS reservas (
    codigo      TEXT PRIMARY KEY,
    apartamento TEXT NOT NULL,
    area        TEXT NOT NULL,
    data        TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'ativa' CHECK (status IN ('ativa', 'cancelada'))
);
CREATE UNIQUE INDEX IF NOT EXISTS uma_reserva_por_area_e_data
    ON reservas (area, data) WHERE status = 'ativa';
CREATE TABLE IF NOT EXISTS visitantes (
    apartamento TEXT NOT NULL,
    nome        TEXT NOT NULL,
    data        TEXT NOT NULL,
    UNIQUE (apartamento, nome, data)
);
CREATE TABLE IF NOT EXISTS operacoes (
    sessao      TEXT NOT NULL,
    confirmacao TEXT NOT NULL,
    apartamento TEXT NOT NULL,
    acao        TEXT NOT NULL,
    detalhes    TEXT NOT NULL,
    resultado   TEXT NOT NULL,
    PRIMARY KEY (sessao, confirmacao)
);
"""


class DataOcupada(Exception):
    """A área já tem uma reserva ativa na data."""


@dataclass(frozen=True)
class Operacao:
    """Ação aprovada: quem aprovou, em qual confirmação, e exatamente o que foi mostrado."""

    sessao: str
    confirmacao: str
    agente: str
    apartamento: str
    acao: str
    detalhes: dict[str, Any]

    @property
    def chave(self) -> tuple[str, str]:
        return self.sessao, self.confirmacao


def _ler_json(nome: str) -> list[dict[str, Any]]:
    return json.loads((PASTA_DADOS / nome).read_text(encoding="utf-8"))


@cache
def apartamentos() -> frozenset[str]:
    return frozenset(item["numero"] for item in _ler_json("apartamentos.json"))


@cache
def areas() -> dict[str, dict[str, Any]]:
    """Áreas comuns, indexadas pelo id."""
    return {item["id"]: item for item in _ler_json("areas.json")}


@contextmanager
def _transacao() -> Iterator[sqlite3.Connection]:
    """Abre uma transação de escrita; confirma no fim ou desfaz em caso de erro."""
    BANCO_CONDOMINIO.parent.mkdir(exist_ok=True)
    conexao = sqlite3.connect(BANCO_CONDOMINIO, timeout=10, isolation_level=None)
    conexao.row_factory = sqlite3.Row
    try:
        conexao.execute("BEGIN IMMEDIATE")
        yield conexao
        conexao.execute("COMMIT")
    except BaseException:
        if conexao.in_transaction:
            conexao.execute("ROLLBACK")
        raise
    finally:
        conexao.close()


def _carregar_estado_inicial(conexao: sqlite3.Connection) -> None:
    conexao.executemany(
        "INSERT INTO reservas (codigo, apartamento, area, data)"
        " VALUES (:codigo, :apartamento, :area, :data)",
        _ler_json("reservas.json"),
    )
    conexao.executemany(
        "INSERT INTO visitantes (apartamento, nome, data) VALUES (:apartamento, :nome, :data)",
        _ler_json("visitantes.json"),
    )


def preparar() -> None:
    """Cria o que falta no banco; o estado inicial só entra se ele ainda não existir."""
    with _transacao() as conexao:
        existe = conexao.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'reservas'"
        ).fetchone()
        _criar_esquema(conexao)  # bases anteriores ganham a tabela de operações
        if not existe:
            _carregar_estado_inicial(conexao)


def restaurar() -> None:
    """Volta reservas e visitantes ao estado dos arquivos de ``dados/``."""
    with _transacao() as conexao:
        _criar_esquema(conexao)
        conexao.execute("DELETE FROM operacoes")
        conexao.execute("DELETE FROM reservas")
        conexao.execute("DELETE FROM visitantes")
        _carregar_estado_inicial(conexao)


def _criar_esquema(conexao: sqlite3.Connection) -> None:
    # executescript() confirmaria a transação aberta; execute() a preserva.
    for comando in ESQUEMA.split(";"):
        if comando.strip():
            conexao.execute(comando)


def listar_reservas(apartamento: str) -> list[dict[str, str]]:
    with _transacao() as conexao:
        linhas = conexao.execute(
            "SELECT codigo, area, data FROM reservas"
            " WHERE apartamento = ? AND status = 'ativa' ORDER BY data, area",
            (apartamento,),
        ).fetchall()
    return [dict(linha) for linha in linhas]


def listar_visitantes(apartamento: str) -> list[dict[str, str]]:
    with _transacao() as conexao:
        linhas = conexao.execute(
            "SELECT nome, data FROM visitantes WHERE apartamento = ? ORDER BY data, nome",
            (apartamento,),
        ).fetchall()
    return [dict(linha) for linha in linhas]


def data_livre(area: str, data: str) -> bool:
    """Diz só se a data está livre, nunca de quem é a reserva."""
    with _transacao() as conexao:
        ocupada = conexao.execute(
            "SELECT 1 FROM reservas WHERE area = ? AND data = ? AND status = 'ativa'",
            (area, data),
        ).fetchone()
    return ocupada is None


def reservar(apartamento: str, area: str, data: str) -> str:
    """Grava a reserva e devolve o código, ou levanta ``DataOcupada``."""
    with _transacao() as conexao:
        return inserir_reserva(conexao, apartamento, area, data)


def inserir_reserva(conexao: sqlite3.Connection, apartamento: str, area: str, data: str) -> str:
    """Não confere a agenda antes: quem decide é o índice único, dentro do INSERT."""
    while True:
        codigo = f"RSV-{secrets.token_hex(4).upper()}"
        try:
            conexao.execute(
                "INSERT INTO reservas (codigo, apartamento, area, data) VALUES (?, ?, ?, ?)",
                (codigo, apartamento, area, data),
            )
            return codigo
        except sqlite3.IntegrityError as erro:  # desfaz só o INSERT; a transação continua
            if erro.sqlite_errorname == "SQLITE_CONSTRAINT_PRIMARYKEY":
                continue  # código já usado, inclusive por reserva cancelada: sorteia outro
            if erro.sqlite_errorname == "SQLITE_CONSTRAINT_UNIQUE":
                raise DataOcupada from erro
            raise


def cancelar(
    apartamento: str, area: str, data: str, desistencias: Iterable[tuple[Operacao, dict[str, Any]]] = ()
) -> tuple[str | None, int]:
    """Cancela a reserva do apartamento e encerra aprovações dela que ainda não foram gravadas.

    Devolve o código cancelado, ou ``None``, e quantas aprovações foram encerradas.
    """
    with _transacao() as conexao:
        linha = conexao.execute(
            "UPDATE reservas SET status = 'cancelada'"
            " WHERE apartamento = ? AND area = ? AND data = ? AND status = 'ativa'"
            " RETURNING codigo",
            (apartamento, area, data),
        ).fetchone()
        encerradas = sum(_registrar(conexao, *desistencia) for desistencia in desistencias)
    return (linha["codigo"] if linha else None), encerradas


def inserir_visitante(conexao: sqlite3.Connection, apartamento: str, nome: str, data: str) -> None:
    """Grava a autorização; repetir a mesma autorização não cria outra linha."""
    conexao.execute(
        "INSERT OR IGNORE INTO visitantes (apartamento, nome, data) VALUES (?, ?, ?)",
        (apartamento, nome, data),
    )


def executar_uma_vez(
    operacao: Operacao, efeito: Callable[[sqlite3.Connection, Operacao], dict[str, Any]]
) -> dict[str, Any]:
    """Executa a ação aprovada e guarda o resultado na mesma transação.

    Se a operação já tem resultado, devolve o que está gravado e não executa nada.
    """
    with _transacao() as conexao:
        linha = conexao.execute(
            "SELECT resultado FROM operacoes WHERE sessao = ? AND confirmacao = ?", operacao.chave
        ).fetchone()
        if linha:
            return json.loads(linha["resultado"])
        resultado = efeito(conexao, operacao)
        _registrar(conexao, operacao, resultado)
    return resultado


def _registrar(conexao: sqlite3.Connection, operacao: Operacao, resultado: dict[str, Any]) -> int:
    """Grava o resultado definitivo; devolve 0 se a operação já tinha um."""
    return conexao.execute(
        "INSERT OR IGNORE INTO operacoes VALUES (?, ?, ?, ?, ?, ?)",
        (
            *operacao.chave,
            operacao.apartamento,
            operacao.acao,
            json.dumps(operacao.detalhes, ensure_ascii=False),
            json.dumps(resultado, ensure_ascii=False),
        ),
    ).rowcount
