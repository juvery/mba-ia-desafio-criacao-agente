"""Dias da semana e feriados citados num texto, seja a pergunta do morador ou uma regra."""

import re
import unicodedata

SEMANA = ("segunda", "terca", "quarta", "quinta", "sexta", "sabado", "domingo")
FERIADO = "feriado"
TODOS = frozenset((*SEMANA, FERIADO))

# "Segunda via" e "segunda vez" não são dias.
_DIA = rf"\b({'|'.join(SEMANA)})s?\b(?! (?:via|vez|vaga|multa|cota|unidade)\b)(?:[ -]feiras?\b)?"
_INTERVALO = re.compile(rf"{_DIA} (?:a|ate|ate a|ate o|ao) {_DIA}|\bentre (?:a |o )?{_DIA} e (?:a |o )?{_DIA}")
_FERIADO = r"\bferiados?\b"
_SER = r"(?:eh|que e|for|seja|sera|sendo|cair|cai|caia|caindo)"
# O mesmo dia: "terça, que é feriado", "terça de feriado", "feriado que cai na terça".
_DIA_FERIADO = re.compile(
    rf"{_DIA},? (?:(?:que|se|mas|quando) )*{_SER} (?:\w+ ){{0,2}}?{_FERIADO}"
    rf"|{_DIA} (?:de |em |no )?{_FERIADO}"
    rf"|{_FERIADO},? (?:que )?(?:{_SER} )?(?:de|da|do|na|no|em|numa|num) {_DIA}"
)
_NAO_E_FERIADO = re.compile(rf"\bnao {_SER} (?:\w+ ){{0,2}}?{_FERIADO}")
_EXPRESSOES = (
    (re.compile(r"\btodos os dias(?: da semana)?\b|\btodo dia\b|\bdiariamente\b"), TODOS),
    (re.compile(r"\b(?:fim|fins|final|finais) de semana\b"), frozenset(SEMANA[5:])),
    (
        re.compile(r"\bdias? (?:util|uteis|de semana)\b|\b(?:durante a|meio de|meio da) semana\b"),
        frozenset(SEMANA[:5]),
    ),
)
# Dia que o texto não diz qual é, ou lista com exceção: melhor não concluir nada.
_INCERTO = re.compile(
    r"\b(?:hoje|ontem|amanha|exceto|menos|seg|qua|qui|sex|sab|dom)\b|\bdia \d|\d[/-]\d|\d ?a feira"
)


def dias_citados(texto: str) -> frozenset[str] | None:
    """Os dias do texto, com os intervalos abertos; ``None`` se algum ficou sem identificar.

    Se o texto diz que o dia é feriado, vale só ``feriado``, que tem regra própria.
    """
    texto = unicodedata.normalize("NFC", texto.lower())
    texto = re.sub(r"\bé\b", "eh", texto)  # sem o acento, viraria o "e" de "terça e feriado"
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    texto = re.sub(r"\s+", " ", texto)
    if _INCERTO.search(texto):
        return None
    achados: set[str] = set()

    def trocar(padrao: re.Pattern[str], dias) -> None:
        """Anota os dias de cada trecho e o retira, para não ser lido de novo."""
        nonlocal texto

        def anotar(trecho: re.Match[str]) -> str:
            achados.update(dias(trecho))
            return " ; "

        texto = padrao.sub(anotar, texto)

    trocar(_NAO_E_FERIADO, lambda _: ())
    trocar(_INTERVALO, lambda t: _de_ate(*filter(None, t.groups())))
    trocar(_DIA_FERIADO, lambda _: (FERIADO,))
    for padrao, dias in _EXPRESSOES:
        trocar(padrao, lambda _, dias=dias: dias)
    trocar(re.compile(_DIA), lambda t: (t[1],))
    trocar(re.compile(_FERIADO), lambda _: (FERIADO,))
    return frozenset(achados)


def _de_ate(inicio: str, fim: str) -> list[str]:
    """Os dias do intervalo, com as duas pontas; "de sexta a segunda" passa pelo domingo."""
    primeiro = SEMANA.index(inicio)
    quantos = (SEMANA.index(fim) - primeiro) % 7 + 1
    return [SEMANA[(primeiro + n) % 7] for n in range(quantos)]
