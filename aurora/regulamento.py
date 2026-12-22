"""Acesso ao regulamento por capítulo, para nunca carregar o texto inteiro."""

import re
from functools import cache

from .config import PASTA_DADOS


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
