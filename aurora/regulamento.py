"""Acesso ao regulamento por capítulo, para nunca carregar o texto inteiro."""

import re
import unicodedata
from functools import cache, lru_cache

from .config import PASTA_DADOS

# Palavras seguidas, iguais às do regulamento, a partir das quais uma frase é cópia.
COPIA_DE_OUTRO_CAPITULO = 8
COPIA_COM_VARIOS_CAPITULOS = 12  # deixa passar um horário citado ao pé da letra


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
def _capitulo_do_artigo() -> dict[int, int]:
    return {
        int(artigo): numero
        for numero, (_, texto) in capitulos().items()
        for artigo in re.findall(r"^\*\*Art\. (\d+)", texto, flags=re.MULTILINE)
    }


def capitulos_citados(texto: str) -> set[int]:
    """Capítulos dos artigos citados, em formas como "Art. 22" ou "artigos 22 e 26"."""
    listas = re.findall(
        r"\bart(?:s?\.|igos?)\s*(\d+\b(?:(?:\s*,\s*|\s+e\s+)\d+\b)*)", texto, flags=re.IGNORECASE
    )
    artigos = {int(numero) for lista in listas for numero in re.findall(r"\d+", lista)}
    return {_capitulo_do_artigo()[a] for a in artigos if a in _capitulo_do_artigo()}


@lru_cache(maxsize=256)  # os capítulos se repetem; as frases do modelo saem com o tempo
def _sequencias(texto: str, tamanho: int) -> frozenset[tuple[str, ...]]:
    """Todas as sequências de ``tamanho`` palavras do texto, sem acento nem pontuação."""
    sem_acento = unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode()
    palavras = re.findall(r"\w+", sem_acento)
    return frozenset(
        tuple(palavras[i : i + tamanho]) for i in range(len(palavras) - tamanho + 1)
    )


def sem_copias_alheias(resposta: str, ultimo_lido: int | None) -> str:
    """Tira da resposta as frases copiadas de capítulos de outro assunto.

    O capítulo da resposta é o do artigo que ela cita ou, sem citação, o último lido. Se ela
    cita vários, cópia longa não passa de nenhum deles. Reconhece cópia, não paráfrase.
    """
    donos = capitulos_citados(resposta) or ({ultimo_lido} if ultimo_lido else set())
    if len(donos) > 1:
        donos, tamanho = set(), COPIA_COM_VARIOS_CAPITULOS
    else:
        tamanho = COPIA_DE_OUTRO_CAPITULO
    permitidas, alheias = set(), set()
    for numero, (_, texto) in capitulos().items():
        (permitidas if numero in donos else alheias).update(_sequencias(texto, tamanho))
    alheias -= permitidas  # expressões de praxe se repetem entre capítulos

    # Divide em frases, sem quebrar em "Art. 22", e preserva os espaços originais.
    pedacos = re.split(r"((?<=[.!?;])(?<!art\.)(?<!arts\.)\s+|\n+)", resposta, flags=re.IGNORECASE)
    frases = zip(pedacos[::2], [*pedacos[1::2], ""])
    return "".join(f + s for f, s in frases if not _sequencias(f, tamanho) & alheias).strip()
