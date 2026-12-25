# Assistente virtual do Residencial Aurora

API em Python com Google ADK. Pelo chat, o morador reserva áreas comuns, cancela as próprias
reservas, autoriza visitantes e tira dúvidas sobre o regulamento. O modelo decide o caminho da
conversa; o que é permitido está no código e no banco.

## Arquitetura

```
morador ─► API (aurora/api.py)
             ├─ mensagens ────► assistente_aurora ──transferência──► especialista_reservas ──► tools ─┐
             │                          │         └─transferência──► especialista_visitantes ► tools ─┤
             │                          └──AgentTool──► especialista_regulamento ──► ler_capitulo     │
             ├─ confirmações ─► especialista que pediu a confirmação ──► a mesma tool ────────────────┤
             └─ verificação ──────────────────────────────────────────────► var/condominio.db ◄───────┘
```

| Agente | Responsabilidade | Como é acionado | Por quê |
|---|---|---|---|
| `assistente_aurora` (principal) | Entende o pedido e encaminha. Não tem tool que leia ou grave dados. | Recebe toda mensagem nova. | Um único ponto de triagem: a conversa nunca fica presa num especialista. |
| `especialista_reservas` | Reserva, cancela, lista e consulta disponibilidade. | Transferência (`sub_agents`). | Precisa da conversa, para completar uma data que faltava, e de pausar a execução na sessão do morador, para a confirmação. |
| `especialista_visitantes` | Autoriza e lista visitantes. | Transferência (`sub_agents`). | O mesmo motivo; separado de reservas para ter só as tools de que precisa. |
| `especialista_regulamento` | Localiza os artigos que respondem à dúvida, lendo um capítulo por vez. | `AgentTool`. | Roda numa sessão própria e descartável: nada do que ele lê ou escreve entra na sessão do morador. |

Os agentes estão em [`aurora/agentes.py`](aurora/agentes.py). Três decisões que vieram dos testes:

- **Os especialistas não transferem para ninguém** (`disallow_transfer_to_parent` e
  `disallow_transfer_to_peers`). Com a transferência entre eles liberada, um pedido chegou a
  circular entre os dois até o teto de chamadas. O preço: numa mensagem que mistura reserva e
  visitante, o assistente faz uma parte e pede que o morador envie a outra em seguida.
- **O pedido atual é recolocado no fim da requisição ao especialista**
  (`_destacar_pedido_atual`). Sem isso, depois da transferência, o modelo às vezes atendia um
  pedido antigo do histórico.
- **O texto depois de uma confirmação vem da tool, não do modelo** (`_confirmado`). O morador lê
  o que o código gravou ou deixou de gravar.

| Arquivo | Conteúdo |
|---|---|
| [`aurora/api.py`](aurora/api.py) | Rotas do contrato e códigos de status |
| [`aurora/conversas.py`](aurora/conversas.py) | Sessão persistida, Runners e confirmações |
| [`aurora/agentes.py`](aurora/agentes.py) | Agentes, instruções e callbacks |
| [`aurora/ferramentas.py`](aurora/ferramentas.py) | Tools |
| [`aurora/recuperacao.py`](aurora/recuperacao.py) | Conclusão das aprovações interrompidas |
| [`aurora/condominio.py`](aurora/condominio.py) | Banco do condomínio e suas restrições |
| [`aurora/regulamento.py`](aurora/regulamento.py) | Capítulos, assunto da pergunta e escolha dos artigos |
| [`aurora/dias.py`](aurora/dias.py) | Dias da semana, intervalos e feriados citados num texto |
| [`aurora/restaurar.py`](aurora/restaurar.py) | Comando de restauração |
| [`testes/`](testes) | Testes sem chamar o Gemini |

O armazenamento são dois arquivos SQLite em `var/`: `condominio.db`, com reservas, visitantes e o
resultado das ações aprovadas, e `sessoes.db`, com as sessões do ADK. Nenhum serviço externo é necessário.

## Garantias

### 1. Cobrança ou acesso só com confirmação

**Onde:** `reservar_area`, `autorizar_visitante` e `_confirmado` em
[`aurora/ferramentas.py`](aurora/ferramentas.py); `pendencias` e `responder_confirmacao` em
[`aurora/conversas.py`](aurora/conversas.py); `responder_confirmacao` em
[`aurora/api.py`](aurora/api.py).

```python
contexto.actions.skip_summarization = True
if contexto.tool_confirmation is None:
    contexto.request_confirmation(hint=pergunta, payload=detalhes)
    return None
return contexto.tool_confirmation.confirmed
```

**Por que não depende do modelo:** a gravação fica depois desse trecho, e `tool_confirmation` só é
preenchido pelo ADK quando chega uma resposta de função para o pedido pendente. Só a rota de
confirmações envia isso; a rota de mensagens envia sempre texto. Escrever "já estou confirmando"
não muda esse valor. Quem decide se há cobrança é a taxa em `dados/areas.json`.

As pendências são calculadas a partir dos eventos gravados: pedidos de confirmação sem resposta.
Um `id` fora dessa lista recebe `409` antes de qualquer execução. Uma trava por sessão faz a
segunda resposta ao mesmo `id` esperar a primeira e já encontrá-la respondida. A rota só aceita
`true` e `false` do JSON: `"on"` ou `1` recebem `422` e a pendência continua aberta.

**Se a gravação for interrompida.** A decisão do morador fica em `sessoes.db` antes de a ação gravar
em `condominio.db`. Se o banco travar ou o processo cair nesse intervalo, a aprovação é concluída
depois, sem novo pedido nem nova confirmação:

- **Uma única execução** (`executar_uma_vez`, em [`aurora/condominio.py`](aurora/condominio.py)): a
  ação e o resultado dela entram na mesma transação, na tabela `operacoes`, com a sessão e o `id` da
  confirmação como chave. Repetir a operação devolve o resultado gravado, com o mesmo código de
  reserva.
- **Recuperação** ([`aurora/recuperacao.py`](aurora/recuperacao.py)): roda na subida da API e logo
  depois de uma falha. Acha nos eventos as aprovações sem resultado e as executa em código, com os
  dados que o morador aprovou, sem chamar o modelo. Se falhar, tenta de novo com espera de 1 a 30
  segundos, até 20 operações por rodada.
- **O que o morador lê:** na hora, que a aprovação foi recebida e que não precisa repetir o pedido.
  O resultado entra depois como um evento da conversa, em `GET /sessoes/{session_id}/eventos`.
- **O que nunca é gravado depois:** recusas, disputas perdidas, reservas canceladas pelo morador
  (mesmo antes de a gravação acontecer, e por qualquer conversa do apartamento) e datas que já
  passaram.

Bases criadas antes desse mecanismo continuam valendo: a tabela é criada na subida e as confirmações
sem resposta seguem abertas. Aprovações antigas que falharam não são reexecutadas, porque o morador
foi orientado a refazer o pedido; elas não têm a marca `operacao`, que as novas levam. A recuperação
supõe um único processo da API por banco, como no comando de subida abaixo.

**A retomada.** O Runner escolhe quem continua a execução olhando o último evento da sessão. Com a
sessão em SQLite e a transferência bloqueada, a aprovação ia para o agente principal e era
descartada sem erro. Ligar a retomada do App (`ResumabilityConfig`) não resolveu: num teste
isolado, 16 de 25 aprovações ainda se perderam. Por isso a API não deixa essa escolha para o
Runner. Ela lê, no evento gravado, qual especialista pediu a confirmação e usa um Runner em
que ele é o único agente:

```python
runners_de_retomada = {
    agente.name: Runner(
        app=App(name=APP, root_agent=agente.clone()), session_service=servico_de_sessoes
    )
    for agente in (especialista_reservas, especialista_visitantes)
}
```

### 2. Cada sessão pertence a um apartamento

**Onde:** `criar_sessao` em [`aurora/conversas.py`](aurora/conversas.py), `_apartamento` em
[`aurora/ferramentas.py`](aurora/ferramentas.py), `cancelar`, `listar_reservas` e `data_livre` em
[`aurora/condominio.py`](aurora/condominio.py).

```python
def _apartamento(contexto: ToolContext) -> str:
    """O apartamento autenticado da sessão, nunca um valor vindo do modelo."""
    return contexto.state["apartamento"]
```

**Por que não depende do modelo:** nenhuma tool tem parâmetro de apartamento, então não há onde o
modelo colocar o 302. O valor é gravado no state uma única vez, na criação da sessão. As consultas
filtram por ele no SQL, inclusive o cancelamento, que é um `UPDATE ... WHERE apartamento = ?`. A
consulta de disponibilidade devolve só "livre" ou "ocupada". O dado de outro apartamento não chega
ao modelo, e o que não chega não pode vazar.

### 3. Nada se perde no reinício

**Onde:** `SessoesEmOrdem` em [`aurora/conversas.py`](aurora/conversas.py), `preparar` em
[`aurora/condominio.py`](aurora/condominio.py).

```python
event.timestamp = max(event.timestamp, session.last_update_time + 1e-5)
```

**Por que não depende do modelo:** sessões e dados são gravados em disco a cada evento e a cada
ação, e a subida da API só carrega os dados iniciais se o banco ainda não existir. As confirmações
pendentes também sobrevivem, porque são lidas dos eventos.

A linha acima corrige um detalhe do `SqliteSessionService`: ele ordena os eventos pelo timestamp e
desempata por um id aleatório. O pedido de confirmação e a resposta da tool saem quase juntos, e
com o empate a ordem mudava a cada leitura.

### 4. O regulamento é consultado, não carregado

**Onde:** `AgentTool(especialista_regulamento)` e `_so_o_assunto_perguntado` em
[`aurora/agentes.py`](aurora/agentes.py); `trecho_para` em
[`aurora/regulamento.py`](aurora/regulamento.py); `ler_capitulo` em
[`aurora/ferramentas.py`](aurora/ferramentas.py).

```python
tools=[AgentTool(especialista_regulamento)],
after_tool_callback=_so_o_assunto_perguntado,
```

**Por que não depende do modelo:** o `AgentTool` executa o especialista numa sessão em memória,
separada e descartada no fim. O capítulo lido fica nela, mesmo que o modelo leia vários. A resposta
dele também não passa: antes de o ADK montar o evento, o código a troca por artigos copiados de
`dados/regulamento.md`. Da resposta só se aproveitam os números dos artigos citados. O agente
principal não recebe o regulamento nas instruções, e o especialista recebe só o índice de títulos.

`trecho_para` escolhe os artigos assim:

1. **A mensagem é dividida em perguntas**, cada uma com a área ("academia"), o assunto ("animais"), os
   dias e se pede horário. As palavras vêm dos títulos dos capítulos e de um vocabulário curto
   ("cachorro", "barulho", "furar"). "Qual o horário da academia e posso entrar com meu cachorro?" são
   duas perguntas, e cada uma recebe o seu artigo.
2. **Pergunta de horário recebe só o artigo que informa o horário**: a área e um intervalo de horas
   precisam estar no mesmo parágrafo. As citações do especialista não contam. Se o regulamento não dá
   o horário da área, como na churrasqueira, o código avisa isso ao assistente, sem enviar artigo.
3. **Nas outras perguntas, a área e o assunto precisam estar no mesmo parágrafo.** "Cachorro na
   academia" traz o art. 56; "cachorro na piscina", o inciso VI do art. 26. Se só houver a área ou o
   assunto e algum artigo do capítulo tiver uma palavra própria da pergunta, como "exame", só valem os
   que têm, inclusive entre os citados pelo especialista. De uma lista, vão só os incisos que
   respondem.
4. **Os dias são comparados como conjuntos** (`dias_citados`). "De segunda a sábado" inclui a terça, e
   uma pergunta sobre terça e domingo recebe os dois incisos. Se o morador diz que o dia é feriado,
   vale a regra de feriado. Se algum dia não puder ser identificado ("hoje", uma data), nenhum inciso
   é retirado.
5. **Uma continuação herda só o que falta.** Depois do horário da academia, "E aos sábados?" troca o
   dia e "E posso levar meu cachorro?" aproveita a área, mas não o horário. "E a piscina, até que horas
   funciona?" já diz tudo e não herda nada da conversa.
6. O total é limitado a 2.500 caracteres.

**Limites conhecidos:**

- O vocabulário é curto. Se a mensagem não usar nenhuma palavra que identifique um capítulo, um artigo
  indicado só vale se tiver alguma palavra própria da pergunta, e é trocado por outro que tenha as
  mesmas e mais alguma: para "multa por atraso", o art. 11 vence os que só falam de multa. Sem nenhum,
  o assistente pede que o morador diga o assunto.
- Quando nenhuma palavra própria da pergunta aparece no capítulo, vale a escolha do especialista,
  porque a regra pode usar outras palavras: "meu cachorro late muito" depende do artigo que fala em
  "latidos". Nesse caso, uma citação errada do mesmo capítulo ainda pode entrar.

### 5. Dois moradores, uma reserva

**Onde:** índice `uma_reserva_por_area_e_data` e função `inserir_reserva` em
[`aurora/condominio.py`](aurora/condominio.py).

```sql
CREATE UNIQUE INDEX IF NOT EXISTS uma_reserva_por_area_e_data
    ON reservas (area, data) WHERE status = 'ativa';
```

**Por que não depende do modelo:** a exclusividade é uma restrição do banco e vale dentro do
próprio `INSERT`. `inserir_reserva` não confere a agenda antes: tenta gravar, e a segunda gravação falha
com `DataOcupada`, que a tool transforma numa resposta normal com status `200`. A conferência que
existe em `reservar_area` é só cortesia, para não pedir confirmação de uma data já ocupada.

O código da reserva é chave primária, e a reserva cancelada muda de status em vez de ser apagada.
Por isso um código nunca se repete, nem o de uma reserva cancelada.

## Como rodar

**Pré-requisitos:** [uv](https://docs.astral.sh/uv/) e uma chave do
[Google AI Studio](https://aistudio.google.com/apikey). O uv baixa o Python 3.12 ou superior se ele
não estiver instalado. A versão do ADK está fixada em `google-adk==2.9.1`.

**1. Instale e configure:**

```bash
uv sync
cp .env.example .env
```

| Variável do `.env` | Obrigatória | Conteúdo |
|---|---|---|
| `GOOGLE_API_KEY` | sim | Chave do Google AI Studio |
| `MODELO_PRINCIPAL` | não | Modelo do agente principal. Em branco: `gemini-3.5-flash-lite` |
| `MODELO_ESPECIALISTAS` | não | Modelo dos especialistas. Em branco: `gemini-3.5-flash-lite` |

**2. Restaure os dados iniciais:**

```bash
uv run python -m aurora.restaurar
```

Volta reservas e visitantes ao estado de `dados/` e apaga as conversas, que falariam de reservas que
não existem mais, junto com as operações aprovadas. Rode com a API parada. Os arquivos de `dados/` nunca são alterados.

**3. Suba a API:**

```bash
uv run python -m aurora.api
```

Ela responde em `http://localhost:8000`. Para parar, Ctrl+C; para continuar de onde estava, suba de
novo com o mesmo comando, sem restaurar.

**Testes (opcional):** não precisam de chave e usam bancos temporários. Levam cerca de um minuto,
porque alguns encerram processos no meio da gravação e outros esperam o banco travado por 10 segundos.
`test_regulamento.py` cobre a escolha dos artigos: cada pergunta de horário é repetida com cada um dos
96 artigos indicado por engano, e os dias são conferidos um a um e aos pares.

```bash
uv run python -m unittest discover -s testes -v
uv run python -m unittest discover -s testes -p test_regulamento.py -v   # só o regulamento
```

**Limite de chamadas:** cada mensagem faz de uma a quatro chamadas ao modelo, e a resposta a uma
confirmação não faz nenhuma. No nível gratuito, o
limite por minuto pode ser atingido; a API espera e tenta de novo, e a resposta demora alguns
segundos a mais. Se o modelo continuar indisponível, a rota de mensagens responde `503` com a
explicação, e a sessão segue utilizável.
