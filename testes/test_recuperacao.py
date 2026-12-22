"""Aprovações interrompidas: falhas no mesmo processo e quedas de verdade, em processos separados."""

import asyncio
import json
import os
import runpy
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from apoio import banco_travado, config
from google.adk.events import Event
from google.genai import types
from test_garantias import ANIMAIS, PERGUNTA, QUATRO_CASOS, CasoDoRegulamento

from aurora import api, condominio, conversas, ferramentas, recuperacao
from aurora.ferramentas import em_aberto

SALAO, VISITA = "2030-06-11", "2030-06-13"
TIPOS = {"reservas": SALAO, "visitantes": VISITA}


def consultar(sql: str) -> list[tuple]:
    with closing(sqlite3.connect(config.BANCO_CONDOMINIO)) as banco:
        return banco.execute(sql).fetchall()


class CasoDeRecuperacao(CasoDoRegulamento):
    async def pedir(self, tipo: str) -> dict:
        pedir = self.pedir_salao if tipo == "reservas" else self.pedir_visita
        return {"id": await pedir(TIPOS[tipo]), "confirmado": True}

    async def desfechos(self) -> list[dict]:
        return [
            evento["custom_metadata"]["resultado"]
            for evento in await self.eventos()
            if "resultado" in evento.get("custom_metadata", {})
        ]

    async def aprovar_com_banco_travado(self, tipo: str = "reservas") -> dict:
        """Aprova com o banco travado e deixa a recuperação parada, com a operação na fila."""
        pendente = await self.pedir(tipo)
        with banco_travado():
            resposta = await self.confirmar(pendente)
            await recuperacao.parar()
        self.assertEqual(resposta.status_code, 200, resposta.text)
        self.assertIn("não precisa repetir", resposta.json()["resposta"])
        self.assertEqual(resposta.json()["confirmacoes_pendentes"], [])
        self.assertEqual(await self.do_101(tipo, TIPOS[tipo]), [])
        return pendente


class FalhasTransitorias(CasoDeRecuperacao):
    async def test_banco_travado_e_concluido_sem_novo_pedido(self) -> None:
        for tipo, data in TIPOS.items():
            with self.subTest(tipo=tipo):
                await self.asyncSetUp()
                pendente = await self.pedir(tipo)
                with banco_travado():
                    resposta = await self.confirmar(pendente)
                    self.assertIn("não precisa repetir", resposta.json()["resposta"])
                    await asyncio.sleep(0.5)  # as primeiras rodadas falham
                    self.assertTrue(em_aberto)
                await self.esperar_recuperacao()
                self.assertEqual(len(await self.do_101(tipo, data)), 1)
                (desfecho,) = await self.desfechos()
                self.assertIn(desfecho["status"], ("reservada", "autorizado"))
                self.assertEqual((await self.confirmar(pendente)).status_code, 409)
                self.assertEqual(len(await self.do_101(tipo, data)), 1)

    async def test_falha_depois_do_commit_devolve_o_mesmo_codigo(self) -> None:
        pendente = await self.pedir("reservas")
        concluir = ferramentas.concluir

        def gravar_e_falhar(*args, **kwargs):
            concluir(*args, **kwargs)
            raise RuntimeError("falha depois do commit")

        with patch.object(ferramentas, "concluir", gravar_e_falhar):
            self.assertEqual((await self.confirmar(pendente)).status_code, 200)
        (reserva,) = await self.do_101("reservas", SALAO)
        await self.esperar_recuperacao()
        self.assertEqual((await self.desfechos())[0]["codigo"], reserva["codigo"])
        self.assertEqual(await self.do_101("reservas", SALAO), [reserva])

    async def test_falha_ao_gravar_o_evento_do_resultado(self) -> None:
        pendente = await self.pedir("reservas")
        gravar = conversas.SessoesEmOrdem.append_event

        async def falhar_no_resultado(servico, session, event):
            if event.author != "user" and event.get_function_responses():
                raise sqlite3.OperationalError("database is locked")
            return await gravar(servico, session, event)

        with patch.object(conversas.SessoesEmOrdem, "append_event", falhar_no_resultado):
            self.assertEqual((await self.confirmar(pendente)).status_code, 500)
        await self.esperar_recuperacao()
        (reserva,) = await self.do_101("reservas", SALAO)
        self.assertEqual([d["codigo"] for d in await self.desfechos()], [reserva["codigo"]])

    async def test_decisao_nao_gravada_continua_pendente(self) -> None:
        pendente = await self.pedir("reservas")
        with patch.object(
            conversas.SessoesEmOrdem, "append_event", side_effect=sqlite3.OperationalError("locked")
        ):
            self.assertEqual((await self.confirmar(pendente)).status_code, 500)
        self.assertEqual(em_aberto, {})
        self.assertEqual(await self.do_101("reservas", SALAO), [])
        self.assertEqual((await self.confirmar(pendente)).status_code, 200)
        self.assertEqual(len(await self.do_101("reservas", SALAO)), 1)

    async def test_uma_operacao_com_defeito_nao_segura_as_outras(self) -> None:
        await self.aprovar_com_banco_travado("visitantes")
        ruim = next(iter(em_aberto.values()))
        await self.aprovar_com_banco_travado("reservas")
        concluir = ferramentas.concluir

        def falhar_numa(operacao, **kwargs):
            if operacao == ruim:
                raise KeyError("defeito")
            return concluir(operacao, **kwargs)

        with patch.object(ferramentas, "concluir", falhar_numa):
            recuperacao.iniciar()
            await asyncio.sleep(0.5)
        self.assertEqual(len(await self.do_101("reservas", SALAO)), 1)
        await self.esperar_recuperacao()
        self.assertEqual(len(await self.do_101("visitantes", VISITA)), 1)

    async def test_execucoes_simultaneas_da_mesma_operacao(self) -> None:
        """Conta as gravações: a restrição de unicidade esconderia uma segunda tentativa."""
        for tipo, gravacao in (("reservas", "inserir_reserva"), ("visitantes", "inserir_visitante")):
            with self.subTest(tipo=tipo):
                await self.asyncSetUp()
                await self.aprovar_com_banco_travado(tipo)
                (operacao,) = em_aberto.values()
                with patch.object(condominio, gravacao, wraps=getattr(condominio, gravacao)) as gravar:
                    resultados = await asyncio.gather(
                        *(asyncio.to_thread(ferramentas.concluir, operacao) for _ in range(8))
                    )
                    recuperacao.iniciar()
                    await self.esperar_recuperacao()
                self.assertEqual(gravar.call_count, 1)
                self.assertEqual([r for r in resultados if r != resultados[0]], [])
                self.assertEqual(len(await self.do_101(tipo, TIPOS[tipo])), 1)


class DesfechosDefinitivos(CasoDeRecuperacao):
    async def test_disputa_perdida_nao_reabre_quando_a_data_fica_livre(self) -> None:
        pendente = await self.pedir("reservas")
        with banco_travado() as outra:
            await self.confirmar(pendente)
            outra.execute(
                "INSERT INTO reservas (codigo, apartamento, area, data)"
                " VALUES ('RSV-TESTE', '302', 'salao-de-festas', ?)", (SALAO,)
            )
            outra.commit()
        await self.esperar_recuperacao()
        self.assertEqual([d["status"] for d in await self.desfechos()], ["ocupada"])
        self.assertNotIn("302", (await self.desfechos())[0]["mensagem"])
        condominio.cancelar("302", "salao-de-festas", SALAO)
        await recuperacao.retomar()
        await self.esperar_recuperacao()
        self.assertEqual(await self.do_101("reservas", SALAO), [])
        self.assertEqual((await self.confirmar(pendente)).status_code, 409)

    async def test_recusa_nao_vira_operacao(self) -> None:
        negada = {**await self.pedir("reservas"), "confirmado": False}
        self.assertEqual((await self.confirmar(negada)).status_code, 200)
        await recuperacao.retomar()
        self.assertEqual(em_aberto, {})
        self.assertEqual(consultar("SELECT * FROM operacoes"), [])

    async def cancelar_salao(self) -> str:
        await self.enviar(
            "Desisti, cancele.",
            {"transfer_to_agent": {"agent_name": "especialista_reservas"}},
            {"cancelar_minha_reserva": {"area": "salao-de-festas", "data": SALAO}},
            "ok",
        )
        return str((await self.eventos())[-2])

    async def test_cancelamento_posterior_nao_e_desfeito(self) -> None:
        self.assertEqual((await self.confirmar(await self.pedir("reservas"))).status_code, 200)
        self.assertIn("cancelada", await self.cancelar_salao())
        await recuperacao.retomar()
        await self.esperar_recuperacao()
        self.assertEqual(await self.do_101("reservas", SALAO), [])

    async def test_quem_desiste_antes_da_gravacao_nao_e_cobrado(self) -> None:
        await self.aprovar_com_banco_travado()
        pedido_em_uma_sessao = self.sessao
        criada = await self.http.post("/sessoes", json={"apartamento": "101"})
        self.sessao = f"/sessoes/{criada.json()['session_id']}"  # cancela por outra conversa
        self.assertIn("antes de ser gravada", await self.cancelar_salao())
        recuperacao.iniciar()
        await self.esperar_recuperacao()
        self.sessao = pedido_em_uma_sessao
        self.assertEqual([d["status"] for d in await self.desfechos()], ["desistida"])
        self.assertEqual(await self.do_101("reservas", SALAO), [])

    async def test_cancelamento_de_outro_apartamento_nao_encerra(self) -> None:
        await self.aprovar_com_banco_travado()
        aprovada = self.sessao
        criada = await self.http.post("/sessoes", json={"apartamento": "302"})
        self.sessao = f"/sessoes/{criada.json()['session_id']}"
        self.assertIn("não tem reserva ativa", await self.cancelar_salao())
        self.sessao = aprovada
        recuperacao.iniciar()
        await self.esperar_recuperacao()
        self.assertEqual(len(await self.do_101("reservas", SALAO)), 1)

    async def test_pedido_repetido_nao_pede_outra_confirmacao(self) -> None:
        await self.aprovar_com_banco_travado()
        resposta = await self.enviar(
            "Reserve de novo.",
            {"transfer_to_agent": {"agent_name": "especialista_reservas"}},
            {"reservar_area": {"area": "salao-de-festas", "data": SALAO}},
            "ok",
        )
        self.assertEqual(resposta["confirmacoes_pendentes"], [])

    async def test_data_que_ja_passou_nao_e_gravada(self) -> None:
        await self.aprovar_com_banco_travado()
        with patch.object(ferramentas, "date") as calendario:
            calendario.today.return_value.isoformat.return_value = "2030-06-12"
            recuperacao.iniciar()
            await self.esperar_recuperacao()
        self.assertEqual([d["status"] for d in await self.desfechos()], ["vencida"])
        self.assertEqual(await self.do_101("reservas", SALAO), [])


class AtualizacaoERestauracao(CasoDeRecuperacao):
    async def test_aprovacao_da_versao_anterior_nao_e_reexecutada(self) -> None:
        pendente = await self.pedir("reservas")
        sessao = await conversas.buscar_sessao(self.sessao.rsplit("/", 1)[1])
        antiga = types.FunctionResponse(
            id=pendente["id"], name="adk_request_confirmation", response={"confirmed": True}
        )
        await conversas.servico_de_sessoes.append_event(
            sessao,
            Event(author="user", content=types.UserContent([types.Part(function_response=antiga)])),
        )
        ainda_aberta = await self.pedir("visitantes")
        with closing(sqlite3.connect(config.BANCO_CONDOMINIO)) as banco:
            banco.execute("DROP TABLE operacoes")
            antes = banco.execute("SELECT * FROM reservas").fetchall()

        condominio.preparar()
        await recuperacao.retomar()
        self.assertEqual(em_aberto, {})
        self.assertEqual(consultar("SELECT * FROM reservas"), antes)
        self.assertEqual((await self.confirmar(pendente)).status_code, 409)
        self.assertEqual((await self.confirmar(ainda_aberta)).status_code, 200)
        self.assertEqual(len(await self.do_101("visitantes", VISITA)), 1)
        await recuperacao.retomar()  # agora a sessão tem uma aprovação nova e uma antiga
        self.assertEqual(em_aberto, {})
        self.assertEqual(consultar("SELECT * FROM reservas"), antes)

    async def test_restaurar_apaga_as_operacoes(self) -> None:
        iniciais = consultar("SELECT * FROM reservas")
        await self.aprovar_com_banco_travado()
        with patch("builtins.print"):
            runpy.run_module("aurora.restaurar", run_name="__main__")
        recuperacao.iniciar()  # a fila em memória também não pode reaplicar nada
        await self.esperar_recuperacao()
        await recuperacao.retomar()
        self.assertEqual(em_aberto, {})
        self.assertEqual(consultar("SELECT * FROM reservas"), iniciais)
        self.assertEqual(consultar("SELECT * FROM operacoes"), [])


# --- Quedas de verdade --------------------------------------------------------
# Cada cenário usa a própria pasta. Um processo pede e aprova, e é encerrado no ponto escolhido;
# outros dois sobem a API por inteiro, sem restaurar.

PONTOS = ("antes da decisão", "antes do commit", "depois do commit", "banco travado")


class _Processo(CasoDeRecuperacao):
    """O que cada processo filho executa; não é um teste por si só."""

    async def perguntar_os_quatro(self) -> dict:
        sessoes = {}
        for caso, (lidos, resposta) in QUATRO_CASOS.items():
            criada = await self.http.post("/sessoes", json={"apartamento": "201"})
            self.sessao = sessoes[caso] = f"/sessoes/{criada.json()['session_id']}"
            await self.perguntar(PERGUNTA, lidos, resposta)
        return sessoes

    async def regulamento(self, etapa: str) -> None:
        arquivo = config.BANCO_SESSOES.parent / "sessoes.json"
        if etapa == "aprovar":
            arquivo.write_text(json.dumps(await self.perguntar_os_quatro()))
        gravado = {}
        for caso, self.sessao in json.loads(arquivo.read_text()).items():
            gravado[caso] = [await self.eventos(), await self.tudo_o_que_foi_gravado()]
        print(json.dumps(gravado))

    async def aprovar(self, ponto: str, tipo: str) -> None:
        pendente = await self.pedir(tipo)
        (config.BANCO_SESSOES.parent / "pedido.json").write_text(json.dumps([self.sessao, pendente]))
        if ponto == "banco travado":
            with closing(sqlite3.connect(config.BANCO_CONDOMINIO)) as outra:
                outra.execute("BEGIN IMMEDIATE")  # sem encurtar a espera real de 10 segundos
                resposta = (await self.confirmar(pendente)).json()["resposta"]
            async with asyncio.timeout(20):  # só espera: nenhuma chamada à API
                while em_aberto:
                    await asyncio.sleep(0.1)
            print(json.dumps({"resposta": resposta, **await self.situacao(tipo, pendente)}))
            return

        gravar, concluir = conversas.SessoesEmOrdem.append_event, ferramentas.concluir

        async def cair_na_decisao(servico, session, event):
            if event.author == "user" and event.get_function_responses():
                os._exit(9)
            return await gravar(servico, session, event)

        def cair_depois(*args, **kwargs):
            concluir(*args, **kwargs)
            os._exit(9)

        alvo, nome, queda = {
            "antes da decisão": (conversas.SessoesEmOrdem, "append_event", cair_na_decisao),
            "antes do commit": (condominio, "_registrar", lambda *_: os._exit(9)),
            "depois do commit": (ferramentas, "concluir", cair_depois),
        }[ponto]
        with patch.object(alvo, nome, queda):
            await self.confirmar(pendente)

    async def subir(self, tipo: str) -> None:
        self.sessao, pendente = json.loads((config.BANCO_SESSOES.parent / "pedido.json").read_text())
        async with asyncio.timeout(20):
            while em_aberto:
                await asyncio.sleep(0.02)
        print(json.dumps(await self.situacao(tipo, pendente)))

    async def situacao(self, tipo: str, pendente: dict) -> dict:
        """Os efeitos são lidos antes de qualquer reenvio."""
        return {
            "efeitos": await self.do_101(tipo, TIPOS[tipo]),
            "operacoes": consultar("SELECT confirmacao, resultado FROM operacoes"),
            "desfechos": await self.desfechos(),
            "eventos": len(await self.eventos()),
            "reenvio": (await self.confirmar({**pendente, "confirmado": True})).status_code,
            "efeitos depois": await self.do_101(tipo, TIPOS[tipo]),
        }

    async def runTest(self) -> None:
        _, etapa, ponto, tipo = sys.argv
        async with api.app.router.lifespan_context(api.app):
            if ponto == "regulamento":
                await self.regulamento(etapa)
            else:
                await (self.aprovar(ponto, tipo) if etapa == "aprovar" else self.subir(tipo))

    async def asyncSetUp(self) -> None:
        if sys.argv[1] == "aprovar":
            await super().asyncSetUp()
        else:
            self.preparar_http()


def _cenario(ponto: str, tipo: str) -> list[dict]:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as pasta:
        saidas = []
        for etapa in ("aprovar", "subir", "subir"):
            processo = subprocess.run(
                [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), etapa, ponto, tipo],
                env={**os.environ, "AURORA_PASTA_DE_TESTE": pasta, "PYTHONPATH": str(config.RAIZ)},
                capture_output=True, text=True, encoding="utf-8", timeout=90,
            )
            caiu = etapa == "aprovar" and ponto in PONTOS[:3]
            assert processo.returncode == (9 if caiu else 0), processo.stderr[-3000:]
            if not caiu:
                saidas.append(json.loads(processo.stdout.splitlines()[-1]))
        return saidas


class QuedasDoProcesso(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        casos = [(ponto, tipo) for ponto in PONTOS for tipo in TIPOS] + [("regulamento", "-")]
        with ThreadPoolExecutor(min(8, os.cpu_count() or 4)) as grupo:
            cls.saidas = dict(zip(casos, grupo.map(lambda caso: _cenario(*caso), casos)))

    def test_queda_antes_da_decisao_mantem_a_pendencia(self) -> None:
        for tipo in TIPOS:
            with self.subTest(tipo=tipo):
                primeira, segunda = self.saidas["antes da decisão", tipo]
                self.assertEqual((primeira["efeitos"], primeira["operacoes"]), ([], []))
                self.assertEqual(primeira["reenvio"], 200)  # a primeira resposta válida ao id
                self.assertEqual(len(primeira["efeitos depois"]), 1)
                self.assertEqual(segunda["efeitos"], primeira["efeitos depois"])
                self.assertEqual(segunda["reenvio"], 409)

    def test_queda_depois_da_decisao_produz_um_efeito(self) -> None:
        for ponto in ("antes do commit", "depois do commit", "banco travado"):
            for tipo in TIPOS:
                with self.subTest(ponto=ponto, tipo=tipo):
                    primeira, *outras = self.saidas[ponto, tipo]
                    self.assertEqual(len(primeira["efeitos"]), 1)
                    self.assertEqual(len(primeira["operacoes"]), 1)
                    self.assertEqual(len(primeira["desfechos"]), 1)
                    self.assertEqual(primeira["reenvio"], 409)
                    self.assertEqual(primeira["efeitos depois"], primeira["efeitos"])
                    if tipo == "reservas":
                        codigo = primeira["efeitos"][0]["codigo"]
                        self.assertEqual(primeira["desfechos"][0]["codigo"], codigo)
                    for outra in outras:
                        self.assertEqual(outra, {k: v for k, v in primeira.items() if k != "resposta"})

    def test_regulamento_continua_sem_outro_assunto_apos_dois_reinicios(self) -> None:
        antes, *reinicios = self.saidas["regulamento", "-"]
        for caso in QUATRO_CASOS:
            with self.subTest(caso=caso):
                eventos, gravado = antes[caso]
                self.assertIn("das 9h às 20h", gravado)
                self.assertNotIn(ANIMAIS[:30], gravado)
                self.assertNotIn("animais", gravado)
                for depois in reinicios:
                    self.assertEqual(depois[caso], [eventos, gravado])

    def test_mensagem_durante_o_bloqueio_real(self) -> None:
        for tipo in TIPOS:
            self.assertIn("não precisa repetir", self.saidas["banco travado", tipo][0]["resposta"])


def load_tests(loader, testes, padrao):
    """Deixa de fora a classe que só roda nos processos filhos."""
    classes = (FalhasTransitorias, DesfechosDefinitivos, AtualizacaoERestauracao, QuedasDoProcesso)
    return unittest.TestSuite(loader.loadTestsFromTestCase(classe) for classe in classes)


if __name__ == "__main__":
    resultado = unittest.TextTestRunner(stream=sys.stderr).run(unittest.TestSuite([_Processo()]))
    sys.exit(not resultado.wasSuccessful())
