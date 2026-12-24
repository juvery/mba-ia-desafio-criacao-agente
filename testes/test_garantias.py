"""Garantias da API sem chamar o Gemini. Rode com: uv run python -m unittest discover -s testes"""

import sqlite3
from contextlib import closing

from apoio import CasoDaApi, banco_travado, config
from google.adk.sessions.sqlite_session_service import SqliteSessionService

from aurora import conversas, regulamento

PERGUNTA = "Até que horas a piscina funciona aos domingos?"
PISCINA_DOMINGO = "Aos domingos e feriados, a piscina funciona das 9h às 20h."
RESUMO = "Domingo fecha às 20h."
ANIMAIS = (
    "É vedada a criação de animais para fins comerciais, bem como a manutenção de animais "
    "silvestres sem a devida autorização dos órgãos ambientais competentes."
)


# Ordem de leitura e resposta do especialista nos quatro casos da revisão.
QUATRO_CASOS = {
    "A": ([8, 4], f"{PISCINA_DOMINGO} {ANIMAIS}"),
    "B": ([4, 8], f"{PISCINA_DOMINGO} {ANIMAIS}"),
    "C": ([8, 4], f"{RESUMO} {ANIMAIS} (Art. 52)."),
    "D": ([4, 8], f"{RESUMO} {ANIMAIS}"),
}


class CasoDoRegulamento(CasoDaApi):
    async def perguntar(self, pergunta: str, lidos: list[int], resposta: str, pedido: str = "") -> str:
        """Devolve o que a tool entregou ao agente principal."""
        await self.enviar(
            pergunta,
            {"especialista_regulamento": {"request": pedido or pergunta}},
            *({"ler_capitulo": {"numero": numero}} for numero in lidos),
            resposta,
            "ok",
        )
        return [
            parte["function_response"]["response"]["result"]
            for evento in await self.eventos()
            for parte in evento["content"]["parts"]
            if parte.get("function_response", {}).get("name") == "especialista_regulamento"
        ][-1]

    async def tudo_o_que_foi_gravado(self) -> str:
        """Eventos pela API, pelo serviço de sessões e direto no arquivo."""
        relida = await SqliteSessionService(str(config.BANCO_SESSOES)).get_session(
            app_name=conversas.APP,
            user_id=conversas.USUARIO,
            session_id=self.sessao.rsplit("/", 1)[1],
        )
        with closing(sqlite3.connect(config.BANCO_SESSOES)) as banco:
            linhas = banco.execute(
                "SELECT event_data FROM events WHERE session_id = ?", (relida.id,)
            ).fetchall()
        texto = "".join(linha for (linha,) in linhas).encode().decode("unicode_escape", "ignore")
        return f"{await self.eventos()} {relida.events} {linhas} {texto}"


class Regulamento(CasoDoRegulamento):
    async def test_nem_ordem_nem_citacao_mudam_o_assunto(self) -> None:
        for caso, lidos, resposta in (
            *((caso, *dados) for caso, dados in QUATRO_CASOS.items()),
            ("só animais", [8], ANIMAIS),
            ("trecho curto", [4, 8], f"{RESUMO} É vedada a criação de animais."),
            ("paráfrase", [4, 8], f"{RESUMO} Ninguém pode ter criação de bichos à venda (Art. 52)."),
            ("artigo errado do mesmo capítulo", [4], "Art. 27"),
            ("artigo inexistente", [4], "Art. 222"),
            ("citações demais", [4], "Art. 21, Art. 23, Art. 24, Art. 25, Art. 26, Art. 27, Art. 28"),
        ):
            with self.subTest(caso=caso):
                await self.asyncSetUp()
                retorno = await self.perguntar(PERGUNTA, lidos, resposta)
                self.assertIn("das 9h às 20h", retorno)
                self.assertNotIn("22h", retorno)
                gravado = await self.tudo_o_que_foi_gravado()
                self.assertIn("das 9h às 20h", gravado)
                for alheio in ("criação de", "animais", "bichos", "Art. 52", "ler_capitulo"):
                    self.assertNotIn(alheio, gravado)

    async def test_outras_perguntas_recebem_o_seu_artigo(self) -> None:
        for pergunta, lidos, resposta, esperados in (
            ("A que horas fecha a piscina no sábado?", [8, 4], ANIMAIS, ["das 8h às 22h"]),
            ("Posso criar animais para vender?", [4, 8], PISCINA_DOMINGO, ["fins comerciais"]),
            ("Posso ter cachorro?", [8], "Art. 52", ["animais domésticos"]),
            ("Posso fazer obra no sábado?", [10], "Art. 70", ["das 9h às 13h"]),
            ("Posso furar a parede no sábado?", [8], f"{ANIMAIS} (Art. 52).", ["das 9h às 13h"]),
            ("Quanto é a multa por atraso?", [2], "Art. 11", ["O atraso sujeita"]),
            ("Qual o horário da academia?", [5], "não sei", ["das 6h às 23h"]),
            (
                "Até que horas a piscina abre no domingo e posso criar animais para vender?",
                [4, 8],
                PISCINA_DOMINGO,
                ["das 9h às 20h", "fins comerciais"],
            ),
        ):
            with self.subTest(pergunta=pergunta):
                await self.asyncSetUp()
                retorno = await self.perguntar(pergunta, lidos, resposta)
                for esperado in esperados:
                    self.assertIn(esperado, retorno)
                if len(esperados) == 1 and "piscina" not in pergunta:
                    self.assertNotIn("piscina", retorno)

    async def test_continuacao_herda_o_assunto_da_mensagem_anterior(self) -> None:
        await self.perguntar(PERGUNTA, [4], "Art. 22")
        retorno = await self.perguntar("E aos sábados?", [8], f"{ANIMAIS} (Art. 52).")
        self.assertIn("das 8h às 22h", retorno)
        self.assertNotIn("animais", await self.tudo_o_que_foi_gravado())

    async def test_mensagem_com_reserva_e_duvida_traz_so_a_duvida(self) -> None:
        retorno = await self.perguntar(
            f"Reserve a quadra para 2030-04-06. {PERGUNTA}", [4], "Art. 22", pedido=PERGUNTA
        )
        self.assertIn("das 9h às 20h", retorno)
        self.assertNotIn("quadra", retorno)

    async def test_sem_assunto_nem_artigo_pede_esclarecimento(self) -> None:
        for pergunta, resposta in (
            ("Isso é permitido?", ANIMAIS),
            ("Isso é permitido no condomínio?", f"{ANIMAIS} (Art. 52)."),
            ("Quanto é a multa por atraso?", f"{ANIMAIS} (Art. 52)."),
            ("Quem é o síndico no domingo?", "Art. 22"),
        ):
            with self.subTest(pergunta=pergunta):
                await self.asyncSetUp()
                self.assertIn("Nenhum artigo", await self.perguntar(pergunta, [8], resposta))
                gravado = await self.tudo_o_que_foi_gravado()
                self.assertNotIn("animais", gravado)
                self.assertNotIn("piscina", gravado)

    def test_todo_trecho_cabe_no_limite_e_vem_da_fonte(self) -> None:
        fonte = " ".join(texto for _, texto in regulamento.capitulos().values()).replace("**", "")
        self.assertEqual(sorted(regulamento.artigos()), list(range(1, 97)))
        for numero in regulamento.artigos():
            trecho = regulamento.trecho_para(regulamento.artigos()[numero].texto, f"Art. {numero}")
            self.assertTrue(trecho, numero)
            self.assertLessEqual(len(trecho), regulamento.LIMITE_DO_TRECHO)
            for paragrafo in trecho.splitlines():
                self.assertIn(paragrafo, fonte)

    def test_citacoes(self) -> None:
        for texto, esperado in (
            ("inciso II do artigo 22", [22]),
            ("Artigos 22 e 52", [22, 52]),
            ("arts. 22, 26 e 52", [22, 26, 52]),
            ("Art. 22, Art. 26", [22, 26]),
            ("a partir das 22 horas; Art. 999", []),
        ):
            self.assertEqual([a.numero for a in regulamento.artigos_citados(texto)], esperado, texto)


class AcoesSemConfirmacao(CasoDaApi):
    async def test_banco_travado(self) -> None:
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

    async def test_id_de_outra_sessao_recebe_409(self) -> None:
        pendente = {"id": await self.pedir_salao("2030-06-10"), "confirmado": True}
        dona = self.sessao
        criada = await self.http.post("/sessoes", json={"apartamento": "101"})
        self.sessao = f"/sessoes/{criada.json()['session_id']}"
        self.assertEqual((await self.confirmar(pendente)).status_code, 409)
        self.assertEqual(await self.do_101("reservas", "2030-06-10"), [])
        self.sessao = dona
        self.assertEqual((await self.confirmar(pendente)).status_code, 200)

    async def test_false_nega_e_nao_grava(self) -> None:
        resposta = {"id": await self.pedir_salao("2030-06-12"), "confirmado": False}
        self.assertEqual([(await self.confirmar(resposta)).status_code for _ in "12"], [200, 409])
        self.assertEqual(await self.do_101("reservas", "2030-06-12"), [])
