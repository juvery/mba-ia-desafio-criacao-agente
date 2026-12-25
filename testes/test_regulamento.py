"""Escolha dos artigos: assunto de cada parte da pergunta, dias da semana e continuações.

A tabela de dias e as listas de artigos são escritas aqui, à parte do código que elas conferem.
"""

import re
import unittest
from itertools import combinations, product
from unittest.mock import patch

from apoio import config  # noqa: F401  (prepara os bancos temporários antes do resto)
from test_garantias import ANIMAIS, CasoDoRegulamento

from aurora import regulamento

SEGUNDA_A_SABADO = "De segunda a sábado, a piscina funciona das 8h às 22h."
DOMINGO_E_FERIADO = "Aos domingos e feriados, a piscina funciona das 9h às 20h."
REGRA_DE_ANIMAIS = "É proibida a permanência de animais, ainda que acompanhados"
CAES_GUIA = "com exceção dos cães-guia e de assistência"
HORARIO_DA_ACADEMIA = "todos os dias, das 6h às 23h"

DIAS = {
    "na segunda": SEGUNDA_A_SABADO,
    "na terça": SEGUNDA_A_SABADO,
    "na quarta-feira": SEGUNDA_A_SABADO,
    "nas quintas-feiras": SEGUNDA_A_SABADO,
    "às sextas": SEGUNDA_A_SABADO,
    "no sábado": SEGUNDA_A_SABADO,
    "no domingo": DOMINGO_E_FERIADO,
    "nos feriados": DOMINGO_E_FERIADO,
}
# Pergunta de horário -> único artigo que informa o funcionamento.
COM_HORARIO = {
    "Qual é o horário da piscina?": 22,
    "Que horas a academia abre?": 29,
    "Qual o horário da brinquedoteca?": 33,
    "Até que horas o playground funciona?": 34,
    "Qual é o horário de silêncio?": 16,
    "Qual o horário para mudanças?": 62,
    "Em que horário posso fazer obras?": 70,
    "Bom dia! Sou novo aqui, qual é o horário da academia?": 29,
    "Quando a academia funciona?": 29,
    "A piscina está aberta no feriado?": 22,
    "Posso fazer obra no sábado?": 70,
    "Que dias posso fazer obra?": 70,
    "Quero treinar na academia às 5h, posso?": 29,
    "Posso ir na piscina no domingo às 20h30?": 22,
}


def trecho(pergunta: str, indicacao: str = "", pedido: str = "", anteriores: tuple = ()) -> str:
    """``anteriores`` da mais recente para a mais antiga, como o callback envia."""
    return regulamento.trecho_para(pergunta, indicacao, pedido, anteriores) or ""


def numeros(texto: str) -> list[int]:
    return [int(n) for n in re.findall(r"^Art\. (\d+)", texto, flags=re.MULTILINE)]


class PerguntaDeHorario(unittest.TestCase):
    def test_nenhuma_citacao_acrescenta_artigo(self) -> None:
        """Cada área com cada um dos 96 artigos indicado sozinho, e ao lado do certo."""
        for pergunta, certo in COM_HORARIO.items():
            esperado = trecho(pergunta)
            self.assertEqual(numeros(esperado), [certo], pergunta)
            intrusos = [
                n for n in regulamento.artigos()
                if trecho(pergunta, f"Art. {n}") != esperado
                or trecho(pergunta, f"Art. {n} e {certo}") != esperado
            ]
            self.assertEqual(intrusos, [], pergunta)

    def test_area_sem_horario_no_regulamento_nao_recebe_outro_artigo(self) -> None:
        for area in ("da churrasqueira", "da quadra", "do salão de festas", "da garagem"):
            for indicacao in ("", "Art. 36", "Art. 56", "Art. 22"):
                with self.subTest(area=area, indicacao=indicacao):
                    self.assertEqual(trecho(f"Qual é o horário {area}?", indicacao), "")

    def test_mais_de_uma_area(self) -> None:
        for pergunta, esperados in (
            ("Qual o horário da piscina e da academia?", [22, 29]),
            ("Que horas abrem a brinquedoteca, o playground e a academia?", [29, 33, 34]),
            ("Qual o horário da academia? E o da piscina?", [22, 29]),
            ("Qual o horário da academia e da churrasqueira?", [29]),
        ):
            with self.subTest(pergunta=pergunta):
                self.assertEqual(sorted(numeros(trecho(pergunta, "Art. 56"))), esperados)


# Pergunta sobre regra -> artigo certo e a frase que responde, em perguntas que não são de horário.
REGRAS = {
    "Posso ouvir música na academia?": (32, "aparelhos de som"),
    "Preciso de exame para usar a piscina?": (23, "exame dermatológico"),
    "Criança pode ficar sozinha na piscina?": (24, "Menores de doze anos"),
    "Posso comer na piscina?": (26, "consumir alimentos"),
    "Posso levar garrafa de vidro na piscina?": (26, "recipientes de vidro"),
    "Quantos convidados posso levar na piscina?": (27, "quatro convidados"),
    "Preciso de toalha na academia?": (30, "toalha individual"),
    "Posso lavar o carro na garagem?": (79, "lavar veículos"),
    "Posso alugar minha vaga?": (80, "a locação é permitida"),
    "Posso levar cachorro no elevador?": (55, "elevador de serviço"),
    "Cachorro precisa de coleira?": (54, "guia e coleira"),
    "Posso usar carvão na churrasqueira?": (40, "carvão ou lenha"),
    "Preciso avisar o síndico para fazer reforma?": (69, "comunicada previamente"),
    "Como embalar os móveis na mudança?": (65, "embrulhados"),
    "Como separar o lixo reciclável?": (84, "papel e papelão"),
    "Posso ter um cachorro?": (52, "animais domésticos"),
    "Posso pintar a parede do quarto?": (69, "pintura interna"),
    "Onde guardo minha bicicleta?": (82, "bicicletário"),
}
# Nestas, nenhuma citação errada acrescenta texto.
SEM_INTRUSOS = [
    "Posso ouvir música na academia?", "Posso comer na piscina?",
    "Posso levar garrafa de vidro na piscina?", "Preciso de toalha na academia?",
    "Posso lavar o carro na garagem?", "Posso alugar minha vaga?",
    "Posso levar cachorro no elevador?", "Cachorro precisa de coleira?",
    "Posso usar carvão na churrasqueira?", "Como separar o lixo reciclável?",
]


class PerguntaDeRegra(unittest.TestCase):
    def test_a_frase_que_responde_chega(self) -> None:
        for pergunta, (artigo, frase) in REGRAS.items():
            with self.subTest(pergunta=pergunta):
                self.assertIn(frase, trecho(pergunta, f"Art. {artigo}"))

    def test_citacao_errada_nao_acrescenta_texto(self) -> None:
        for pergunta in SEM_INTRUSOS:
            esperado = trecho(pergunta)
            self.assertIn(REGRAS[pergunta][1], esperado)
            intrusos = [n for n in regulamento.artigos() if trecho(pergunta, f"Art. {n}") != esperado]
            self.assertEqual(intrusos, [], pergunta)

    def test_regra_de_outra_area_do_mesmo_artigo_nao_serve(self) -> None:
        """O art. 35 fala do playground; a academia só aparece no parágrafo sobre defeitos."""
        for indicacao in ("", "Art. 29", "Art. 35"):
            retorno = trecho("Adolescente pode usar a academia?", indicacao)
            self.assertNotIn("uso dos brinquedos por adolescentes", retorno)
        self.assertIn("catorze e dezesseis", trecho("Adolescente pode usar a academia?", "Art. 29"))
        self.assertIn("I. o uso dos brinquedos", trecho("Adolescente pode usar o playground?"))

    def test_so_o_inciso_que_responde(self) -> None:
        for pergunta, certo, alheios in (
            ("Posso comer na piscina?", "II. consumir alimentos", ("animais", "bronzeadores")),
            ("Bebê pode entrar na piscina de fralda?", "VIII. a entrada", ("animais", "vidro")),
            ("Posso lavar o carro na garagem?", "I. lavar veículos", ("menores de idade",)),
        ):
            with self.subTest(pergunta=pergunta):
                retorno = trecho(pergunta)
                self.assertIn(certo, retorno)
                for alheio in alheios:
                    self.assertNotIn(alheio, retorno)
        piscina = trecho("Criança pode ficar sozinha na piscina?", "Art. 24")
        self.assertEqual(numeros(piscina), [24])
        self.assertNotIn("animais", piscina)


class AreaEAssunto(unittest.TestCase):
    def test_cachorro_em_cada_area(self) -> None:
        for area, certo in (
            ("na academia", 56), ("na quadra", 56), ("no salão de festas", 56), ("na piscina", 26),
        ):
            for indicacao in ("", f"Art. {certo}", "Art. 29", "Art. 22", "Art. 35"):
                with self.subTest(area=area, indicacao=indicacao):
                    retorno = trecho(f"Posso entrar com meu cachorro {area}?", indicacao)
                    self.assertEqual(numeros(retorno), [certo])
        self.assertIn(CAES_GUIA, trecho("Posso entrar com meu cachorro na academia?"))
        piscina = trecho("Posso levar meu cachorro na piscina?")
        self.assertIn("VI. entrar com animais de qualquer espécie", piscina)
        self.assertNotIn("bronzeadores", piscina)

    def test_sem_artigo_que_responda_nao_arrisca_um(self) -> None:
        for indicacao in ("", "Art. 56", "Art. 91"):
            self.assertEqual(trecho("Posso fumar na piscina?", indicacao), "")

    def test_no_playground_as_duas_regras_valem(self) -> None:
        retorno = trecho("Posso levar meu cachorro no playground?", "Art. 35 e 56")
        self.assertEqual(sorted(numeros(retorno)), [35, 56])
        self.assertIn("II. a presença de animais", retorno)
        self.assertNotIn("patinetes", retorno)

    def test_horario_e_animais_na_mesma_mensagem(self) -> None:
        for pergunta, certos in (
            ("Qual o horário da academia e posso entrar com meu cachorro?", [29, 56]),
            ("Posso entrar com meu cachorro na academia e qual o horário?", [29, 56]),
            ("Qual o horário da academia? Pode cachorro?", [29, 56]),
            ("Qual o horário da academia e posso criar animais para vender?", [29, 52]),
            ("Que horas a piscina fecha e posso entrar com meu cachorro?", [22, 26]),
            ("Que horas a piscina fecha e posso levar meu cachorro na academia?", [22, 56]),
            ("Preciso de exame para a piscina e a que horas ela abre na quarta?", [22, 23]),
        ):
            for indicacao in ("", "Art. 29", "Art. 56", "Art. 29 e 56"):
                if indicacao and certos != [29, 56]:
                    continue
                with self.subTest(pergunta=pergunta, indicacao=indicacao):
                    self.assertEqual(sorted(numeros(trecho(pergunta, indicacao))), certos)

    def test_pedido_incompleto_do_agente_nao_descarta_assunto(self) -> None:
        pergunta = "Qual o horário da academia e posso entrar com meu cachorro?"
        for pedido in ("Qual o horário da academia?", "Pode entrar cachorro?"):
            with self.subTest(pedido=pedido):
                self.assertEqual(sorted(numeros(trecho(pergunta, "", pedido))), [29, 56])

    def test_citacao_ainda_ajuda_quando_as_palavras_nao_batem(self) -> None:
        for pergunta, certo in (
            ("Posso comer na piscina?", 26),
            ("Preciso de exame para usar a piscina?", 23),
            ("Posso levar convidados na piscina no domingo?", 27),
            ("Posso ter um cachorro?", 52),
            ("Qual a velocidade por hora na garagem?", 78),
            ("Visitantes podem usar a piscina no domingo?", 27),
            ("Até que horas posso fazer festa no salão?", 39),
            ("Posso jogar lixo pela janela?", 10),
            ("Posso fumar na piscina?", 10),
        ):
            with self.subTest(pergunta=pergunta):
                self.assertIn(certo, numeros(trecho(pergunta, f"Art. {certo}")))


class Dias(unittest.TestCase):
    PERGUNTA = "A que horas fecha a piscina {}?"

    def conferir(self, pergunta: str, esperados: set[str], **contexto) -> None:
        with self.subTest(pergunta=pergunta, **contexto):
            retorno = trecho(pergunta, "Art. 22", **contexto)
            self.assertEqual(numeros(retorno), [22])
            achados = {i for i in (SEGUNDA_A_SABADO, DOMINGO_E_FERIADO) if i in retorno}
            self.assertEqual(achados, esperados)

    def test_cada_dia_e_cada_par_nas_duas_ordens(self) -> None:
        for dia, inciso in DIAS.items():
            self.conferir(self.PERGUNTA.format(dia), {inciso})
        for a, b in combinations(DIAS, 2):
            for par in (f"{a} e {b}", f"{b} e {a}", f"{a}, {b}"):
                self.conferir(self.PERGUNTA.format(par), {DIAS[a], DIAS[b]})

    def test_formas_de_escrever(self) -> None:
        for forma in (
            "na terça", "na terca", "na terça-feira", "nas terças", "nas terças-feiras",
            "NA TERÇA", "nos dias úteis", "durante a semana", "de segunda a sexta",
            "de terça até quinta", "entre terça e quinta", "de segunda-feira a sábado",
        ):
            self.conferir(self.PERGUNTA.format(forma), {SEGUNDA_A_SABADO})
        for forma in (
            "no fim de semana", "nos fins de semana", "no final de semana", "todos os dias",
            "todos os dias da semana", "de sexta a domingo", "de segunda a domingo",
            "na terça e nos feriados", "na terça, no sábado e no domingo", "aos domingos e às terças",
        ):
            self.conferir(self.PERGUNTA.format(forma), {SEGUNDA_A_SABADO, DOMINGO_E_FERIADO})

    def test_dia_que_e_feriado_segue_o_feriado(self) -> None:
        for forma in (
            "na terça-feira, que é feriado", "na terça que seja expressamente um feriado",
            "na terça se for feriado", "numa terça de feriado", "em feriado que cai na terça",
            "no feriado de terça-feira", "no feriado da terça",
        ):
            self.conferir(self.PERGUNTA.format(forma), {DOMINGO_E_FERIADO})
        self.conferir(self.PERGUNTA.format("na terça, que não é feriado"), {SEGUNDA_A_SABADO})
        self.conferir(
            self.PERGUNTA.format("na quarta e na terça, que é feriado"),
            {SEGUNDA_A_SABADO, DOMINGO_E_FERIADO},
        )

    def test_dia_incerto_preserva_os_dois_incisos(self) -> None:
        for forma in (
            "hoje", "amanhã e no domingo", "no dia 2030-03-10 e no domingo", "no sáb e no domingo",
            "todos os dias exceto domingo", "",
        ):
            self.conferir(self.PERGUNTA.format(forma), {SEGUNDA_A_SABADO, DOMINGO_E_FERIADO})

    def test_dias_diferentes_em_duas_perguntas_da_mensagem(self) -> None:
        for pergunta in (
            "A que horas a piscina fecha no domingo e qual é o horário na terça?",
            "A piscina abre no domingo? E na terça?",
            "Na terça e no domingo, a que horas fecha a piscina?",
        ):
            self.conferir(pergunta, {SEGUNDA_A_SABADO, DOMINGO_E_FERIADO})

    def test_dia_sem_inciso_preserva_todos(self) -> None:
        """O regulamento atual cobre a semana toda; este artigo de exemplo esquece o sábado."""
        incisos = ["I. De segunda a sexta, das 8h às 22h.", "II. Aos domingos, das 9h às 20h."]
        paragrafos = [(p, frozenset({"piscina"})) for p in ("Art. 22. Períodos:", *incisos)]
        with patch.object(regulamento, "_paragrafos", lambda _: paragrafos):
            self.assertNotIn(incisos[0], trecho(self.PERGUNTA.format("no domingo")))
            retorno = trecho(self.PERGUNTA.format("no sábado e no domingo"))
        for inciso in incisos:
            self.assertIn(inciso, retorno)

    def test_segunda_que_nao_e_dia(self) -> None:
        self.conferir("Que horas a piscina fecha no domingo? É a segunda vez que pergunto.",
                      {DOMINGO_E_FERIADO})

    def test_intervalos_de_outras_atividades(self) -> None:
        for pergunta, certo, regra in (
            ("Posso fazer obra com barulho na quarta e no sábado?", 70,
             "de segunda a sexta, das 8h às 17h, e aos sábados, das 9h às 13h"),
            ("Posso furar a parede na quarta?", 70, "de segunda a sexta, das 8h às 17h"),
            ("Que horas posso fazer reforma na quarta e no sábado?", 70, "aos sábados, das 9h às 13h"),
            ("Posso fazer mudança na terça e no sábado?", 62,
             "de segunda a sexta, das 8h às 17h, e aos sábados, das 8h às 12h"),
        ):
            with self.subTest(pergunta=pergunta):
                retorno = trecho(pergunta)
                self.assertEqual(numeros(retorno), [certo])
                self.assertIn(regra, retorno)
        self.assertIn("Em situações de emergência", trecho("Posso fazer obra na quarta?"))


class Continuacao(unittest.TestCase):
    def test_herda_so_o_que_falta(self) -> None:
        academia = "Qual é o horário da academia?"
        domingo = "A que horas a piscina fecha no domingo?"
        for anteriores, pergunta, certos in (
            ([academia], "E posso levar meu cachorro?", [56]),
            ([academia], "Posso ter um cachorro?", [52]),
            ([domingo], "Posso ter um cachorro?", [52]),
            ([domingo], "E posso levar meu cachorro?", [26]),
            ([domingo], "E a academia?", [29]),
            ([academia], "Obrigado! E a piscina?", [22]),
            (["Que horas posso fazer obra na terça?"], "E para fazer mudança?", [62]),
            ([academia], "E animais?", [56]),
            ([academia], "Posso levar cachorro lá?", [56]),
            (["Posso entrar com meu cachorro na academia?"], "E qual é o horário dela?", [29]),
            ([f"{academia[:-1]} e posso entrar com meu cachorro?"], "E da piscina?", [22, 26]),
            (["Reserve a quadra para 2030-04-06."], "E posso levar meu cachorro?", [56]),
            ([academia], "Quais são as regras da garagem?", [76]),
            ([academia, domingo], "E posso levar meu cachorro?", [56]),
            (["E posso levar meu cachorro?", academia], "E na piscina?", [26]),
            (["Posso ter um cachorro?", academia], "E aos sábados?", []),
        ):
            with self.subTest(anteriores=anteriores, pergunta=pergunta):
                retorno = trecho(pergunta, f"Art. {certos[0]}" if certos else "", "", tuple(anteriores))
                if certos:
                    self.assertEqual(numeros(retorno), certos)
                else:
                    self.assertNotIn("academia", retorno)

    def test_pedido_completa_a_area_que_o_morador_ja_citou(self) -> None:
        retorno = trecho("Posso levar meu cachorro?", "Art. 60", "Posso levar cachorro na academia?",
                         ("Qual é o horário da academia?",))
        self.assertEqual(numeros(retorno), [56])

    def test_troca_so_o_dia(self) -> None:
        domingo = "A que horas fecha a piscina no domingo?"
        for anteriores, pergunta, esperado in (
            ((domingo,), "E na terça?", SEGUNDA_A_SABADO),
            (("E na terça?", domingo), "E nos feriados?", DOMINGO_E_FERIADO),
            ((domingo,), "Entendi. E na terça?", SEGUNDA_A_SABADO),
            ((domingo,), "E durante a semana, que horas fecha?", SEGUNDA_A_SABADO),
            (("A que horas fecha a piscina na terça?",), "E se for feriado?", DOMINGO_E_FERIADO),
        ):
            with self.subTest(pergunta=pergunta):
                retorno = trecho(pergunta, "", "", anteriores)
                self.assertEqual(numeros(retorno), [22])
                self.assertEqual(
                    [i for i in (SEGUNDA_A_SABADO, DOMINGO_E_FERIADO) if i in retorno], [esperado]
                )


class TemaAntesDaPergunta(unittest.TestCase):
    """"E a piscina, até que horas funciona?" já diz tudo e não herda o assunto anterior."""

    OBRA = "Posso fazer obra no sábado?"
    CARRO = "Posso lavar o carro na garagem?"
    ENCOMENDA = "Quanto tempo a portaria guarda encomenda?"
    ACADEMIA = "Qual o horário da academia?"
    CACHORRO = "Posso levar meu cachorro na academia?"

    def conferir(self, casos: tuple) -> None:
        for anterior, pergunta, certos in casos:
            with self.subTest(anterior=anterior, pergunta=pergunta):
                citacao = ", ".join(f"Art. {n}" for n in certos) or "nenhum artigo"
                retorno = trecho(pergunta, citacao, pergunta, (anterior,))
                self.assertEqual(sorted(numeros(retorno)), certos)

    def test_pergunta_completa_nao_herda(self) -> None:
        self.conferir((
            (self.OBRA, "E a piscina, até que horas funciona no domingo?", [22]),
            (self.CARRO, "E a mudança, que horas posso fazer no sábado?", [62]),
            (self.ENCOMENDA, "E a obra, qual o horário permitido?", [70]),
            (self.ACADEMIA, "E cachorro, posso ter no apartamento?", [52]),
            (self.OBRA, "E na garagem, posso lavar o carro?", [79]),
            (self.OBRA, "E a piscina? Até que horas funciona no domingo?", [22]),
            (self.OBRA, "E a piscina e a academia, que horas fecham no domingo?", [22, 29]),
            (self.OBRA, "A piscina, até que horas funciona no domingo?", [22]),
            (self.OBRA, "E a piscina, no domingo, fecha que horas?", [22]),
            (self.OBRA, "E a piscina, abre no domingo?", [22]),
            (self.OBRA, "E a piscina, posso levar comida?", [26]),
            (self.OBRA, "E a piscina, criança pode ir sozinha?", [24]),
            (self.OBRA, "E a piscina, precisa de exame?", [23]),
            (self.ACADEMIA, "E na mudança, posso usar o elevador social?", [63]),
            (self.ACADEMIA, "E o cachorro, precisa de coleira?", [54]),
            (self.OBRA, "E a quadra, qual o horário?", []),
            (self.CARRO, "E quanto à mudança, que horas posso fazer no sábado?", [62]),
            (self.ENCOMENDA, "E no caso da obra, qual o horário permitido?", [70]),
            (self.OBRA, "Obrigado! E a piscina, até que horas funciona no domingo?", [22]),
            ("Qual o horário da mudança?", "E a multa por atraso, de quanto é?", [11]),
            ("Qual o horário da piscina?", "E mudança, dá para fazer no sábado?", [62]),
            ("Qual o horário do playground?", "E o cachorro, pode ir no elevador?", [55]),
        ))

    def test_area_anunciada_e_assunto_na_pergunta(self) -> None:
        self.conferir((
            (self.OBRA, "E a academia, posso levar meu cachorro?", [56]),
            (self.OBRA, "E a piscina, posso levar meu cachorro?", [26]),
            (self.OBRA, "E cachorro, posso levar na academia?", [56]),
        ))

    def test_mensagem_incompleta_continua_herdando(self) -> None:
        domingo = "Até que horas a piscina funciona aos domingos?"
        self.conferir((
            (self.ACADEMIA, "E posso levar meu cachorro?", [56]),
            (self.ACADEMIA, "E cachorro, pode?", [56]),
            (self.ACADEMIA, "Obrigado! E a piscina?", [22]),
            (self.ACADEMIA, "E a piscina, no domingo?", [22]),
            (self.ACADEMIA, "E a piscina, e a brinquedoteca?", [22, 33]),
            (domingo, "E a academia?", [29]),
            (self.CACHORRO, "E na piscina?", [26]),
            (self.CACHORRO, "E a piscina, pode?", [26]),
            (self.CACHORRO, "E a quadra, também não pode?", [56]),
            (self.CACHORRO, "E sobre a piscina?", [26]),
            (self.CACHORRO, "E no salão de festas?", [56]),
            ("Posso fazer mudança na sexta?", "E a piscina no sábado?", [22]),
        ))
        sabado = trecho("E aos sábados?", "nenhum artigo", "E aos sábados?", (domingo,))
        self.assertIn(SEGUNDA_A_SABADO, sabado)
        self.assertNotIn(DOMINGO_E_FERIADO, sabado)

    def test_a_area_anunciada_vale_so_para_a_propria_frase(self) -> None:
        pergunta = "Qual o horário da academia? E a piscina, posso levar comida?"
        retorno = trecho(pergunta, "Art. 29 e 26")
        self.assertEqual(sorted(numeros(retorno)), [26, 29])
        self.assertIn("consumir alimentos", retorno)
        for pergunta, certos in (
            ("A academia funciona aos domingos, e posso levar meu cachorro?", [29, 56]),
            ("A piscina exige exame, e que horas fecha?", [22, 23]),
        ):
            self.assertEqual(sorted(numeros(trecho(pergunta))), certos)

    def test_areas_diferentes_continuam_sendo_duas_perguntas(self) -> None:
        self.conferir((
            (self.CACHORRO, "E na quadra? E qual o horário da piscina?", [22, 56]),
            (self.CACHORRO, "E na piscina? Qual o horário da academia?", [26, 29]),
        ))

    def test_pares_de_assuntos_diferentes(self) -> None:
        """Cada pergunta depois de cada uma das outras, com o tema separado de seis formas."""
        perguntas = {
            22: ("a piscina", "até que horas funciona no domingo?"),
            29: ("a academia", "qual é o horário?"),
            62: ("a mudança", "que horas posso fazer no sábado?"),
            70: ("a obra", "que horas posso fazer na quarta?"),
            79: ("a garagem", "posso lavar o carro?"),
            54: ("o cachorro", "precisa de coleira?"),
            47: ("a portaria", "quanto tempo guarda encomenda?"),
            40: ("a churrasqueira", "posso usar carvão?"),
        }
        formas = ("E {}, {}", "E {}: {}", "E {}? {}", "{}, {}", "E sobre {}, {}", "E {} - {}")
        for (certo, (tema, resto)), (outro, antes) in product(perguntas.items(), repeat=2):
            if certo == outro:
                continue
            for forma in formas:
                pergunta = forma.format(tema, resto)
                with self.subTest(antes=antes, pergunta=pergunta):
                    retorno = trecho(pergunta, f"Art. {certo}", pergunta, ("Sobre {}, {}".format(*antes),))
                    self.assertEqual(numeros(retorno), [certo])


class SemTemaReconhecido(unittest.TestCase):
    def test_artigo_com_todas_as_palavras_vence_a_citacao_errada(self) -> None:
        pergunta = "Qual a multa por atraso no condomínio?"
        for indicacao in ("Art. 11", "Art. 88, Art. 89, Art. 90", "Art. 88", "Art. 88 e 11", "Art. 91"):
            with self.subTest(indicacao=indicacao):
                retorno = trecho(pergunta, indicacao)
                self.assertEqual(numeros(retorno), [11])
                self.assertIn("O atraso sujeita o condômino a multa, juros", retorno)
        self.assertEqual(numeros(trecho("Onde descarto óleo de cozinha?", "Art. 26")), [85])

    def test_reescrita_do_agente_nao_muda_o_assunto(self) -> None:
        """O agente principal reescreve a pergunta antes de chamar o especialista."""
        for pedido in (
            "multa por atraso",
            "Qual é o valor da multa por atraso no pagamento da taxa de condomínio?",
            "penalidade por atraso no condomínio",
            "multas e penalidades por atraso de pagamento",
            "infrações e penalidades: multa por atraso",
            "multa",
        ):
            for indicacao in ("Art. 11", "Art. 88, Art. 89, Art. 90"):
                with self.subTest(pedido=pedido, indicacao=indicacao):
                    retorno = trecho("Qual a multa por atraso no condomínio?", indicacao, pedido)
                    self.assertEqual(numeros(retorno), [11])

    def test_perguntas_sobre_penalidades(self) -> None:
        for pergunta, certo in (
            ("Quais são as penalidades?", 88),
            ("Como o síndico decide a penalidade de uma infração?", 89),
            ("Quem comete infração leva advertência?", 88),
        ):
            with self.subTest(pergunta=pergunta):
                self.assertIn(certo, numeros(trecho(pergunta, f"Art. {certo}")))

    def test_citacao_certa_nao_e_trocada(self) -> None:
        for pergunta, certo in (
            ("Como recorrer de uma multa?", 91),
            ("Posso recorrer da multa?", 91),
            ("Onde jogo fora um computador velho?", 87),  # o art. 18 tem "jogos" e "fora"
            ("Qual o valor da multa?", 88),
            ("Onde descarto pilhas?", 85),
            ("Posso pintar a parede do quarto?", 69),
        ):
            with self.subTest(pergunta=pergunta):
                self.assertEqual(numeros(trecho(pergunta, f"Art. {certo}")), [certo])


class NaConversa(CasoDoRegulamento):
    """Pela API, com o ADK e o SQLite reais; só a fala do modelo é simulada."""

    async def test_horario_da_academia_nunca_grava_a_regra_de_animais(self) -> None:
        for lidos, indicacao in product(
            ([5, 8], [8, 5]),
            ("Art. 29", "Art. 56", "Art. 29 e 56", "Art. 33", f"Das 6h às 23h. {REGRA_DE_ANIMAIS}."),
        ):
            with self.subTest(lidos=lidos, indicacao=indicacao):
                await self.asyncSetUp()
                retorno = await self.perguntar("Qual é o horário da academia?", lidos, indicacao)
                self.assertEqual(numeros(retorno), [29])
                self.assertIn(HORARIO_DA_ACADEMIA, retorno)
                gravado = await self.tudo_o_que_foi_gravado()
                self.assertIn(HORARIO_DA_ACADEMIA, gravado)
                for alheio in ("animais", "cães-guia", "Art. 56", "ainda que acompanhados"):
                    self.assertNotIn(alheio, gravado)

    async def test_animais_so_entram_quando_o_morador_pergunta(self) -> None:
        await self.perguntar("Qual é o horário da academia?", [5, 8], "Art. 29 e 56")
        self.assertNotIn("animais", await self.tudo_o_que_foi_gravado())
        retorno = await self.perguntar("E posso levar meu cachorro?", [5, 8], "Art. 29")
        self.assertEqual(numeros(retorno), [56])
        self.assertIn(CAES_GUIA, retorno)

    async def test_assunto_anterior_nao_entra_com_o_tema_antes_da_pergunta(self) -> None:
        await self.perguntar("Posso fazer obra no sábado?", [10], "Art. 70")
        antes = len(await self.eventos())
        retorno = await self.perguntar(
            "E a piscina, até que horas funciona no domingo?", [4], "Art. 22"
        )
        self.assertEqual(numeros(retorno), [22])
        self.assertNotIn("obra", str((await self.eventos())[antes:]))
        self.assertNotIn("comunicada previamente à administração", await self.tudo_o_que_foi_gravado())

    async def test_multa_por_atraso_com_citacao_errada(self) -> None:
        retorno = await self.perguntar(
            "Qual a multa por atraso no condomínio?", [13], "Art. 88, Art. 89, Art. 90"
        )
        self.assertEqual(numeros(retorno), [11])
        gravado = await self.tudo_o_que_foi_gravado()
        self.assertIn("O atraso sujeita", gravado)
        self.assertNotIn("dez cotas", gravado)

    async def test_os_dois_assuntos_na_mesma_mensagem(self) -> None:
        retorno = await self.perguntar(
            "Qual o horário da academia e posso entrar com meu cachorro?", [8, 5], "Art. 56"
        )
        for regra in (HORARIO_DA_ACADEMIA, REGRA_DE_ANIMAIS, CAES_GUIA):
            self.assertIn(regra, retorno)

    async def test_area_sem_horario_e_diferente_de_nada_encontrado(self) -> None:
        nao_informa = "não informa o horário de funcionamento destas áreas: "
        for pergunta, avisa, artigos in (
            ("Qual é o horário da churrasqueira?", "churrasqueira", []),
            ("Qual o horário do salão de festas?", "salão de festas", []),
            ("Qual o horário da academia e da quadra?", "quadra", [29]),
            ("Isso é permitido?", None, []),
            ("Posso fumar na piscina?", None, []),
        ):
            with self.subTest(pergunta=pergunta):
                await self.asyncSetUp()
                retorno = await self.perguntar(pergunta, [6], "Art. 56")
                self.assertEqual(numeros(retorno), artigos)
                if avisa:
                    self.assertTrue(retorno.endswith(f"{nao_informa}{avisa}."), retorno)
                else:
                    self.assertIn("Não afirme que o regulamento não trata", retorno)
                    self.assertNotIn(nao_informa, retorno)

    async def test_terca_e_domingo_chegam_com_os_dois_horarios(self) -> None:
        for dias in ("na terça e no domingo", "no domingo e na terça"):
            with self.subTest(dias=dias):
                await self.asyncSetUp()
                retorno = await self.perguntar(
                    f"A que horas fecha a piscina {dias}?", [8, 4], f"{ANIMAIS} (Art. 52)."
                )
                self.assertIn(SEGUNDA_A_SABADO, retorno)
                self.assertIn(DOMINGO_E_FERIADO, retorno)
                self.assertNotIn("animais", await self.tudo_o_que_foi_gravado())


del CasoDoRegulamento  # a base já roda em test_garantias; aqui só as classes deste arquivo
