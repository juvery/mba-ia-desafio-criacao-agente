"""Caminhos e variáveis de ambiente do projeto."""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")

PASTA_DADOS = RAIZ / "dados"  # estado inicial do condomínio: só leitura
PASTA_VAR = RAIZ / "var"  # o que muda em execução: fora do Git
BANCO_CONDOMINIO = PASTA_VAR / "condominio.db"
BANCO_SESSOES = PASTA_VAR / "sessoes.db"

# O "or" cobre a variável que existe no .env, mas está em branco.
MODELO_PRINCIPAL = os.getenv("MODELO_PRINCIPAL") or "gemini-3.5-flash-lite"
MODELO_ESPECIALISTAS = os.getenv("MODELO_ESPECIALISTAS") or "gemini-3.5-flash-lite"

HOST = "127.0.0.1"
PORTA = 8000


def exigir_chave() -> None:
    """Interrompe a subida com uma mensagem clara quando falta a chave."""
    if not os.getenv("GOOGLE_API_KEY"):
        raise SystemExit(
            "GOOGLE_API_KEY não definida. Copie .env.example para .env e preencha a chave."
        )
