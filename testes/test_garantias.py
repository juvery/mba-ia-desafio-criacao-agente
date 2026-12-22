"""Testes das garantias sem chamar o Gemini: uv run python -m unittest discover -s testes

A API, o ADK, os agentes, as tools e os dois bancos são os de verdade. Só a resposta do modelo é
roteirizada, para simular também os erros dele. Os bancos ficam numa pasta temporária.
"""

import logging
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
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types

from aurora import config

# Antes de importar o resto do projeto, que lê estes caminhos ao ser carregado.
_pasta = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
config.BANCO_CONDOMINIO = Path(_pasta.name) / "condominio.db"
config.BANCO_SESSOES = Path(_pasta.name) / "sessoes.db"

from aurora import api, condominio, conversas, regulamento  # noqa: E402

PISCINA_DOMINGO = "Aos domingos e feriados, a piscina funciona das 9h às 20h."
PISCINA_SABADO = "De segunda a sábado, a piscina funciona das 8h às 22h."
ANIMAIS = (
    "É vedada a criação de animais para fins comerciais, bem como a manutenção de animais "
    "silvestres sem a devida autorização dos órgãos ambientais competentes."
)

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


def setUpModule() -> None:
    warnings.filterwarnings("ignore")
    logging.disable(logging.CRITICAL)
    patch.object(Gemini, "generate_content_async", _modelo_roteirizado).start()


def tearDownModule() -> None:
    patch.stopall()
    logging.disable(logging.NOTSET)
    _pasta.cleanup()


@contextmanager
def banco_travado() -> Iterator[None]:
    """Outra conexão segura a escrita; a espera de 10 s cai para 0,1 s só no teste."""
    conectar = sqlite3.connect
    with closing(conectar(config.BANCO_CONDOMINIO)) as outra:
        outra.execute("BEGIN IMMEDIATE")
        with patch("sqlite3.connect", lambda *a, **k: conectar(*a, **{**k, "timeout": 0.1})):
            yield
        outra.rollback()


class CasoDaApi(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        roteiro.clear()
        condominio.restaurar()
        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app, raise_app_exceptions=False),
            base_url="http://teste",
        )
        self.addAsyncCleanup(self.http.aclose)
        criada = await self.http.post("/sessoes", json={"apartamento": "101"})
        self.sessao = f"/sessoes/{criada.json()['session_id']}"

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


class Regulamento(CasoDaApi):
    async def perguntar(self, pergunta: str, lidos: list[int], resposta: str) -> str:
        """Devolve o que o especialista entregou ao agente principal."""
        await self.enviar(
            pergunta,
            {"especialista_regulamento": {"request": pergunta}},
            *({"ler_capitulo": {"numero": numero}} for numero in lidos),
            resposta,
            "ok",
        )
        (retorno,) = [
            parte["function_response"]["response"]["result"]
            for evento in await self.eventos()
            for parte in evento["content"]["parts"]
            if "function_response" in parte
        ]
        return retorno

    async def test_trecho_de_outro_capitulo_nao_chega_a_nenhum_evento(self) -> None:
        for resposta in (
            f"{PISCINA_DOMINGO} {ANIMAIS}",
            f"{PISCINA_DOMINGO[:-1]} (Art. 22). {ANIMAIS}",
            f"{PISCINA_DOMINGO[:-1]} (Art. 22). {ANIMAIS[:-1]} (Art. 52).",
        ):
            with self.subTest(resposta=resposta):
                await self.asyncSetUp()
                retorno = await self.perguntar("E a piscina aos domingos?", [8, 4], resposta)
                self.assertIn("20h", retorno)
                relida = await SqliteSessionService(str(config.BANCO_SESSOES)).get_session(
                    app_name=conversas.APP,
                    user_id=conversas.USUARIO,
                    session_id=self.sessao.rsplit("/", 1)[1],
                )
                for gravado in (str(await self.eventos()), str(relida.events)):
                    self.assertNotIn("criação de animais", gravado)
                    self.assertNotIn("ler_capitulo", gravado)

    async def test_resposta_do_proprio_capitulo_passa_inteira(self) -> None:
        for pergunta, capitulo, resposta in (
            ("E a piscina aos domingos?", 4, PISCINA_DOMINGO),
            ("E a piscina aos sábados?", 4, f"{PISCINA_SABADO[:-1]}, conforme o Art. 22, I."),
            ("Posso criar animais para vender?", 8, f"{ANIMAIS[:-1]} (Art. 52)."),
        ):
            with self.subTest(pergunta=pergunta):
                await self.asyncSetUp()
                self.assertEqual(await self.perguntar(pergunta, [capitulo], resposta), resposta)

    async def test_pergunta_com_dois_assuntos_mantem_os_dois(self) -> None:
        resposta = f"{PISCINA_DOMINGO[:-1]} (Art. 22). O cachorro usa guia nas áreas comuns (Art. 54)."
        self.assertEqual(await self.perguntar("Piscina e cachorro?", [4, 8], resposta), resposta)

    async def test_se_nada_sobra_o_texto_bruto_nao_passa(self) -> None:
        retorno = await self.perguntar("E a piscina aos domingos?", [8, 4], ANIMAIS)
        self.assertIn("Não consegui responder", retorno)

    def test_citacoes(self) -> None:
        for texto, esperado in (
            ("inciso II do artigo 22", {4}),
            ("Artigos 22 e 52", {4, 8}),
            ("arts. 22, 26 e 52", {4, 8}),
            ("a partir das 22 horas", set()),
        ):
            self.assertEqual(regulamento.capitulos_citados(texto), esperado, texto)


class BancoIndisponivel(CasoDaApi):
    async def test_reserva_aprovada(self) -> None:
        pendente = {"id": await self.pedir_salao("2030-06-11"), "confirmado": True}
        with banco_travado():
            resposta = await self.confirmar(pendente)
        self.assertEqual(resposta.status_code, 200, resposta.text)
        self.assertIn("Nada foi gravado", resposta.json()["resposta"])
        self.assertEqual(resposta.json()["confirmacoes_pendentes"], [])
        self.assertEqual((await self.confirmar(pendente)).status_code, 409)
        self.assertEqual(await self.do_101("reservas", "2030-06-11"), [])

        novo = {"id": await self.pedir_salao("2030-06-11"), "confirmado": True}
        self.assertEqual((await self.confirmar(novo)).status_code, 200)
        self.assertEqual(len(await self.do_101("reservas", "2030-06-11")), 1)

    async def test_visitante_aprovado(self) -> None:
        visita = {"nome": "Joana Ribeiro", "data": "2030-04-21"}
        resposta = await self.enviar(
            "Libera a Joana Ribeiro em 2030-04-21.",
            {"transfer_to_agent": {"agent_name": "especialista_visitantes"}},
            {"autorizar_visitante": visita},
        )
        with banco_travado():
            resposta = await self.confirmar(
                {"id": resposta["confirmacoes_pendentes"][0]["id"], "confirmado": True}
            )
        self.assertEqual(resposta.status_code, 200, resposta.text)
        self.assertIn("Nada foi gravado", resposta.json()["resposta"])
        self.assertEqual(await self.do_101("visitantes", "2030-04-21"), [])

    async def test_acoes_sem_confirmacao(self) -> None:
        for tool, data in (("reservar_area", "2030-04-06"), ("cancelar_minha_reserva", "2030-03-09")):
            with self.subTest(tool=tool), banco_travado():
                await self.enviar(
                    "Quadra.",
                    {"transfer_to_agent": {"agent_name": "especialista_reservas"}},
                    {tool: {"area": "quadra", "data": data}},
                    "ok",
                )
            self.assertIn("Nada foi gravado", str((await self.eventos())[-2]))
        self.assertEqual(await self.do_101("reservas", "2030-04-06"), [])
        self.assertEqual(len(await self.do_101("reservas", "2030-03-09")), 1)


class ConfirmacaoEstrita(CasoDaApi):
    async def test_so_booleano_json_responde_a_pendencia(self) -> None:
        pendente = await self.pedir_salao("2030-06-10")
        antes = await self.eventos()
        for corpo in (
            *({"confirmado": v} for v in ("on", "true", "false", "1", 1, 0, None)),
            {},
        ):
            with self.subTest(corpo=corpo):
                self.assertEqual((await self.confirmar({"id": pendente, **corpo})).status_code, 422)
        self.assertEqual(await self.eventos(), antes)
        self.assertEqual(await self.do_101("reservas", "2030-06-10"), [])

        resposta = {"id": pendente, "confirmado": True}
        self.assertEqual([(await self.confirmar(resposta)).status_code for _ in "12"], [200, 409])
        self.assertEqual(len(await self.do_101("reservas", "2030-06-10")), 1)

    async def test_false_nega_e_nao_grava(self) -> None:
        resposta = {"id": await self.pedir_salao("2030-06-12"), "confirmado": False}
        self.assertEqual([(await self.confirmar(resposta)).status_code for _ in "12"], [200, 409])
        self.assertEqual(await self.do_101("reservas", "2030-06-12"), [])


if __name__ == "__main__":
    unittest.main()
