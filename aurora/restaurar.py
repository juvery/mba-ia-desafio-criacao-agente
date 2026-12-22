"""Restaura os dados iniciais. Rode com: uv run python -m aurora.restaurar

Volta reservas e visitantes ao estado de ``dados/`` e apaga as conversas, que
falariam de reservas que não existem mais.
"""

import sqlite3
from contextlib import closing

from . import condominio
from .config import BANCO_SESSOES


def apagar_sessoes() -> None:
    if not BANCO_SESSOES.exists():
        return
    with closing(sqlite3.connect(BANCO_SESSOES, timeout=10)) as conexao, conexao:
        for (tabela,) in conexao.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name IN ('events', 'sessions', 'user_states', 'app_states')"
        ).fetchall():
            conexao.execute(f"DELETE FROM {tabela}")


if __name__ == "__main__":
    apagar_sessoes()  # antes dos dados: sem elas, nenhuma aprovação antiga pode ser retomada
    condominio.restaurar()
    print("Reservas e visitantes restaurados; conversas apagadas.")
