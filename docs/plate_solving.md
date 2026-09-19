# Arquitetura Técnica do Módulo de Plate Solving

## 1. Visão Geral e Objetivos
O módulo de **Plate Solving** do AstroTools fornece um pipeline de resolução astrométrica de elevado desempenho, desenhado para ambientes em observatórios de campo e servidores em Raspberry Pi (Linux).

O sistema segue o princípio **Offline-First**:
1. Tenta resolver localmente através do **ASTAP** (solucionador nativo rápido e autónomo sem necessidade de rede).
2. Se o ASTAP falhar, não estiver instalado, exceder o tempo limite (*timeout*) ou devolver uma solução inválida, o sistema verifica a **conectividade efetiva à Internet**.
3. Existindo ligação à Internet e uma **chave de API configurada**, recorre automaticamente à API remota do **Astrometry.net**.
4. Se não houver Internet ou se ambos os métodos falharem, o utilizador é informado com um estado semântico claro (`SEM_INTERNET`, `FALHOU`, `API_NAO_CONFIGURADA`, etc.).
5. Todas as tentativas são rigorosamente auditadas na tabela de base de dados `plate_solve_attempts`, permitindo diagnóstico e métricas detalhadas.

---

## 2. Diagrama de Fluxo de Decisão (Mermaid)

```mermaid
flowchart TD
    A[Início: Pedido de Plate Solve] --> B[Registar Tentativa #1: ASTAP (INICIADA)]
    B --> C{Executável ASTAP disponível?}
    C -- Não --> D[Estado: ASTAP_INDISPONIVEL]
    C -- Sim --> E[Executar ASTAP com Timeout]
    E --> F{Solução WCS válida produzida?}
    F -- Sim --> G[Estado: SUCESSO ASTAP]
    G --> H[Atualizar Coordenadas da Imagem RA/Dec]
    H --> Z[Fim com Sucesso]
    
    F -- Não / Timeout --> I[Estado: FALHOU / TIMEOUT ASTAP]
    D --> J{Verificar Conectividade Internet}
    I --> J
    
    J -- Sem Internet --> K[Registar Tentativa #2: SEM_INTERNET]
    K --> L[Fim: Falha Sem Internet]
    
    J -- Com Internet --> M{Chave Astrometry.net configurada na BD?}
    M -- Não --> N[Registar Tentativa #2: API_NAO_CONFIGURADA]
    N --> O[Fim: Falha Sem Chave API]
    
    M -- Sim --> P[Registar Tentativa #2: Astrometry.net (INICIADA)]
    P --> Q[Autenticar e Submeter Imagem]
    Q --> R[Polling de Estado do Job]
    R --> S{Job concluído com sucesso?}
    S -- Sim --> T[Estado: SUCESSO Astrometry.net]
    T --> H
    S -- Não / Timeout --> U[Estado: FALHA_PROCESSAMENTO_REMOTO / TIMEOUT]
    U --> V[Fim com Falha Técnica Registada]
```

---

## 3. Modelo de Dados de Auditoria (`plate_solve_attempts`)

A tabela `plate_solve_attempts` armazena todas as tentativas individuais de resolução. Se um pedido acionar o fallback, serão gerados dois registos sequenciais (`attempt_order` = 1 para ASTAP e `attempt_order` = 2 para Astrometry.net).

| Campo | Tipo | Descrição |
| :--- | :--- | :--- |
| `id` | `INTEGER PRIMARY KEY` | Identificador único do registo. |
| `image_id` | `INTEGER` | Chave forasteira para `gallery_images.id` (`ON DELETE SET NULL`). |
| `observation_id` | `INTEGER` | Chave forasteira para `observations.id` (`ON DELETE SET NULL`). |
| `user_id` | `INTEGER` | Chave forasteira para `users.id` (`ON DELETE SET NULL`). |
| `image_path` | `VARCHAR(512)` | Caminho do ficheiro de imagem no sistema de ficheiros. |
| `filename` | `VARCHAR(256)` | Nome original do ficheiro. |
| `method` | `VARCHAR(32)` | Método utilizado: `ASTAP` ou `ASTROMETRY_NET`. |
| `attempt_order` | `INTEGER` | Número de ordem da tentativa (1 ou 2). |
| `status` | `VARCHAR(64)` | Estado da tentativa (ver lista de estados abaixo). |
| `message` | `VARCHAR(512)` | Mensagem descritiva compreensível para o utilizador. |
| `error_detail` | `TEXT` | Informação técnica e código de erro (sem segredos). |
| `started_at` | `DATETIME` | Data e hora de início da tentativa (UTC). |
| `finished_at` | `DATETIME` | Data e hora de conclusão (UTC). |
| `duration_ms` | `INTEGER` | Duração da execução em milissegundos. |
| `exit_code` | `INTEGER` | Código de retorno do processo ASTAP. |
| `remote_id` | `VARCHAR(128)` | Identificador da submissão ou tarefa no Astrometry.net. |
| `ra` | `FLOAT` | Ascensão Reta do centro da imagem em graus decimais [0.0, 360.0]. |
| `dec` | `FLOAT` | Declinação do centro em graus decimais [-90.0, +90.0]. |
| `scale_arcsec_per_pixel` | `FLOAT` | Escala da imagem em segundos de arco por pixel. |
| `orientation_deg` | `FLOAT` | Orientação / rotação em graus [0.0, 360.0]. |
| `fov_width_deg` | `FLOAT` | Largura do campo de visão em graus decimais. |
| `fov_height_deg` | `FLOAT` | Altura do campo de visão em graus decimais. |
| `solution_quality` | `VARCHAR(128)` | Métrica de qualidade / RMS / estrelas. |
| `wcs_file` | `VARCHAR(512)` | Caminho do ficheiro `.wcs` produzido. |
| `result_metadata` | `JSON` | Metadados estruturados adicionais em formato JSON. |

### Estados Suportados (`status`)
- `INICIADA`: Tentativa em curso.
- `SUCESSO`: Imagem resolvida com coordenadas válidas.
- `FALHOU`: O solucionador executou mas não encontrou estrelas/solução.
- `TIMEOUT`: O processo ou pedido de rede excedeu o tempo limite configurado.
- `ASTAP_INDISPONIVEL`: Executável ASTAP não encontrado no caminho configurado.
- `SEM_INTERNET`: ASTAP falhou e não existe ligação à Internet para fallback.
- `API_NAO_CONFIGURADA`: ASTAP falhou e não existe chave de API configurada na BD.
- `FALHA_AUTENTICACAO`: Chave de API rejeitada pelo Astrometry.net.
- `FALHA_SUBMISSAO`: Erro HTTP no envio do ficheiro para a API.
- `FALHA_PROCESSAMENTO_REMOTO`: Astrometry.net rejeitou o campo ou devolveu falha.
- `SOLUCAO_INVALIDA`: Ficheiro WCS gerado com valores numéricos fora dos limites astronómicos.
- `CANCELADA`: Operação cancelada pelo utilizador.

---

## 4. Segurança e Proteção de Segredos
1. **Cifragem na Base de Dados**: A chave de API é cifrada antes de ser gravada utilizando a biblioteca `cryptography.fernet` com chave derivada de `FERNET_KEY` ou `SECRET_KEY`.
2. **Mascaramento na Interface**: Na interface de utilizador, a chave nunca é apresentada em texto simples, surgindo como `abcd********wxyz`.
3. **Higienização de Registo e Diagnóstico**: O sistema garante que a chave de API, cabeçalhos de autenticação e pedidos brutos nunca são incluídos em ficheiros de registo (*logs*), exceções, mensagens de erro ou campos da base de dados (`error_detail` / `message`).
