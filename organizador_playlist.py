"""Organizador de playlist do YouTube.

Varre os canais em que você está inscrito, seleciona os vídeos longos
(não-Shorts) publicados recentemente e os adiciona a uma playlist alvo,
do mais antigo para o mais novo, sem duplicar vídeos já existentes.

Execute com:  python organizador_playlist.py
"""

from __future__ import annotations

import datetime as dt
import os
import queue
import re
import threading
import time
import tkinter as tk
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from tkinter import messagebox, scrolledtext, ttk

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

# ---------------------------------------------------------------------------
# Configuração
# ---------------------------------------------------------------------------

SCOPES = ["https://www.googleapis.com/auth/youtube"]
TAMANHO_LOTE = 50  # máximo permitido pela API do YouTube por requisição


@dataclass
class Configuracao:
    id_playlist: str = "PLQpfkcWZ2GEU"
    meses: int = 6
    duracao_minima_seg: int = 61  # "maior que 60s" => descarta Shorts
    max_videos_por_canal: int = 150
    # Na playlist de uploads, a data é a de ENVIO do vídeo (pode ser bem anterior
    # à publicação real, ex.: vídeos agendados). A margem evita perder esses casos.
    margem_coleta_dias: int = 30
    pausa_entre_insercoes: float = 0.5
    arquivo_token: str = "token.json"
    arquivo_client_secret: str = "client_secret.json"

    @property
    def data_limite(self) -> dt.datetime:
        agora = dt.datetime.now(dt.timezone.utc)
        return agora - dt.timedelta(days=self.meses * 30)

    @property
    def data_limite_coleta(self) -> dt.datetime:
        return self.data_limite - dt.timedelta(days=self.margem_coleta_dias)


@dataclass(frozen=True)
class Video:
    id: str
    titulo: str
    canal: str
    data: dt.datetime


Logger = Callable[[str], None]


# ---------------------------------------------------------------------------
# Exceções e utilitários
# ---------------------------------------------------------------------------

class CotaEsgotadaError(Exception):
    """A cota diária da API do YouTube foi esgotada."""


class OperacaoCanceladaError(Exception):
    """O usuário cancelou a execução."""


def executar_requisicao(requisicao):
    """Executa uma requisição da API traduzindo o erro de cota."""
    try:
        return requisicao.execute()
    except HttpError as err:
        if "quotaExceeded" in str(err):
            raise CotaEsgotadaError from err
        raise


_PADRAO_DURACAO = re.compile(
    r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$"
)


def duracao_iso_para_segundos(duracao_iso: str) -> int:
    """Converte duração ISO 8601 (ex.: PT1M15S) em segundos."""
    match = _PADRAO_DURACAO.match(duracao_iso or "")
    if not match:
        return 0
    dias, horas, minutos, segundos = (int(g) if g else 0 for g in match.groups())
    return dias * 86400 + horas * 3600 + minutos * 60 + segundos


def parse_data_iso(texto: str) -> dt.datetime:
    return dt.datetime.fromisoformat(texto.replace("Z", "+00:00"))


def parece_short(titulo: str) -> bool:
    titulo = titulo.lower()
    return "#short" in titulo  # cobre também "#shorts"


# ---------------------------------------------------------------------------
# Autenticação
# ---------------------------------------------------------------------------

def autenticar_youtube(config: Configuracao):
    creds = None
    if os.path.exists(config.arquivo_token):
        creds = Credentials.from_authorized_user_file(config.arquivo_token, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            fluxo = InstalledAppFlow.from_client_secrets_file(
                config.arquivo_client_secret, SCOPES
            )
            creds = fluxo.run_local_server(port=0)

        with open(config.arquivo_token, "w", encoding="utf-8") as arquivo:
            arquivo.write(creds.to_json())

    return build("youtube", "v3", credentials=creds)


# ---------------------------------------------------------------------------
# Lógica principal
# ---------------------------------------------------------------------------

class OrganizadorPlaylist:
    def __init__(
        self,
        youtube,
        config: Configuracao,
        log: Logger = print,
        cancelar: threading.Event | None = None,
    ):
        self.youtube = youtube
        self.config = config
        self.log = log
        self.cancelar = cancelar or threading.Event()

    # -- infraestrutura ----------------------------------------------------

    def _verificar_cancelamento(self) -> None:
        if self.cancelar.is_set():
            raise OperacaoCanceladaError

    def _paginar(self, metodo, **params) -> Iterator[dict]:
        """Itera sobre todos os itens de um endpoint paginado."""
        token = None
        while True:
            self._verificar_cancelamento()
            resposta = executar_requisicao(metodo(pageToken=token, **params))
            yield from resposta.get("items", [])
            token = resposta.get("nextPageToken")
            if not token:
                return

    # -- etapa 0: playlist atual -------------------------------------------

    def ids_na_playlist(self) -> set[str]:
        ids: set[str] = set()
        try:
            itens = self._paginar(
                self.youtube.playlistItems().list,
                part="contentDetails",
                playlistId=self.config.id_playlist,
                maxResults=TAMANHO_LOTE,
            )
            ids = {item["contentDetails"]["videoId"] for item in itens}
        except HttpError as err:
            self.log(f"⚠️ Aviso ao ler a playlist atual: {err}")
        return ids

    # -- etapa 1: coleta ---------------------------------------------------

    def _videos_recentes_do_canal(
        self,
        id_canal: str,
        nome_canal: str,
        data_limite: dt.datetime,
        ignorar: set[str],
    ) -> list[Video]:
        # A playlist de uploads de um canal "UCxxxx" tem o ID "UUxxxx".
        id_uploads = "UU" + id_canal[2:]
        videos: list[Video] = []

        itens = self._paginar(
            self.youtube.playlistItems().list,
            part="snippet",
            playlistId=id_uploads,
            maxResults=TAMANHO_LOTE,
        )
        for posicao, item in enumerate(itens, start=1):
            if posicao > self.config.max_videos_por_canal:
                break

            snippet = item["snippet"]
            publicado = snippet.get("publishedAt")
            if not publicado:
                continue
            data = parse_data_iso(publicado)
            if data < data_limite:
                break  # uploads vêm do mais novo para o mais antigo (por data de envio)

            id_video = snippet["resourceId"]["videoId"]
            if id_video not in ignorar:
                videos.append(Video(id_video, snippet["title"], nome_canal, data))
        return videos

    def coletar_candidatos(self, ignorar: set[str]) -> list[Video]:
        # Coleta com margem; o corte exato é feito depois, com a data real.
        data_limite = self.config.data_limite_coleta

        candidatos: list[Video] = []
        inscricoes = self._paginar(
            self.youtube.subscriptions().list,
            part="snippet",
            mine=True,
            maxResults=TAMANHO_LOTE,
        )
        for inscricao in inscricoes:
            nome = inscricao["snippet"]["title"]
            id_canal = inscricao["snippet"]["resourceId"]["channelId"]
            try:
                candidatos += self._videos_recentes_do_canal(
                    id_canal, nome, data_limite, ignorar
                )
            except HttpError as err:
                motivo = getattr(err, "reason", str(err))
                self.log(f"   ⚠️ Erro ao ler o canal {nome}: {motivo}")

        self.log(f"Coleta concluída: {len(candidatos)} vídeos candidatos.")
        return candidatos

    # -- etapa 2: filtro ---------------------------------------------------

    def filtrar_e_datar(self, videos: list[Video]) -> list[Video]:
        """Remove Shorts/vídeos fora do período e corrige a data de publicação.

        A data real vem de `videos.list` (snippet.publishedAt), não da playlist
        de uploads. É ela que garante a ordem cronológica entre canais.
        """
        limite = self.config.data_limite
        validos: list[Video] = []
        for inicio in range(0, len(videos), TAMANHO_LOTE):
            lote = videos[inicio : inicio + TAMANHO_LOTE]
            resposta = executar_requisicao(
                self.youtube.videos().list(
                    part="snippet,contentDetails", id=",".join(v.id for v in lote)
                )
            )
            detalhes = {item["id"]: item for item in resposta.get("items", [])}
            for video in lote:
                item = detalhes.get(video.id)
                if not item:
                    continue
                duracao = duracao_iso_para_segundos(
                    item.get("contentDetails", {}).get("duration", "")
                )
                publicado = item.get("snippet", {}).get("publishedAt")
                data_real = parse_data_iso(publicado) if publicado else video.data

                if (
                    duracao >= self.config.duracao_minima_seg
                    and not parece_short(video.titulo)
                    and data_real >= limite
                ):
                    validos.append(replace(video, data=data_real))
            self._verificar_cancelamento()
        return validos

    # -- etapa 3: inserção -------------------------------------------------

    def adicionar_a_playlist(self, videos: list[Video], existentes: set[str]) -> int:
        adicionados = 0
        for video in videos:
            self._verificar_cancelamento()
            if video.id in existentes:
                continue
            try:
                executar_requisicao(
                    self.youtube.playlistItems().insert(
                        part="snippet",
                        body={
                            "snippet": {
                                "playlistId": self.config.id_playlist,
                                "resourceId": {
                                    "kind": "youtube#video",
                                    "videoId": video.id,
                                },
                            }
                        },
                    )
                )
            except HttpError as err:
                motivo = getattr(err, "reason", str(err))
                self.log(f'   [!] Erro em "{video.titulo}": {motivo}')
                continue

            existentes.add(video.id)
            adicionados += 1
            self.log(f"   [+] [{video.data:%d/%m/%Y %H:%M}] [{video.canal}] {video.titulo}")
            time.sleep(self.config.pausa_entre_insercoes)
        return adicionados

    # -- fluxo completo ----------------------------------------------------

    def executar(self) -> int:
        existentes = self.ids_na_playlist()

        candidatos = self.coletar_candidatos(ignorar=existentes)

        self.log("Filtrando Shorts e obtendo a data real de publicação...")
        validos = self.filtrar_e_datar(candidatos)
        self.log(f"✅ {len(validos)} vídeos aptos para inserção.")

        # Do mais antigo para o mais novo, entre TODOS os canais (id desempata).
        validos.sort(key=lambda v: (v.data, v.id))

        self.log("--- SALVANDO NA PLAYLIST ---")
        total = self.adicionar_a_playlist(validos, existentes)
        self.log(f"--- FINALIZADO: {total} vídeos adicionados ---")
        return total


# ---------------------------------------------------------------------------
# Interface gráfica
# ---------------------------------------------------------------------------

class Aplicacao(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Organizador de Playlist do YouTube")
        self.geometry("760x520")
        self.minsize(600, 400)

        self.fila: queue.Queue[tuple[str, str]] = queue.Queue()
        self.cancelar = threading.Event()
        self.thread: threading.Thread | None = None

        padrao = Configuracao()
        self.var_playlist = tk.StringVar(value=padrao.id_playlist)
        self.var_meses = tk.IntVar(value=padrao.meses)
        self.var_max_canal = tk.IntVar(value=padrao.max_videos_por_canal)

        self._montar_interface()
        self.protocol("WM_DELETE_WINDOW", self._ao_fechar)
        self.after(100, self._processar_fila)

    def _montar_interface(self) -> None:
        form = ttk.LabelFrame(self, text="Configurações", padding=10)
        form.pack(fill="x", padx=10, pady=(10, 5))
        form.columnconfigure(1, weight=1)

        ttk.Label(form, text="ID da playlist:").grid(row=0, column=0, sticky="w")
        ttk.Entry(form, textvariable=self.var_playlist).grid(
            row=0, column=1, columnspan=3, sticky="ew", padx=5, pady=2
        )

        ttk.Label(form, text="Período (meses):").grid(row=1, column=0, sticky="w")
        ttk.Spinbox(form, from_=1, to=36, width=6, textvariable=self.var_meses).grid(
            row=1, column=1, sticky="w", padx=5, pady=2
        )

        ttk.Label(form, text="Máx. vídeos por canal:").grid(row=1, column=2, sticky="e")
        ttk.Spinbox(
            form, from_=10, to=500, increment=10, width=6, textvariable=self.var_max_canal
        ).grid(row=1, column=3, sticky="w", padx=5, pady=2)

        botoes = ttk.Frame(self, padding=(10, 5))
        botoes.pack(fill="x")
        self.btn_iniciar = ttk.Button(botoes, text="Iniciar", command=self._iniciar)
        self.btn_iniciar.pack(side="left")
        self.btn_parar = ttk.Button(
            botoes, text="Parar", command=self._parar, state="disabled"
        )
        self.btn_parar.pack(side="left", padx=5)
        ttk.Button(botoes, text="Limpar log", command=self._limpar_log).pack(side="right")

        self.barra = ttk.Progressbar(self, mode="indeterminate")
        self.barra.pack(fill="x", padx=10)

        self.txt_log = scrolledtext.ScrolledText(self, state="disabled", wrap="word")
        self.txt_log.pack(fill="both", expand=True, padx=10, pady=10)

    # -- log ---------------------------------------------------------------

    def _escrever_log(self, texto: str) -> None:
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", texto + "\n")
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def _limpar_log(self) -> None:
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.configure(state="disabled")

    def _processar_fila(self) -> None:
        """Consome mensagens da thread de trabalho (seguro para a UI)."""
        try:
            while True:
                tipo, texto = self.fila.get_nowait()
                if tipo == "log":
                    self._escrever_log(texto)
                elif tipo == "fim":
                    self._finalizar_execucao()
        except queue.Empty:
            pass
        self.after(100, self._processar_fila)

    # -- execução ----------------------------------------------------------

    def _ler_configuracao(self) -> Configuracao | None:
        id_playlist = self.var_playlist.get().strip()
        if not id_playlist:
            messagebox.showwarning("Atenção", "Informe o ID da playlist.")
            return None
        try:
            meses = self.var_meses.get()
            max_canal = self.var_max_canal.get()
        except tk.TclError:
            messagebox.showwarning("Atenção", "Use apenas números nos campos numéricos.")
            return None
        return Configuracao(id_playlist=id_playlist, meses=meses, max_videos_por_canal=max_canal)

    def _iniciar(self) -> None:
        config = self._ler_configuracao()
        if not config:
            return

        self.cancelar.clear()
        self.btn_iniciar.configure(state="disabled")
        self.btn_parar.configure(state="normal")
        self.barra.start(12)

        self.thread = threading.Thread(target=self._trabalhar, args=(config,), daemon=True)
        self.thread.start()

    def _parar(self) -> None:
        self.cancelar.set()
        self.btn_parar.configure(state="disabled")
        self._escrever_log("Cancelando... aguarde a operação atual terminar.")

    def _trabalhar(self, config: Configuracao) -> None:
        """Executada em thread separada; só se comunica via fila."""
        log = lambda msg: self.fila.put(("log", msg))  # noqa: E731
        try:
            log("Autenticando no YouTube (pode abrir o navegador)...")
            youtube = autenticar_youtube(config)
            OrganizadorPlaylist(youtube, config, log, self.cancelar).executar()
        except CotaEsgotadaError:
            log("❌ COTA DIÁRIA ESGOTADA! Tente novamente amanhã.")
        except OperacaoCanceladaError:
            log("⏹️ Execução cancelada pelo usuário.")
        except FileNotFoundError as err:
            log(f"❌ Arquivo não encontrado: {err.filename}")
        except Exception as err:  # noqa: BLE001
            log(f"❌ Erro inesperado: {err}")
        finally:
            self.fila.put(("fim", ""))

    def _finalizar_execucao(self) -> None:
        self.barra.stop()
        self.btn_iniciar.configure(state="normal")
        self.btn_parar.configure(state="disabled")

    def _ao_fechar(self) -> None:
        if self.thread and self.thread.is_alive():
            if not messagebox.askyesno("Sair", "Há uma execução em andamento. Deseja sair?"):
                return
            self.cancelar.set()
        self.destroy()


if __name__ == "__main__":
    Aplicacao().mainloop()
