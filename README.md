# Organizador de Playlist do YouTube

Aplicativo em Python com interface gráfica (Tkinter) que monta uma playlist
com os vídeos **longos e recentes** dos canais em que você está inscrito.

## O que ele faz

1. Autentica na sua conta do YouTube via OAuth.
2. Lê os vídeos que já estão na playlist alvo (para não duplicar).
3. Percorre todas as suas inscrições e coleta os vídeos publicados no período
   escolhido (padrão: 6 meses, até 150 vídeos por canal).
4. Descarta **Shorts**: vídeos com 60 segundos ou menos, ou com `#short` /
   `#shorts` no título.
5. Ordena os vídeos restantes do **mais antigo para o mais novo, misturando todos os
   canais**, pela data real de publicação (e não pela data de envio do vídeo).
6. Adiciona os vídeos à playlist, ignorando os que já estão lá.

## Requisitos

- Python 3.10 ou superior (Tkinter já vem com o Python na maioria das instalações)
- Dependências:

```bash
pip install google-api-python-client google-auth-oauthlib google-auth-httplib2
```

## Configuração da API do Google

1. Acesse o [Google Cloud Console](https://console.cloud.google.com/) e crie um projeto.
2. Ative a **YouTube Data API v3**.
3. Em *Credenciais*, crie um **ID do cliente OAuth** do tipo *App para computador*.
4. Baixe o JSON e salve como `client_secret.json` na mesma pasta do script.
5. Se o app estiver em modo de teste, adicione seu e-mail em *Usuários de teste*.

Na primeira execução o navegador abrirá para você autorizar o acesso. O token
é salvo em `token.json` e reutilizado nas próximas vezes (apague-o para trocar de conta).

## Como usar

```bash
python organizador_playlist.py
```

Na janela:

| Campo | Descrição |
|-------|-----------|
| **ID da playlist** | Valor de `list=` na URL da playlist (ex.: `PLxxxxxxxx`). Ela deve ser sua. |
| **Período (meses)** | Só vídeos publicados dentro desse período são considerados. |
| **Máx. vídeos por canal** | Limite de vídeos recentes lidos por canal. |

Use **Iniciar** para começar, **Parar** para cancelar com segurança e acompanhe
tudo na área de log.

## Estrutura do código

| Parte | Responsabilidade |
|-------|------------------|
| `Configuracao` | Parâmetros da execução (playlist, período, limites, arquivos). |
| `Video` | Dados de um vídeo candidato. |
| `autenticar_youtube` | Fluxo OAuth e cache do token. |
| `OrganizadorPlaylist` | Lógica principal: coleta, filtro de Shorts e inserção. |
| `Aplicacao` | Janela Tkinter; o trabalho roda em thread separada e envia logs por uma fila, para a janela não travar. |

## Observações

- **Cota da API:** a cota diária gratuita é limitada (cada inserção custa 50
  unidades). Se esgotar, o app avisa; basta tentar no dia seguinte.
- **Vídeos assistidos:** a API oficial do YouTube não expõe o histórico de
  reprodução, então o app não consegue filtrar vídeos já assistidos. Mantenha a
  playlist como sua fila e remova o que já viu.
- **Playlist de uploads:** para economizar cota, o ID da playlist de uploads de
  um canal é derivado do ID do canal (`UC...` → `UU...`).
