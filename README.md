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
| `especialista_regulamento` | Responde dúvidas lendo um capítulo por vez. | `AgentTool`. | Roda numa sessão própria e descartável: o que ele lê não entra na sessão do morador, só a resposta. |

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
| [`aurora/condominio.py`](aurora/condominio.py) | Banco do condomínio e suas restrições |
| [`aurora/regulamento.py`](aurora/regulamento.py) | Divisão do regulamento em capítulos e filtro das respostas |
| [`aurora/restaurar.py`](aurora/restaurar.py) | Comando de restauração |
| [`testes/test_garantias.py`](testes/test_garantias.py) | Testes sem chamar o Gemini |

O armazenamento são dois arquivos SQLite em `var/`: `condominio.db`, com reservas e visitantes, e
`sessoes.db`, com as sessões do ADK. Nenhum serviço externo é necessário.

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

**Se o banco falhar na hora de gravar.** Com o banco do condomínio travado por mais de 10 segundos, a
transação é desfeita e `banco_indisponivel` responde `200` dizendo que nada foi gravado. Aquela
confirmação já foi respondida, então o reenvio recebe `409`; basta fazer o pedido de novo. Não há
nova tentativa automática, de propósito: uma cobrança não deve aparecer depois que o morador foi
avisado de que ela não aconteceu. O limite conhecido é a queda do processo entre o registro da
resposta e a gravação: a aprovação se perde, sem reserva nem cobrança, e o pedido precisa ser
refeito.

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

**Onde:** `especialista_regulamento`, `AgentTool(especialista_regulamento)`,
`_filtrar_regulamento` e `_limitar_regulamento` em [`aurora/agentes.py`](aurora/agentes.py);
`sem_copias_alheias` em [`aurora/regulamento.py`](aurora/regulamento.py); `ler_capitulo` em
[`aurora/ferramentas.py`](aurora/ferramentas.py).

```python
tools=[AgentTool(especialista_regulamento)],
after_tool_callback=_limitar_regulamento,
```

**Por que não depende do modelo:** o `AgentTool` executa o especialista numa sessão em memória,
separada e descartada no fim. O capítulo lido fica nela, mesmo que o modelo escolha o capítulo
errado ou leia vários. Para a sessão do morador volta só a resposta, e ela passa por dois controles
no código. O agente principal não recebe o regulamento nas instruções, e o especialista recebe só o
índice de títulos.

- **Filtro de cópias** (`sem_copias_alheias`): o capítulo da resposta é o do artigo que ela cita ou,
  sem citação, o último lido. Uma frase com 8 ou mais palavras seguidas de outro capítulo é
  descartada antes de sair da sessão do especialista. Se a resposta cita artigos de vários
  capítulos, o limite passa a 12 palavras e vale para todos.
- **Tamanho** (`_limitar_regulamento`): a resposta é cortada em 1.500 caracteres.

O filtro reconhece cópia, não assunto: uma menção curta ou reescrita a outro tema ainda depende da
instrução do especialista.

### 5. Dois moradores, uma reserva

**Onde:** índice `uma_reserva_por_area_e_data` e função `reservar` em
[`aurora/condominio.py`](aurora/condominio.py).

```sql
CREATE UNIQUE INDEX IF NOT EXISTS uma_reserva_por_area_e_data
    ON reservas (area, data) WHERE status = 'ativa';
```

**Por que não depende do modelo:** a exclusividade é uma restrição do banco e vale dentro do
próprio `INSERT`. `reservar` não confere a agenda antes: tenta gravar, e a segunda gravação falha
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

Volta reservas e visitantes ao estado de `dados/` e apaga as conversas, que falariam de reservas
que não existem mais. Os arquivos de `dados/` nunca são alterados.

**3. Suba a API:**

```bash
uv run python -m aurora.api
```

Ela responde em `http://localhost:8000`. Para parar, Ctrl+C; para continuar de onde estava, suba de
novo com o mesmo comando, sem restaurar.

**Testes (opcional):** não precisam de chave e usam bancos temporários.

```bash
uv run python -m unittest discover -s testes
```

**Limite de chamadas:** cada mensagem faz de uma a quatro chamadas ao modelo, e a resposta a uma
confirmação não faz nenhuma. No nível gratuito, o
limite por minuto pode ser atingido; a API espera e tenta de novo, e a resposta demora alguns
segundos a mais. Se o modelo continuar indisponível, a rota de mensagens responde `503` com a
explicação, e a sessão segue utilizável.
