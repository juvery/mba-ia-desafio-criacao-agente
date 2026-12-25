"""Consulta ao regulamento: capítulos, assunto da pergunta e trechos que respondem a ela.

O assunto é decidido aqui, pela pergunta do morador. O especialista só indica artigos: o texto que
chega à conversa é sempre copiado de ``dados/regulamento.md``, nunca da resposta dele.

A mensagem é dividida em partes, cada uma com a área, o assunto, os dias e se pede horário. Um
artigo só entra se um mesmo parágrafo dele tratar do que a parte pergunta.
"""

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from functools import cache
from itertools import chain, zip_longest

from .config import PASTA_DADOS
from .dias import dias_citados

LIMITE_DO_TRECHO = 2500  # caracteres que podem voltar para a sessão

# Palavras de título que não identificam o capítulo.
TITULO_GENERICO = set(
    "disposicao geral final direito dever morador boa convivencia festa seguranca estimacao"
    " de do da dos das e".split()
)
TRANSVERSAL = {"infracao", "penalidade"}  # dão nome a um capítulo, mas servem a todos
# Como o morador fala -> como o regulamento escreve.
VOCABULARIO = {
    **dict.fromkeys(
        ("cachorro", "cao", "cadela", "gato", "pet", "bicho", "passaro", "coelho", "galinha"), "animal"
    ),
    **dict.fromkeys(("barulho", "ruido", "barulhento"), "silencio"),
    **dict.fromkeys(("nadar", "mergulhar"), "piscina"),
    **dict.fromkeys(("carro", "moto", "vaga", "bicicleta", "estacionar", "veiculo"), "garagem"),
    **dict.fromkeys(("musculacao", "ginastica"), "academia"),
    **dict.fromkeys(("reciclar", "reciclavel", "reciclagem", "coleta", "residuo"), "lixo"),
    **dict.fromkeys(("furar", "furadeira", "reforma", "reformar"), "obra"),
    **dict.fromkeys(("vender", "venda", "comercializar"), "comercial"),
    **dict.fromkeys(("comer", "comida", "lanche", "lanchar"), "alimento"),
    **dict.fromkeys(("crianca", "bebe", "filho"), "menor"),
    **dict.fromkeys(("alugar", "aluguel"), "locacao"),
    **dict.fromkeys(("avisar", "aviso", "informar"), "comunicar"),
    **dict.fromkeys(("embalar", "embrulhar", "embrulhado"), "embalagem"),
    **dict.fromkeys(("guardo", "guardar"), "guardada"),
    "musica": "som",
    "pintar": "pintura",
}
# Títulos de capítulo que são lugares; os outros, como "animal" e "obra", são assuntos.
LUGARES = set(
    "piscina academia brinquedoteca playground salao churrasqueira quadra garagem portaria".split()
)
NOME_DO_LUGAR = {"salao": "salão de festas"}
PERIODO = set(
    "domingo sabado segunda terca quarta quinta sexta feriado semana noite manha tarde madrugada".split()
)
PEDE_HORARIO = set("hora horario abre abrem fecha fecham".split())
# Pedem horário só quando a pergunta não traz outro assunto: "Quando a academia funciona?".
SUGERE_HORARIO = set(
    "funciona funcionam funcionamento aberta aberto abertura fechada fechado fechamento quando".split()
)
SUGERE_HORARIO_NO_TEXTO = re.compile(
    r"\b(?:que|quais|qual|quantos) dias?\b|\b\d{1,2} ?(?:h\b|h\d\d|horas?\b|:\d\d|da (?:manhã|tarde|noite))",
    re.IGNORECASE,
)
INTERVALO_DE_HORAS = re.compile(r"\b\d+h\b.*\b\d+h\b")
CORTESIA = set(
    "obrigado obrigada valeu entendi certo ola oi tudo bem bom boa favor perfeito legal beleza"
    " quero queria gostaria saber dizer me diz".split()
)
ANUNCIA = set("sobre caso relacao respeito quanto falando".split())  # "E quanto à mudança, ..."
# Sozinhas, estas palavras não dizem de que assunto a mensagem trata: "E aos sábados, abre?".
SEM_ASSUNTO = PERIODO | PEDE_HORARIO | SUGERE_HORARIO | CORTESIA | ANUNCIA | set(
    "ao dos das nos nas uma uns pelo pela para por com sem que qual quai quando quanto onde como"
    " ate mais entao tambem ainda mesmo posso pode podem podemo consigo tem ter ser sao esta fica"
    " permitido permitida proibido proibida obrigatorio regra condominio"
    " usar usado usada utilizar fazer hoje amanha agora durante entre fim dia isso feira meu minha"
    " quem ela ele dela dele treinar malhar tempo mas todo toda cada outro outra sempre muito nao valor custa".split()
)
# "E na academia?", "Pode cachorro?": só isto, além do tema, é uma pergunta que depende da anterior.
SO_LIGACAO = PERIODO | CORTESIA | ANUNCIA | set(
    "ao dos das nos nas uma uns pelo pela para com qual quai entao tambem ainda pode podem permitido"
    " permitida proibido proibida meu minha feira dia fim final hoje amanha durante for ela ele dela"
    " dele fazer mas nao".split()
)
# Começo de outra pergunta: "... e posso levar meu cachorro?".
ABRE_PERGUNTA = set(
    "posso pode podem podemo permitido permitida proibido proibida preciso precisa tem ter existe"
    " qual quai quanto quanta como quando onde regra".split()
)
# O morador fala de estar num lugar sem dizer o nome dele: "E posso levar meu cachorro?".
SUPOE_LUGAR = set(
    "entrar entra levar leva ir trazer frequentar ficar passear la ali nela nele nessa nesse nesta"
    " neste".split()
)


def _palavras(texto: str) -> list[str]:
    """Palavras em minúsculas, sem acento, no singular e no vocabulário do regulamento."""
    texto = unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode()
    texto = re.sub(r"\b(salao|saloes) de festas?\b", r"\1", texto)  # nome do lugar, não uma festa
    singular = (
        re.sub(r"(oes|aes|ais|eis|res|s)$", lambda fim: _SINGULAR[fim[0]], palavra)
        for palavra in re.findall(r"[a-z]{2,}", texto)
    )
    return [VOCABULARIO.get(palavra, palavra) for palavra in singular]


_SINGULAR = {"oes": "ao", "aes": "ao", "ais": "al", "eis": "el", "res": "r", "s": ""}


def _raizes(texto: str) -> list[str]:
    """Começo das palavras de conteúdo, para aproximar "reformar" de "reforma".

    Horários, como "das 8h às 22h", e perguntas por eles viram a mesma marca.
    """
    palavras = _palavras(texto)
    raizes = [p[:6] for p in palavras if len(p) > 2 and (p in PERIODO or p not in SEM_ASSUNTO)]
    if re.search(r"\d+h\b", texto) or PEDE_HORARIO & set(palavras):
        raizes.append("<horario>")
    return raizes


# --- Divisão do texto ---------------------------------------------------------


@dataclass(frozen=True)
class Artigo:
    numero: int
    capitulo: int
    texto: str


@cache
def capitulos() -> dict[int, tuple[str, str]]:
    """Capítulos numerados a partir de 1, cada um com título e texto."""
    texto = (PASTA_DADOS / "regulamento.md").read_text(encoding="utf-8")
    partes = re.split(r"^## ", texto, flags=re.MULTILINE)[1:]
    return {
        numero: (parte.splitlines()[0].strip(), parte.strip())
        for numero, parte in enumerate(partes, start=1)
    }


def indice() -> str:
    """Só os títulos: o que basta para escolher o capítulo."""
    return "\n".join(f"{numero}. {titulo}" for numero, (titulo, _) in capitulos().items())


@cache
def artigos() -> dict[int, Artigo]:
    return {
        numero: Artigo(numero, capitulo, texto.strip())
        for capitulo, (_, conteudo) in capitulos().items()
        for texto in re.split(r"^(?=\*\*Art\. \d)", conteudo, flags=re.MULTILINE)[1:]
        for numero in [int(re.match(r"\*\*Art\. (\d+)", texto)[1])]
    }


def artigos_citados(texto: str) -> list[Artigo]:
    """Artigos existentes citados em formas como "Art. 22" ou "artigos 22 e 26"."""
    listas = re.findall(
        r"\bart(?:s?\.|igos?)\s*(\d+\b(?:(?:\s*,\s*|\s+e\s+)\d+\b)*)", texto, flags=re.IGNORECASE
    )
    numeros = dict.fromkeys(int(n) for lista in listas for n in re.findall(r"\d+", lista))
    return [artigos()[n] for n in numeros if n in artigos()]


# --- Assunto da pergunta ------------------------------------------------------


@cache
def _capitulo_da_palavra() -> dict[str, int]:
    return {
        palavra: numero
        for numero, (titulo, _) in capitulos().items()
        for palavra in _palavras(titulo.split(":", 1)[1])
        if palavra not in TITULO_GENERICO | TRANSVERSAL
    }


def temas(texto: str) -> dict[str, int]:
    """Palavras do texto que dão nome a um capítulo, com o número dele."""
    return {p: _capitulo_da_palavra()[p] for p in _palavras(texto) if p in _capitulo_da_palavra()}


@dataclass(frozen=True)
class Parte:
    """Uma das perguntas da mensagem. ``dias`` é ``None`` se algum dia ficou sem identificar."""

    texto: str
    lugares: frozenset[str] = frozenset()
    assuntos: frozenset[str] = frozenset()
    pede_horario: bool = False
    dias: frozenset[str] | None = frozenset()
    interrogativa: bool = False

    @property
    def temas(self) -> frozenset[str]:
        return self.lugares | self.assuntos


def _so_tem(texto: str, palavras: set[str]) -> bool:
    return all(p in palavras for p in _palavras(texto) if len(p) > 2)


def _so_anuncia(texto: str) -> bool:
    """Se o texto só diz o tema da pergunta que vem depois, como "E a piscina" ou "Quanto à obra"."""
    ligacao = SO_LIGACAO - (ABRE_PERGUNTA - ANUNCIA)
    return bool(temas(texto)) and _so_tem(texto, ligacao | temas(texto).keys())


def _e_topico(anuncio: str, ligacao: str, pergunta: str) -> bool:
    """Se o texto antes da vírgula é o tópico da pergunta: "E a multa por atraso, de quanto é?".

    Com "e" no meio são duas perguntas: "A academia aceita cachorro, e que horas abre?".
    """
    com_e = ligacao.strip().lower() == "e" or re.match(r"e\b", pergunta, re.IGNORECASE)
    return bool(anuncio) and not com_e and not SUGERE_HORARIO & set(_palavras(anuncio))


def _cabe_no_anuncio(anuncio: str, pergunta: str) -> bool:
    """A pergunta pode completar o anúncio com o que falta nele, mas não trocar a área ou o assunto."""
    anunciados, novos = temas(anuncio).keys(), temas(pergunta).keys() - temas(anuncio).keys()
    return not (anunciados & LUGARES and novos & LUGARES) and not (
        anunciados - LUGARES and novos - LUGARES
    )


def _abre_pergunta(pedaco: str) -> bool:
    return bool((ABRE_PERGUNTA | PEDE_HORARIO) & set(_palavras(pedaco)))


def _separar(mensagem: str) -> list[tuple[str, bool]]:
    """As perguntas da mensagem e se cada uma está numa frase com "?".

    "Terça e domingo" e "piscina e academia" continuam juntos; "o horário e posso levar cachorro"
    vira duas. "E a piscina, até que horas funciona?" é uma só: o tema anunciado fica com a pergunta.
    """
    perguntas: list[tuple[str, bool]] = []
    for frase in re.split(r"(?<=[?!.;])\s+", mensagem):
        pedacos = re.split(r"(\s*,\s*|\s+e\s+)", frase, flags=re.IGNORECASE)
        ligados = list(zip(["", *pedacos[1::2]], pedacos[::2], strict=True))
        # O anúncio no começo da frase, seguido da pergunta dele, não se junta à frase anterior.
        pergunta = next((n for n, (_, p) in enumerate(ligados) if _abre_pergunta(p)), 0)
        anuncio = "".join(ligacao + p for ligacao, p in ligados[:pergunta])
        tem_anuncio = _cabe_no_anuncio(anuncio, ligados[pergunta][1]) and (
            _so_anuncia(anuncio) or _e_topico(anuncio, *ligados[pergunta])
        )
        if tem_anuncio:
            ligados = [("", anuncio + "".join(ligados[pergunta])), *ligados[pergunta + 1 :]]
        for n, (ligacao, pedaco) in enumerate(ligados):
            palavras = set(_palavras(pedaco))
            ultima = perguntas[-1][0] if perguntas else ""
            hora = bool(PEDE_HORARIO & palavras)
            ja_pede = bool(PEDE_HORARIO & set(_palavras(ultima)))
            outra = bool(ABRE_PERGUNTA & palavras) or (hora and (bool(temas(pedaco)) or not ja_pede))
            if _so_anuncia(ultima):  # "E a piscina? Até que horas funciona?"
                falta = _cabe_no_anuncio(ultima, pedaco)
            else:
                falta = not temas(ultima) and (
                    _so_tem(ultima, SEM_ASSUNTO) or dias_citados(ultima) != frozenset()
                )
            comeca = outra or (tem_anuncio and n == 0)
            if perguntas and (falta or not comeca):
                perguntas[-1] = (f"{ultima}{ligacao or ' '}{pedaco}", "?" in frase)
            else:
                perguntas.append((pedaco, "?" in frase))
    return perguntas


def _completar(parte: Parte, antes: list[Parte], segue_a_anterior: bool) -> list[Parte]:
    """Traz da conversa só o que falta para entender a pergunta."""
    if not antes:
        return [parte]
    so_ligacao = _so_tem(parte.texto, SO_LIGACAO | PEDE_HORARIO | parte.temas)
    if so_ligacao or (not parte.temas and _so_tem(parte.texto, SEM_ASSUNTO)):
        if parte.pede_horario and parte.temas:
            return [parte]  # "Qual o horário da academia?" já diz tudo
        if parte.assuntos:
            bases = antes[-1:]
        elif parte.lugares:  # "E na piscina?" repete tudo o que foi perguntado
            bases = antes
        else:  # "E aos sábados?"
            bases = [p for p in antes if p.pede_horario] or antes[-1:]
        return [_herdar(parte, base) for base in bases]
    supoe_lugar = SUPOE_LUGAR & set(_palavras(parte.texto)) and not _diz_lugar(parte.texto)
    if segue_a_anterior and not parte.lugares and supoe_lugar:
        for base in reversed(antes):
            if base.lugares:
                return [replace(parte, lugares=base.lugares)]
    return [parte]


def _diz_lugar(texto: str) -> bool:
    """Se o texto já diz onde, mesmo fora do vocabulário: "no elevador", "na sacada"."""
    return any(
        palavra not in SEM_ASSUNTO | SUPOE_LUGAR
        for trecho in re.findall(r"\b(?:n[oa]s?|pel[oa]s?|aos?)\s+(\w+)", texto.lower())
        for palavra in _palavras(trecho)
    )


def _herdar(parte: Parte, base: Parte) -> Parte:
    """A pergunta ``base`` com o que ``parte`` trocou nela."""
    if parte.assuntos and not any(_que_tratam(parte.assuntos | {lugar}) for lugar in base.lugares):
        base = replace(base, lugares=frozenset())  # "E mudança?" não é sobre a piscina de antes
    if parte.lugares and not any(_que_tratam(base.assuntos | {lugar}) for lugar in parte.lugares):
        base = replace(base, assuntos=frozenset())  # nem "E a piscina no sábado?" sobre a mudança
    assuntos, horario = parte.assuntos or base.assuntos, parte.pede_horario or base.pede_horario
    if parte.pede_horario and base.lugares:  # "... e qual o horário?" é o do lugar
        assuntos = parte.assuntos
    elif parte.assuntos and base.lugares:  # "E cachorro?" já não é sobre o horário
        horario = False
    return replace(
        parte,
        texto=f"{base.texto} {parte.texto}",
        lugares=parte.lugares or base.lugares,
        assuntos=assuntos,
        pede_horario=horario,
        dias=base.dias if parte.dias == frozenset() else parte.dias,
    )


def _partes(mensagem: str, conversa: list[Parte], pedido: str = "") -> list[Parte]:
    """As perguntas da mensagem, completadas pelas anteriores dela mesma ou da conversa."""
    partes: list[Parte] = []
    for texto, interrogativa in _separar(mensagem):
        proprios = temas(texto)
        parte = Parte(
            texto=texto,
            lugares=frozenset(proprios.keys() & LUGARES),
            assuntos=frozenset(proprios.keys() - LUGARES),
            pede_horario=bool(PEDE_HORARIO & set(_palavras(texto))),
            dias=dias_citados(texto),
            interrogativa=interrogativa,
        )
        nesta = [p for p in partes if p.temas]
        antes = nesta or conversa
        # Outra mensagem só continua a anterior se começar por "e" ou se o agente principal tiver
        # completado o pedido com uma área que o morador já tinha citado.
        citadas = {lugar for p in antes for lugar in p.lugares}
        segue = bool(
            nesta
            or re.search(r"(?:^|[.!?;,])\s*(?:mas )?e\b", mensagem, re.IGNORECASE)
            or citadas & temas(pedido).keys()
        )
        partes += _completar(parte, antes, segue)
    return partes


def _perguntas(mensagem: str, pedido: str, anteriores: Iterable[str]) -> list[Parte]:
    """O que o morador quer saber, com o tema de cada parte sempre que ele puder ser reconhecido.

    ``pedido`` é a mensagem reescrita pelo agente principal: só completa uma mensagem sem tema ou
    descarta um pedido de outro tipo, como uma reserva, que nunca é uma frase com "?".
    """
    conversa: list[Parte] = []
    for anterior in reversed(list(anteriores)):
        conversa = [p for p in _partes(anterior, conversa) if p.temas]
    partes = _partes(mensagem, conversa, pedido)
    if not any(p.temas for p in partes):
        do_pedido = [
            replace(p, texto=f"{mensagem} {p.texto}", dias=dias_citados(f"{mensagem} {p.texto}"))
            for p in _partes(pedido, [])
        ]
        if not any(p.temas for p in do_pedido) and any(
            _tem_palavra_em_comum(a, mensagem) for a in artigos().values()
        ):
            return partes  # as palavras do morador bastam; as da reescrita poderiam mudar o assunto
        return do_pedido or partes
    if pedidos := temas(pedido).keys():
        partes = [p for p in partes if p.interrogativa or p.temas & pedidos] or partes
    # Sem tema, só fica o que for mesmo uma pergunta: "Sou novo aqui" não é.
    return [p for p in partes if p.temas or ABRE_PERGUNTA & set(_palavras(p.texto))]


# --- Escolha do trecho --------------------------------------------------------


@cache
def _frequencias() -> dict[int, Counter[str]]:
    return {numero: Counter(_raizes(artigo.texto)) for numero, artigo in artigos().items()}


def _mais_proximo(candidatos: list[Artigo], pergunta: str) -> Artigo:
    """O artigo com mais palavras da pergunta; as raras pesam mais (BM25)."""
    frequencias = _frequencias()
    media = sum(f.total() for f in frequencias.values()) / len(frequencias)
    procuradas = set(_raizes(pergunta))

    def pontos(artigo: Artigo) -> float:
        no_artigo = frequencias[artigo.numero]
        ajuste = 1.2 * (0.25 + 0.75 * no_artigo.total() / media)
        return sum(
            math.log(1 + len(frequencias) / sum(p in f for f in frequencias.values()))
            * no_artigo[p] * 2.2 / (no_artigo[p] + ajuste)
            for p in procuradas
            if no_artigo[p]
        )

    return max(candidatos, key=pontos)


@cache
def _sem_valor() -> set[str]:
    """Raízes que não ligam um artigo à pergunta: tema, período, termos de praxe e "levar"."""
    palavras = PERIODO | TITULO_GENERICO | SUPOE_LUGAR | _capitulo_da_palavra().keys()
    return {"<horario>", *(p[:6] for p in palavras)}


def _em_comum(texto: str, pergunta: str, entre: Iterable[Artigo], parte: float) -> set[str]:
    """Palavras próprias da pergunta que estão no texto e em até ``parte`` dos artigos ``entre``."""
    frequencias = [_frequencias()[artigo.numero] for artigo in entre]
    comuns = set(_raizes(pergunta)) & set(_raizes(texto)) - _sem_valor()
    return {p for p in comuns if sum(p in f for f in frequencias) <= len(frequencias) * parte}


def _citados_pertinentes(citados: list[Artigo], pergunta: str) -> list[Artigo]:
    """Citados com alguma palavra própria da pergunta, quando nada mais liga um capítulo a ela.

    Um citado sai se outro artigo tiver todas as palavras que ele tem e mais alguma: para "multa por
    atraso", o que fala de multa e atraso vence os que só falam de multa. Se cada um tiver palavras
    diferentes, vale a escolha do especialista.
    """
    palavras = {a: _em_comum(a.texto, pergunta, artigos().values(), 1 / 8) for a in artigos().values()}
    escolhidos: list[Artigo] = []
    for citado in citados:
        if palavras[citado]:
            melhores = [a for a in palavras if palavras[a] > palavras[citado]]
            escolhidos.append(_mais_proximo(melhores, pergunta) if melhores else citado)
    return list(dict.fromkeys(escolhidos))


def _proprias(texto: str, pergunta: str) -> set[str]:
    return _em_comum(texto, pergunta, artigos().values(), 1 / 4)


def _tem_palavra_em_comum(artigo: Artigo, pergunta: str) -> bool:
    """Para um artigo de qualquer capítulo: a palavra precisa ser rara no regulamento."""
    return bool(_em_comum(artigo.texto, pergunta, artigos().values(), 1 / 8))


def _tem_palavra_no_capitulo(artigo: Artigo, pergunta: str, alvo: frozenset[str]) -> bool:
    """Para um artigo do capítulo do tema: basta a palavra não estar na maioria dos artigos dele."""
    texto = "\n".join(_sobre(artigo, *alvo)) if len(alvo) == 1 else artigo.texto
    irmaos = [a for a in artigos().values() if a.capitulo == artigo.capitulo]
    return bool(_em_comum(texto, pergunta, irmaos, 1 / 2))


def _tem_outro_assunto(parte: Parte) -> bool:
    """Se a pergunta diz algo além do tema, do horário e das palavras de praxe."""
    return not _so_tem(parte.texto, SEM_ASSUNTO | parte.temas)


@cache
def _paragrafos(numero: int) -> list[tuple[str, frozenset[str]]]:
    """Parágrafos do artigo com os temas de cada um; um inciso vale junto com o caput."""
    paragrafos = [p.strip() for p in artigos()[numero].texto.replace("**", "").split("\n\n")]
    return [
        (p, frozenset(temas(f"{paragrafos[0]} {p}" if _e_inciso(p) else p))) for p in paragrafos
    ]


def _e_inciso(paragrafo: str) -> bool:
    return bool(re.match(r"[IVXL]+\. ", paragrafo))


def _que_tratam(alvo: frozenset[str]) -> list[Artigo]:
    """Artigos em que um mesmo parágrafo fala de tudo o que está em ``alvo``."""
    return [
        artigo
        for artigo in artigos().values()
        if any(alvo <= tratados for _, tratados in _paragrafos(artigo.numero))
    ]


def _que_dao_horario(alvo: frozenset[str]) -> list[Artigo]:
    """Artigos do capítulo do tema com o ``alvo`` e um intervalo de horas no mesmo parágrafo."""
    proprios = {_capitulo_da_palavra()[tema] for tema in alvo}
    return [
        artigo
        for artigo in artigos().values()
        if artigo.capitulo in proprios
        and any(
            alvo <= tratados and INTERVALO_DE_HORAS.search(texto)
            for texto, tratados in _paragrafos(artigo.numero)
        )
    ]


def _sobre(artigo: Artigo, tema: str) -> list[str]:
    """Parágrafos do artigo que servem ao tema: os que tratam só de outra área não servem.

    O art. 35 proíbe adolescentes no playground e, em outro parágrafo, cita a academia.
    """
    if tema not in LUGARES:
        return [p for p, _ in _paragrafos(artigo.numero)]
    return [p for p, tratados in _paragrafos(artigo.numero) if tema in tratados or not tratados & LUGARES]


def _do_capitulo(tema: str) -> list[Artigo]:
    """Artigos do capítulo do tema, sem os que tratam só de outra área do mesmo capítulo."""
    capitulo = _capitulo_da_palavra()[tema]
    return [a for a in artigos().values() if a.capitulo == capitulo and _sobre(a, tema)]


Escolha = tuple[Artigo, frozenset[str]]  # o artigo e os temas que o justificam


def _horarios(parte: Parte) -> tuple[list[Escolha], frozenset[str]]:
    """Artigos que informam o horário do que foi perguntado e os temas que ficaram sem."""
    if juntos := _que_dao_horario(parte.temas):
        return [(a, parte.temas) for a in juntos], frozenset()
    achados = {t: _que_dao_horario(frozenset({t})) for t in sorted(parte.temas)}
    escolhas = [(a, frozenset({t})) for t, lista in achados.items() for a in lista]
    return escolhas, frozenset(t for t, lista in achados.items() if not lista)


def _regras(parte: Parte, citados: list[Artigo], arriscar: bool = True) -> list[Escolha]:
    """Artigos sobre a área e o assunto juntos: o mais próximo da pergunta e os citados válidos.

    Se algum artigo do capítulo tiver uma palavra própria da pergunta, como "exame", só valem os que
    têm. Se nenhum tiver, vale a escolha do especialista: a regra pode usar outras palavras. Se a
    pergunta for só o tema ("Posso ter um cachorro?"), entra também o artigo que abre o capítulo, a
    não ser que ``arriscar`` seja falso.
    """
    outro_assunto = _tem_outro_assunto(parte)
    if len(parte.temas) > 1 and _que_tratam(parte.temas):
        alvos = [parte.temas]
    elif parte.lugares and parte.assuntos:
        alvos = [parte.assuntos | {lugar} for lugar in sorted(parte.lugares)]
        # Nenhum artigo trata do assunto naquele lugar: vale a regra geral do assunto.
        alvos = [a for a in alvos if _que_tratam(a)] or [frozenset({t}) for t in sorted(parte.assuntos)]
    else:
        alvos = [frozenset({t}) for t in sorted(parte.temas)]

    escolhas: list[Escolha] = []
    for alvo in alvos:
        candidatos = _que_tratam(alvo) if len(alvo) > 1 else _do_capitulo(*alvo)
        com_palavra = [a for a in candidatos if _tem_palavra_no_capitulo(a, parte.texto, alvo)]
        if len(alvo) == 1:
            candidatos = com_palavra or candidatos
        validos = [a for a in citados if a in candidatos]
        if len(alvo) > 1 or com_palavra:
            validos.insert(0, _mais_proximo(candidatos, parte.texto))
        elif not outro_assunto and arriscar:
            validos.insert(0, candidatos[0])
        elif not validos:
            # A regra pode estar em outro capítulo: "Posso jogar lixo pela janela?".
            validos = _citados_pertinentes(citados, parte.texto)
        escolhas += [(a, alvo) for a in validos]
    return escolhas


def _escolher(parte: Parte, citados: list[Artigo]) -> list[Escolha]:
    if not parte.temas:
        # Assunto fora do vocabulário: só um artigo citado que tenha alguma palavra da pergunta.
        proximos = _citados_pertinentes(citados, parte.texto)
        return [(a, frozenset()) for a in proximos if a.capitulo == proximos[0].capitulo]
    if parte.pede_horario:
        escolhas, sem_horario = _horarios(parte)
        assuntos = parte.assuntos & sem_horario
        if parte.lugares and assuntos:  # "o horário da academia, pode cachorro?"
            return escolhas + _regras(replace(parte, assuntos=assuntos), citados)
        if sem_horario and _tem_outro_assunto(parte):  # "Até que horas posso dar festa no salão?"
            resto = replace(parte, lugares=parte.lugares & sem_horario, assuntos=assuntos)
            return escolhas + _regras(resto, citados, arriscar=False)
        return escolhas
    regras = _regras(parte, citados)
    sugere = (
        parte.dias != frozenset()
        or bool(SUGERE_HORARIO & set(_palavras(parte.texto)))
        or bool(SUGERE_HORARIO_NO_TEXTO.search(parte.texto))
    )
    if sugere and not any(_tem_palavra_no_capitulo(a, parte.texto, t) for a, t in regras):
        # "Posso fazer obra no sábado?" pergunta pelo horário sem usar a palavra.
        if horarios := _que_dao_horario(parte.temas):
            outros = [e for e in regras if e[0] in citados] if _tem_outro_assunto(parte) else []
            return [(a, parte.temas) for a in horarios] + outros
    return regras


def _recortar(artigo: Artigo, parte: Parte, alvo: frozenset[str]) -> set[str]:
    """Parágrafos do artigo, só com os incisos que respondem à pergunta.

    São os dos dias pedidos, os que juntam a área e o assunto ou os que têm uma palavra própria da
    pergunta. Na dúvida, ou se os incisos escolhidos não cobrirem todos os dias, ficam todos.
    """
    dias = parte.dias
    paragrafos = _paragrafos(artigo.numero)
    servem = _sobre(artigo, *alvo) if len(alvo) == 1 else [p for p, _ in paragrafos]
    incisos = [p for p in servem if _e_inciso(p)]
    por_dia = {p: dias_citados(p) or frozenset() for p in incisos}
    manter = incisos
    if dias and all(por_dia.values()):
        do_dia = [p for p in incisos if por_dia[p] & dias]
        if dias <= frozenset().union(*(por_dia[p] for p in do_dia)):
            manter = do_dia
    elif len(alvo) > 1 and not alvo <= paragrafos[0][1]:
        manter = [p for p, tratados in paragrafos if _e_inciso(p) and alvo <= tratados] or incisos
    elif not any(por_dia.values()) and not _proprias(paragrafos[0][0], parte.texto):
        manter = [p for p in incisos if _proprias(p, parte.texto)] or incisos
    return {p for p, _ in paragrafos if not _e_inciso(p) or p in manter}


def trecho_para(
    pergunta: str, indicacao: str, pedido: str = "", anteriores: Iterable[str] = ()
) -> str | None:
    """Artigos do regulamento que respondem à pergunta, ou ``None`` se nenhum responder.

    ``indicacao`` é a resposta do especialista, da qual só se aproveitam os artigos citados.
    ``anteriores`` são as mensagens do morador, da mais recente para a mais antiga.

    Numa pergunta de horário, as citações não contam: entra o artigo em que a área e um intervalo de
    horas estão no mesmo parágrafo. Nas outras, um citado precisa tratar da área e do assunto.
    """
    citados = artigos_citados(indicacao)
    por_parte = [
        [(artigo, parte, alvo) for artigo, alvo in _escolher(parte, citados)]
        for parte in _perguntas(pergunta, pedido, anteriores)
    ]
    # Duas partes podem pedir incisos diferentes do mesmo artigo: vai a soma deles.
    manter: dict[Artigo, set[str]] = {}
    for artigo, parte, alvo in filter(None, chain(*zip_longest(*por_parte))):
        manter.setdefault(artigo, set()).update(_recortar(artigo, parte, alvo))

    trechos: list[str] = []
    for artigo, paragrafos in manter.items():
        trecho = "\n".join(p for p, _ in _paragrafos(artigo.numero) if p in paragrafos)
        if sum(map(len, trechos)) + len(trecho) <= LIMITE_DO_TRECHO:
            trechos.append(trecho)
    return "\n\n".join(trechos) or None


def areas_sem_horario(pergunta: str, pedido: str = "", anteriores: Iterable[str] = ()) -> list[str]:
    """Áreas cujo horário o morador pediu e que o regulamento não informa."""
    return sorted(
        {
            NOME_DO_LUGAR.get(tema, tema)
            for parte in _perguntas(pergunta, pedido, anteriores)
            if parte.pede_horario and not parte.assuntos and not _tem_outro_assunto(parte)
            for tema in _horarios(parte)[1]
        }
    )
