"""Consulta ao regulamento: capítulos, assunto da pergunta e trechos que respondem a ela.

O assunto é decidido aqui, pela pergunta do morador. O especialista só indica artigos: o texto que
chega à conversa é sempre copiado de ``dados/regulamento.md``, nunca da resposta dele.
"""

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from itertools import zip_longest

from .config import PASTA_DADOS

LIMITE_DO_TRECHO = 2500  # caracteres que podem voltar para a sessão

# Palavras de título que não identificam o capítulo.
TITULO_GENERICO = set(
    "disposicao geral final direito dever morador boa convivencia festa seguranca estimacao"
    " de do da dos das e".split()
)
# Como o morador fala -> como o regulamento escreve.
VOCABULARIO = {
    **dict.fromkeys(("cachorro", "cao", "cadela", "gato", "pet", "bicho"), "animal"),
    **dict.fromkeys(("barulho", "ruido", "barulhento"), "silencio"),
    **dict.fromkeys(("nadar", "mergulhar"), "piscina"),
    **dict.fromkeys(("carro", "moto", "vaga", "bicicleta", "estacionar"), "garagem"),
    **dict.fromkeys(("musculacao", "ginastica"), "academia"),
    **dict.fromkeys(("reciclar", "reciclavel"), "reciclagem"),
    **dict.fromkeys(("furar", "furadeira"), "obra"),
    **dict.fromkeys(("vender", "venda", "comercializar"), "comercial"),
}
PERIODO = set(
    "domingo sabado segunda terca quarta quinta sexta feriado semana noite manha tarde madrugada".split()
)
PEDE_HORARIO = set("hora horario abre abrem fecha fecham".split())
# Sozinhas, estas palavras não dizem de que assunto a mensagem trata: "E aos sábados, abre?".
SEM_ASSUNTO = PERIODO | PEDE_HORARIO | set(
    "ao dos das nos nas uma uns pelo pela para por com sem que qual quai quando quanto onde como"
    " ate mais entao tambem ainda mesmo posso pode podem podemo consigo tem ter ser sao esta fica"
    " permitido permitida proibido proibida obrigatorio regra condominio"
    " funciona funcionam usar usado usada utilizar hoje amanha fim dia isso".split()
)


def _palavras(texto: str) -> list[str]:
    """Palavras em minúsculas, sem acento, no singular e no vocabulário do regulamento."""
    texto = unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode()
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
        if palavra not in TITULO_GENERICO
    }


def temas(texto: str) -> dict[str, int]:
    """Palavras do texto que dão nome a um capítulo, com o número dele."""
    return {p: _capitulo_da_palavra()[p] for p in _palavras(texto) if p in _capitulo_da_palavra()}


def _so_continua(texto: str) -> bool:
    return all(p in SEM_ASSUNTO for p in _palavras(texto) if len(p) > 2)


def _assunto(pergunta: str, pedido: str, anteriores: Iterable[str]) -> tuple[dict[str, int], str]:
    """Temas que a resposta pode tratar e o texto que serve para procurar o artigo.

    Vale o que o morador escreveu. ``pedido`` é a mesma pergunta reescrita pelo agente principal:
    escolhe entre os temas do morador, quando ele fez mais de um pedido, ou completa uma mensagem
    sem tema. ``anteriores`` são as mensagens do morador, da mais recente para a mais antiga.
    """
    escritos, reescritos = temas(pergunta), temas(pedido)
    if escritos:
        comuns = {p: n for p, n in escritos.items() if n in reescritos.values()}
        return comuns or escritos, pergunta
    if _so_continua(pergunta):
        for anterior in anteriores:
            if not _so_continua(anterior):
                if temas(anterior):
                    sem_periodo = " ".join(p for p in _palavras(anterior) if p not in PERIODO)
                    return temas(anterior), f"{sem_periodo} {pergunta}"
                break
    return reescritos, f"{pergunta} {pedido}"


# --- Escolha do trecho --------------------------------------------------------


@cache
def _frequencias() -> dict[int, Counter[str]]:
    return {numero: Counter(_raizes(artigo.texto)) for numero, artigo in artigos().items()}


def _mais_proximo(capitulo: int, pergunta: str) -> Artigo:
    """O artigo do capítulo com mais palavras da pergunta; as raras pesam mais (BM25)."""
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

    return max((a for a in artigos().values() if a.capitulo == capitulo), key=pontos)


def _tem_palavra_em_comum(artigo: Artigo, pergunta: str) -> bool:
    """Se o artigo tem uma palavra de conteúdo da pergunta; período e termos de praxe não contam."""
    frequencias = _frequencias()
    comuns = set(_raizes(pergunta)) & set(frequencias[artigo.numero])
    comuns -= {"<horario>", *(p[:6] for p in PERIODO)}
    return any(sum(p in f for f in frequencias.values()) <= len(frequencias) / 8 for p in comuns)


def _recortar(artigo: Artigo, pergunta: str) -> str:
    """Texto do artigo; se a pergunta diz o período, só com os incisos daquele período."""
    paragrafos = artigo.texto.replace("**", "").split("\n\n")
    periodos = PERIODO & set(_palavras(pergunta))
    incisos = {p for p in paragrafos if re.match(r"[IVXL]+\. ", p)}
    do_periodo = {p for p in incisos if periodos & set(_palavras(p))}
    if do_periodo:
        paragrafos = [p for p in paragrafos if p not in incisos - do_periodo]
    return "\n".join(p.strip() for p in paragrafos)


def trecho_para(
    pergunta: str, indicacao: str, pedido: str = "", anteriores: Iterable[str] = ()
) -> str | None:
    """Artigos do regulamento que tratam da pergunta, ou ``None`` se o assunto não ficou claro.

    ``indicacao`` é a resposta do especialista, da qual só se aproveitam os artigos citados. Se a
    pergunta tem tema, o artigo mais próximo dela entra primeiro, mesmo sem indicação, e um indicado
    só vale se for do capítulo do tema ou se falar dele pelo nome. Sem tema reconhecido, valem os
    indicados que têm alguma palavra da pergunta, limitados ao capítulo do primeiro.
    """
    citados = artigos_citados(indicacao)
    tema, procura = _assunto(pergunta, pedido, anteriores)
    if tema:
        por_capitulo = [
            [_mais_proximo(n, procura), *(a for a in citados if a.capitulo == n)]
            for n in dict.fromkeys(tema.values())
        ]
        escolhidos = [a for rodada in zip_longest(*por_capitulo) for a in rodada if a]
        escolhidos += [a for a in citados if tema.keys() & set(_palavras(a.texto))]
    else:
        proximos = [a for a in citados if _tem_palavra_em_comum(a, procura)]
        escolhidos = [a for a in proximos if a.capitulo == proximos[0].capitulo]

    trechos: list[str] = []
    for artigo in dict.fromkeys(escolhidos):
        trecho = _recortar(artigo, procura)
        if sum(map(len, trechos)) + len(trecho) <= LIMITE_DO_TRECHO:
            trechos.append(trecho)
    return "\n\n".join(trechos) or None
