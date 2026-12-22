"""Base dos testes: a API, o ADK, os agentes, as tools e os dois bancos são os de verdade.

Só a resposta do modelo é roteirizada, para simular também os erros dele. Os bancos ficam numa pasta
temporária, ou na de ``AURORA_PASTA_DE_TESTE``, usada quando outro processo continua o teste.
"""

import asyncio
import logging
import os
import sqlite3
import tempfile
import unittest
import warnings
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

import httpx
from google.adk.models import Gemini
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from aurora import config

# Antes de importar o resto do projeto, que lê estes caminhos ao ser carregado.
_temporaria = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
_pasta = Path(os.getenv("AURORA_PASTA_DE_TESTE") or _temporaria.name)
config.BANCO_CONDOMINIO = _pasta / "condominio.db"
config.BANCO_SESSOES = _pasta / "sessoes.db"

from aurora import api, condominio, recuperacao  # noqa: E402
from aurora.ferramentas import em_aberto  # noqa: E402
from aurora.restaurar import apagar_sessoes  # noqa: E402

roteiro: list[str | dict] = []


async def _modelo_roteirizado(self, llm_request, stream=False):
    assert roteiro, "O modelo foi chamado mais vezes que o previsto."
    item = roteiro.pop(0)
    if isinstance(item, str):
        partes = [types.Part(text=item)]
    else:
        assert set(item) <= set(llm_request.tools_dict), f"{item} fora de {[*llm_request.tools_dict]}"
        partes = [types.Part.from_function_call(name=n, args=a) for n, a in item.items()]
    yield LlmResponse(content=types.Content(role="model", parts=partes))


def usar_modelo_roteirizado() -> None:
    warnings.filterwarnings("ignore")
    logging.disable(logging.CRITICAL)
    Gemini.generate_content_async = _modelo_roteirizado


@contextmanager
def banco_travado() -> Iterator[sqlite3.Connection]:
    """Outra conexão segura a escrita; a espera de 10 s cai para 0,1 s só no teste."""
    conectar = sqlite3.connect
    with closing(conectar(config.BANCO_CONDOMINIO)) as outra:
        outra.execute("BEGIN IMMEDIATE")
        with patch("sqlite3.connect", lambda *a, **k: conectar(*a, **{**k, "timeout": 0.1})):
            yield outra
        outra.rollback()


class CasoDaApi(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        usar_modelo_roteirizado()
        espera = patch.object(recuperacao, "ESPERA_INICIAL", 0.05)
        espera.start()
        cls.addClassCleanup(espera.stop)

    async def asyncSetUp(self) -> None:
        roteiro.clear()
        await recuperacao.parar()
        em_aberto.clear()
        apagar_sessoes()
        condominio.restaurar()
        self.addAsyncCleanup(recuperacao.parar)
        self.preparar_http()
        criada = await self.http.post("/sessoes", json={"apartamento": "101"})
        self.sessao = f"/sessoes/{criada.json()['session_id']}"

    def preparar_http(self) -> None:
        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app, raise_app_exceptions=False),
            base_url="http://teste",
        )
        self.addAsyncCleanup(self.http.aclose)

    async def enviar(self, texto: str, *respostas_do_modelo: str | dict) -> dict:
        roteiro.extend(respostas_do_modelo)
        resposta = await self.http.post(f"{self.sessao}/mensagens", json={"texto": texto})
        self.assertEqual(resposta.status_code, 200, resposta.text)
        self.assertEqual(roteiro, [], "O modelo foi chamado menos vezes que o previsto.")
        return resposta.json()

    async def confirmar(self, corpo: dict) -> httpx.Response:
        return await self.http.post(f"{self.sessao}/confirmacoes", json=corpo)

    async def eventos(self) -> list[dict]:
        return (await self.http.get(f"{self.sessao}/eventos")).json()

    async def do_101(self, recurso: str, data: str) -> list[dict]:
        itens = (await self.http.get(f"/apartamentos/101/{recurso}")).json()
        return [item for item in itens if item["data"] == data]

    async def pedir_salao(self, data: str) -> str:
        resposta = await self.enviar(
            f"Reserve o salão de festas para {data}.",
            {"transfer_to_agent": {"agent_name": "especialista_reservas"}},
            {"reservar_area": {"area": "salao-de-festas", "data": data}},
        )
        (pendente,) = resposta["confirmacoes_pendentes"]
        return pendente["id"]

    async def pedir_visita(self, data: str) -> str:
        resposta = await self.enviar(
            f"Autorize a Joana Ribeiro em {data}.",
            {"transfer_to_agent": {"agent_name": "especialista_visitantes"}},
            {"autorizar_visitante": {"nome": "Joana Ribeiro", "data": data}},
        )
        (pendente,) = resposta["confirmacoes_pendentes"]
        return pendente["id"]

    async def esperar_recuperacao(self) -> None:
        async with asyncio.timeout(10):
            while em_aberto:
                await asyncio.sleep(0.02)
