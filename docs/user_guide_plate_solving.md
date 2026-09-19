# Guia de Utilização do Plate Solving

O **Plate Solving** (resolução astrométrica) é a técnica que permite identificar com precisão matemática as coordenadas celestes (Ascensão Reta e Declinação) para onde o telescópio ou câmara estavam a apontar no momento da captura.

---

## 1. Como Iniciar um Plate Solve

Existem duas formas principais de iniciar a resolução no AstroTools:

### A partir do Menu Plate Solving
1. No menu principal da aplicação, clique em **Plate Solve** (`/astrometry`).
2. Na secção **A aguardar plate-solve**, verá todas as suas imagens carregadas ou importadas que ainda não têm coordenadas resolvidas.
3. Escolha uma das opções:
   - **Resolver (Auto)** *(Recomendado)*: O sistema tenta primeiro resolver com o ASTAP local. Se não for possível e houver ligação à Internet, recorre automaticamente ao Astrometry.net.
   - **Apenas ASTAP**: Força a execução estritamente local (ideal para poupança de dados no campo).
   - **Apenas Online**: Força a resolução remota através do Astrometry.net.

### A partir dos Detalhes da Imagem na Galeria
1. Aceda à **Galeria** e clique sobre qualquer imagem para abrir a página de detalhes.
2. Na coluna técnica lateral, clique em **Executar Plate Solve (Auto)** (ou **Re-executar Plate Solve** se pretender recalcular).

---

## 2. Como Interpretar os Estados das Tentativas
No separador **Histórico de Tentativas (Auditoria)** na página de Plate Solving ou na página de detalhes da imagem, poderá consultar os seguintes estados:

| Estado | Significado | O que fazer? |
| :--- | :--- | :--- |
| **SUCESSO** | A imagem foi resolvida e as coordenadas foram associadas. | Nenhuma ação necessária; as coordenadas RA e Dec já estão disponíveis. |
| **ASTAP_INDISPONIVEL** | O executável ASTAP não foi encontrado no Raspberry Pi. | Instale o ASTAP seguindo o [Guia de Instalação do ASTAP](astap_guide.md). |
| **SEM_INTERNET** | O ASTAP falhou e não existe ligação à Internet para recorrer ao Astrometry.net. | Ligue o Raspberry Pi a uma rede Wi-Fi / hotspot móvel se pretender usar o serviço remoto. |
| **API_NAO_CONFIGURADA** | O ASTAP falhou e não foi configurada a chave de API do Astrometry.net. | Configure a sua chave no menu [Configurações](/config) seguindo o [Guia do Astrometry.net](astrometry_guide.md). |
| **TIMEOUT** | O solucionador demorou mais tempo do que o limite permitido. | Tente uma imagem com melhor contraste estelar ou verifique a rotação da imagem. |
| **FALHOU** | Não foram detetadas estrelas suficientes ou o campo não coincidiu com a base de dados. | Verifique o foco da captura e o tempo de exposição. |
| **FALHA_AUTENTICACAO** | A chave de API do Astrometry.net introduzida é inválida ou expirou. | Reintroduza uma chave válida em [Configurações](/config) e clique em *Testar Ligação*. |

---

## 3. Principais Parâmetros da Solução Astronómica
Ao expandir a secção **Ver Diagnóstico** numa tentativa resolvida, são apresentados os seguintes dados:
- **RA (Ascensão Reta)**: Coordenada celestial longitudinal em graus decimais (J2000).
- **Dec (Declinação)**: Coordenada celestial latitudinal em graus decimais (J2000).
- **Escala de Imagem**: Resolução espacial em segundos de arco por pixel (`"/px`).
- **Orientação**: Ângulo de rotação da câmara em relação ao Norte Celeste em graus (`°`).
- **Campo de Visão (FOV)**: Largura e altura da porção do céu capturada em graus (`° × °`).
- **Duração**: Tempo total decorrido na resolução em milissegundos (`ms`).
