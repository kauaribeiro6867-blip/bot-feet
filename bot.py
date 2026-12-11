# -*- coding: utf-8 -*-
"""
Bot de Telegram — Envio automático de fotos de pés (feet).

Este arquivo contém o código completo do bot, organizado em seções:

1. Configuração (token, mensagens padrão);
2. Fontes de imagens (URLs e tags de cada fonte);
3. Utilitários de scraping (fetch de HTML, extração de URLs de imagem);
4. Estado e lógica do bot (envio automático, modos, fila, cache);
5. Handlers dos 30 comandos;
6. Inicialização do aplicativo.

O bot só funciona em canais: se for iniciado em conversa privada, ele
responde com a mensagem padrão de "privado".
"""

import asyncio
import functools
import html
import os
import random
import re
import time
from collections import deque
from datetime import datetime
from urllib.parse import urljoin
from urllib.request import Request, urlopen

try:
    from telegram import InputFile
    from telegram.ext import (
        ApplicationBuilder,
        CommandHandler,
        MessageHandler,
        filters,
    )
except ImportError:
    raise SystemExit(
        "ERRO: biblioteca python-telegram-bot não encontrada.\n"
        "Instale as dependências com: pip install -r requirements.txt"
    )

# ---------------------------------------------------------------------------
# 1. Configuração
# ---------------------------------------------------------------------------

# Token do bot. Nunca hard-code o token: ele deve ser fornecido pela
# variável de ambiente TELEGRAM_TOKEN (ver README e integration.json).
TOKEN = os.environ.get("TELEGRAM_TOKEN")

# Mensagem padrão exibida em conversas privadas (o bot não funciona no PV).
PRIVATE_MESSAGE = (
    "Este bot só funciona em canais. "
    "Adicione-me a um canal e me dê permissão de administrador."
)

# Intervalo padrão entre envios de fotos, em segundos.
DEFAULT_INTERVAL = 10

# ---------------------------------------------------------------------------
# 2. Fontes de imagens
# ---------------------------------------------------------------------------


class Source(object):
    """Uma fonte de busca (site) com seus links e tags (soles, heels, dirty...)."""

    def __init__(self, name, urls):
        self.name = name
        self.urls = []
        seen = set()
        for u in urls:
            if u not in seen:
                seen.add(u)
                self.urls.append(u)
        self.tags = self._compute_tags()

    def _compute_tags(self):
        """Calcula tags simples a partir dos links (ex.: 'soles' aparece em ?k=soles)."""
        text = " ".join(self.urls).lower()
        tags = set()
        if "soles" in text or "sole" in text:
            tags.add("soles")
        if "heels" in text:
            tags.add("heels")
        if "dirty" in text:
            tags.add("dirty")
        if "clean" in text:
            tags.add("clean")
        # Fontes de celebridades
        if self.name in ("wikifeet", "wikifeetx", "aznude"):
            tags.add("celebrity")
        return tags


SOURCES = [
    Source("pornhub", [
        "https://www.pornhub.com/video?c=43",
        "https://www.pornhub.com/video/search?search=feet",
    ]),
    Source("xvideos", [
        "https://www.xvideos.com/?k=feet",
        "https://www.xvideos.com/?k=soles",
        "https://www.xvideos.com/?k=heels",
        "https://www.xvideos.com/?k=dirty",
        "https://www.xvideos.com/?k=clean",
    ]),
    Source("xhamster", [
        "https://xhamster.com/categories/foot-fetish",
        "https://xhamster.com/search/feet",
        "https://xhamster.com/search/soles",
        "https://xhamster.com/search/heels",
        "https://xhamster.com/search/dirty",
        "https://xhamster.com/search/clean",
    ]),
    Source("xnxx", ["https://www.xnxx.com/search/?q=feet"]),
    Source("eporner", ["https://www.eporner.com/search/feet/"]),
    Source("motherless", ["https://motherless.com/search?term=feet"]),
    Source("ixxx", ["https://www.ixxx.com/search/?q=feet"]),
    Source("spankbang", ["https://spankbang.com/s/feet/"]),
    Source("porn", ["https://www.porn.com/videos/feet"]),
    Source("pornpics", ["https://www.pornpics.com/feet/"]),
    Source("scrolller", [
        "https://scrolller.com/search/feet",
        "https://scrolller.com/search/soles",
    ]),
    Source("wikifeet", ["https://www.wikifeet.com/"]),
    Source("wikifeetx", ["https://www.wikifeetx.com/"]),
    Source("aznude", ["https://www.aznude.com/"]),
    Source("feet9", ["https://feet9.com/"]),
    Source("bestsockporn", ["https://www.bestsockporn.com/"]),
    Source("footstockings", ["https://www.footstockings.com/"]),
    Source("footfetishbooru", ["https://footfetishbooru.booru.org/"]),
    Source("feetrecords", ["https://feetrecords.com/"]),
    Source("reddit", [
        "https://www.reddit.com/r/feetpics/",
        "https://www.reddit.com/r/soles/",
        "https://www.reddit.com/r/FootFetish/",
        "https://www.reddit.com/r/prettyfeet/",
        "https://www.reddit.com/r/ButtsAndBareFeet/",
    ]),
]

# ---------------------------------------------------------------------------
# 3. Utilitários de scraping
# ---------------------------------------------------------------------------

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

# Regex simples para achar extensões de imagem em URLs.
IMG_EXT_RE = re.compile(r"\.(?:jpe?g|png|webp|gif)(?:[?#]|$)", re.I)

# Regex alternativo (fallback): procura por URLs de imagem em qualquer parte do HTML.
FALLBACK_IMG_RE = re.compile(
    r"""https?://[^\s"'<>]+?\.(?:jpe?g|png|webp|gif)(?:[?#][^\s"'<>]*)?""",
    re.I,
)

SRC_HREF_RE = re.compile(r"""(?:src|href)\s*=\s*["']([^"']+)["']""", re.I)

OG_IMAGE_META_RE = re.compile(
    r"""<meta[^>]+(?:property|name)=["']og:image["'][^>]*>""", re.I
)
OG_IMAGE_CONTENT_RE = re.compile(r"""content=["']([^"']+)["']""")


def fetch_page(url, timeout=15):
    """Baixa o HTML de uma URL (funciona de forma síncrona, usada em thread)."""
    req = Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml",
    })
    with urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def fetch_image_bytes(url, timeout=20):
    """Baixa os bytes de uma URL de imagem (síncrono, usado em thread)."""
    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=timeout) as resp:
        return resp.read()


async def fetch_page_async(url, timeout=15):
    """Wrapper assíncrono para fetch_page (roda em thread)."""
    return await asyncio.to_thread(fetch_page, url, timeout)


async def fetch_image_async(url, timeout=20):
    """Wrapper assíncrono para fetch_image_bytes (roda em thread)."""
    return await asyncio.to_thread(fetch_image_bytes, url, timeout)


def is_image_bytes(data):
    """Verifica se os bytes são realmente uma imagem (JPEG/PNG/WebP)."""
    if not data or len(data) < 8:
        return False
    if data[:3] == b"\xff\xd8\xff":
        return True  # JPEG
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return True  # PNG
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True  # WebP
    return False


def is_image_url(url):
    """Verifica se a URL aponta para uma imagem direta (jpg, png, webp, gif)."""
    return bool(IMG_EXT_RE.search(url))


def extract_image_urls(html_text, base_url):
    """
    Extrai URLs de imagens diretamente de um HTML.

    Estratégias:
    - atributos src/href de tags <img>, <a>, etc.;
    - meta og:image;
    - regex de fallback procurando por URLs com extensão de imagem.
    """
    candidates = []
    seen = set()

    def add(u):
        u = html.unescape(u).strip()
        if u and u not in seen:
            seen.add(u)
            candidates.append(u)

    # 1) src/href
    for m in SRC_HREF_RE.finditer(html_text):
        val = m.group(1)
        if val.startswith(("http://", "https://", "//", "/")):
            add(urljoin(base_url, val))

    # 2) og:image
    for m in OG_IMAGE_META_RE.finditer(html_text):
        c = OG_IMAGE_CONTENT_RE.search(m.group(0))
        if c:
            add(c.group(1))

    # 3) fallback: qualquer URL de imagem no texto
    for m in FALLBACK_IMG_RE.finditer(html_text):
        add(m.group(0))

    # Filtra apenas URLs que parecem ser imagens diretas
    result = []
    for u in candidates:
        if is_image_url(u) or u.startswith("data:image/"):
            if u not in result:
                result.append(u)
    return result


# ---------------------------------------------------------------------------
# 4. Estado e lógica do bot
# ---------------------------------------------------------------------------


class BotState(object):
    """Estado global do bot."""

    def __init__(self):
        self.interval = DEFAULT_INTERVAL          # intervalo em segundos
        self.running = False                     # envio automático ativo?
        self.paused = False                      # pausado via /pause?
        self.sent_count = 0                     # total de fotos enviadas
        self.start_time = None                   # hora de início (para uptime)
        self.last_source = None                  # fonte da última foto
        self.source_usage = {}                  # nome da fonte -> contagem
        self.blacklist = set()                  # fontes bloqueadas
        self.exclusive_mode = None              # 'soles' | 'heels' | 'dirty' | 'clean' | None
        self.priority_mode = None               # 'celebrity' | 'amateur' | None
        self.random_mode = True                 # True = modo aleatório (padrão)
        self.quality = "media"                 # 'baixa' | 'media' | 'alta'
        self.caption = None                    # legenda personalizada (None = padrão)
        self.theme = None                      # tema das fotos (None = padrão)
        self.muted = False                     # silencia mensagens de status?
        self.log = []                          # últimas ações (para /log)
        self.cache = deque()                   # cache de fotos (limpo no /restart)
        self.random_next_source = False        # força fonte aleatória na próxima foto


def format_uptime(start):
    """Formata o tempo de uptime em 'Xh Ym Zs'."""
    if start is None:
        return "n/a"
    seconds = int((datetime.now() - start).total_seconds())
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return "%dh %dm %ds" % (hours, minutes, secs)


class BotManager(object):
    """Contém toda a lógica do bot: fontes, envio, modos e comandos."""

    def __init__(self):
        self.state = BotState()
        self.bot = None          # instância do Bot (para enviar mensagens)
        self.channel_id = None   # ID do canal (funciona apenas em canais)
        self.channel = None
        self.sender_task = None

    # ---------------- registro de ações ----------------

    def log_action(self, text):
        """Registra uma ação no log (usado por /log e /stats)."""
        self.state.log.append("[%s] %s" % (
            datetime.now().strftime("%H:%M:%S"), text))
        if len(self.state.log) > 200:
            self.state.log.pop(0)

    # ---------------- configuração do canal/bot ----------------

    def set_channel(self, chat):
        """Guarda o canal quando o bot é adicionado a um canal."""
        if chat is not None and getattr(chat, "type", None) == "channel":
            self.channel_id = chat.id
            self.channel = chat
            # Ao detectar o canal, inicia o envio automaticamente
            # (necessário para execuções em nuvem que reiniciam o processo).
            self.ensure_sender()

    def bind_bot(self, bot):
        """Guarda a instância do Bot (necessário para enviar fotos)."""
        if bot is not None:
            self.bot = bot

    # ---------------- fontes elegíveis ----------------

    def get_eligible_sources(self):
        """
        Retorna as fontes que podem ser usadas agora:
        - remove fontes bloqueadas (/blacklist);
        - se houver modo exclusivo (soles/heels/dirty/clean), restringe
          a fontes que possuem essa tag.
        """
        sources = [s for s in SOURCES if s.name not in self.state.blacklist]
        mode = self.state.exclusive_mode
        if mode:
            sources = [s for s in sources if mode in s.tags]
        return sources

    def pick_source(self):
        """
        Escolhe uma fonte para a próxima foto.
        Ordem de prioridade:
        1. se /randomsource estiver ativo, escolhe aleatória (e desativa);
        2. se houver prioridade (celebrity/amateur), prefere fontes da prioridade;
        3. se modo aleatório, escolhe aleatória;
        4. caso contrário, aleatória entre as elegíveis.
        """
        eligible = self.get_eligible_sources()
        if not eligible:
            return None
        if self.state.random_next_source:
            self.state.random_next_source = False
            return random.choice(eligible)
        # Prioridade (celebrity/amateur) tem precedência sobre o modo aleatório
        if self.state.priority_mode:
            pool = [s for s in eligible if self.state.priority_mode in s.tags]
            if pool:
                return random.choice(pool)
        if self.state.random_mode:
            return random.choice(eligible)
        return random.choice(eligible)

    # ---------------- scraping ----------------

    async def get_image_from_source(self, source):
        """
        Tenta obter uma imagem válida a partir de uma fonte.

        Para cada URL da fonte:
        - espera um delay aleatório pequeno (evita bloqueios);
        - busca o HTML;
        - extrai URLs de imagens diretas;
        - valida os bytes da imagem (JPEG/PNG/WebP).

        Retorna (data_bytes, filename) ou (None, None) se falhar.
        """
        # Extensões permitidas conforme a qualidade
        if self.state.quality == "baixa":
            allowed_exts = ("jpg", "png")
        elif self.state.quality == "alta":
            allowed_exts = ("webp",)
        else:
            allowed_exts = ("jpg", "png", "webp")

        for url in source.urls:
            # Delay aleatório pequeno entre buscas para evitar bloqueios
            await asyncio.sleep(random.uniform(0.5, 2.0))
            try:
                html_text = await fetch_page_async(url)
            except Exception:
                # Erro de rede/timeout/HTTP: tenta a próxima URL
                continue

            img_urls = extract_image_urls(html_text, url)
            if not img_urls:
                continue

            for img in img_urls:
                lower = img.lower()
                # Pula URLs que não são do tipo permitido pela qualidade
                path = lower.split("?")[0].split("#")[0]
                if not path.endswith(tuple("." + e for e in allowed_exts)):
                    continue

                try:
                    data = await fetch_image_async(img, timeout=15)
                except Exception:
                    # Imagem quebrada/timeout: tenta a próxima URL
                    continue

                if not is_image_bytes(data):
                    continue

                # Define o nome do arquivo conforme o tipo detectado
                if data[:3] == b"\xff\xd8\xff":
                    filename = "foto.jpg"
                elif data[:8] == b"\x89PNG\r\n\x1a\n":
                    filename = "foto.png"
                else:
                    filename = "foto.webp"
                return data, filename

        return None, None

    # ---------------- envio ----------------

    def build_caption(self, source_name):
        """Monta a legenda da foto."""
        if self.state.caption:
            return self.state.caption
        caption = "🦶 Feet"
        if self.state.theme:
            caption += " [%s]" % self.state.theme
        if source_name:
            caption += " — %s" % source_name
        return caption

    async def send_status(self, text):
        """
        Envia uma mensagem de status no canal (respeitando /mute).
        Se o bot estiver mutado, não envia nada.
        """
        if self.state.muted:
            return
        if self.channel_id is None or self.bot is None:
            return
        try:
            await self.bot.send_message(chat_id=self.channel_id, text=text)
        except Exception:
            pass

    async def safe_send_next(self):
        """
        Wrapper que garante que exceções inesperadas não derrubem o loop.
        """
        try:
            await self.send_next()
        except Exception as e:
            self.log_action("Erro inesperado ao enviar próxima foto: %s" % e)

    async def send_next(self):
        """
        Busca e envia a próxima foto (usada pelo loop e por /proxima).
        """
        if self.channel_id is None or self.bot is None:
            return

        source = self.pick_source()
        if source is None:
            self.log_action("Nenhuma fonte elegível para envio")
            return

        self.log_action("Buscando imagem na fonte '%s'" % source.name)
        data, filename = await self.get_image_from_source(source)

        if data is None:
            self.log_action("Falha ao obter imagem da fonte '%s'" % source.name)
            return

        caption = self.build_caption(source.name)

        try:
            await self.bot.send_photo(
                chat_id=self.channel_id,
                photo=InputFile(data, filename=filename),
                caption=caption,
            )
        except Exception as e:
            self.log_action("Erro ao enviar foto da fonte '%s': %s" % (source.name, e))
            return

        # Atualiza estatísticas
        self.state.sent_count += 1
        self.state.source_usage[source.name] = self.state.source_usage.get(source.name, 0) + 1
        self.state.last_source = source.name
        self.state.cache.append(source.name)
        self.log_action("Foto da fonte '%s' enviada" % source.name)

        # Mensagem de status (se não mutada)
        if not self.state.muted:
            await self.send_status("📸 Foto recebida da fonte %s" % source.name)

    # ---------------- loop de envio ----------------

    async def wait_interval(self):
        """
        Aguarda o intervalo atual, mas retorna antecipadamente se:
        - o bot for parado (running = False);
        - o envio for pausado (/pause).
        """
        deadline = time.monotonic() + self.state.interval
        while time.monotonic() < deadline:
            if not self.state.running or self.state.paused:
                return
            await asyncio.sleep(min(0.5, max(0.0, deadline - time.monotonic())))

    async def sender_loop(self):
        """Loop principal: espera o intervalo e envia a próxima foto."""
        while self.state.running:
            if self.state.paused:
                await asyncio.sleep(0.5)
                continue
            await self.wait_interval()
            if not self.state.running:
                break
            if self.state.paused:
                continue
            await self.safe_send_next()

    def ensure_sender(self):
        """Garante que o loop de envio esteja rodando."""
        if not self.state.running:
            self.state.running = True
            if self.state.start_time is None:
                self.state.start_time = datetime.now()
        if self.sender_task is None or self.sender_task.done():
            self.sender_task = asyncio.create_task(self.sender_loop())


# Instância global do manager (acessada pelos handlers)
bot_manager = BotManager()


# ---------------------------------------------------------------------------
# 5. Handlers dos comandos (todos exigem canal)
# ---------------------------------------------------------------------------


def channel_from_update(update):
    """
    Verifica se a atualização é de um canal. Se for, guarda o canal
    e a instância do Bot. Retorna True se for canal, False caso contrário.
    """
    chat = update.effective_chat if update is not None else None
    if chat is None or getattr(chat, "type", None) != "channel":
        return False
    bot_manager.set_channel(chat)
    bot = update.get_bot() if update is not None else None
    if bot is not None:
        bot_manager.bind_bot(bot)
    return True


def channel_only(func):
    """
    Decorator: se a atualização não for de um canal,
    responde com a mensagem padrão de privado e não executa o handler.
    """
    @functools.wraps(func)
    async def wrapper(update, context):
        if not channel_from_update(update):
            await update.message.reply_text(PRIVATE_MESSAGE)
            return
        return await func(update, context)
    return wrapper


async def handle_private(update, context):
    """Qualquer mensagem em conversa privada recebe a mensagem padrão."""
    await update.message.reply_text(PRIVATE_MESSAGE)


async def handle_channel_message(update, context):
    """
    Handler para mensagens de canal que não são comandos.
    Serve para detectar/armazenar o canal e a instância do bot.
    """
    chat = update.effective_chat
    if chat is not None and getattr(chat, "type", None) == "channel":
        bot_manager.set_channel(chat)
        bot = update.get_bot()
        if bot is not None:
            bot_manager.bind_bot(bot)


HELP_TEXT = """Comandos disponíveis (30):

/start ou /iniciar — Inicia o envio automático de fotos a cada 10 segundos (ou o intervalo definido).
/stop ou /parar — Para completamente o envio automático.
/status — Mostra se o bot está ativo, quantas fotos já enviou e há quanto tempo está rodando.
/help ou /ajuda — Mostra esta lista completa de todos os comandos.
/fonte — Mostra de qual site veio a última foto enviada.
/proxima — Força o envio da próxima foto imediatamente (sem esperar o intervalo).
/intervalo [segundos] — Altera o tempo entre envios (ex: /intervalo 15). Padrão é 10 segundos.
/soles — Ativa modo exclusivo de fotos de sola (soles).
/heels — Ativa modo exclusivo de fotos com salto alto.
/dirty — Ativa modo de pés sujos / dirty feet.
/clean — Ativa modo de pés limpos / clean feet.
/celebrity — Prioriza fotos de celebridades (WikiFeet etc.).
/amateur — Prioriza fotos de amadoras.
/aleatorio — Volta para o modo aleatório (todas as fontes).
/pause — Pausa temporariamente o envio (mantém o estado).
/resume — Retoma o envio após o /pause.
/stats — Mostra estatísticas detalhadas (total de fotos, fontes mais usadas, tempo online).
/blacklist [site] — Bloqueia temporariamente uma fonte (ex: /blacklist pornhub).
/whitelist — Remove todos os bloqueios de fontes.
/qualidade [baixa/media/alta] — Define a qualidade preferida das imagens.
/legenda [texto] — Define uma legenda personalizada que será enviada junto com as fotos.
/canalinfo — Mostra informações do canal atual (ID, nome, membros se possível).
/ping — Testa se o bot está online e responde com o tempo de resposta.
/restart — Reinicia o sistema de envio (limpa cache e recomeça).
/log — Mostra as últimas 10 ações do bot (para debug).
/admin — Lista os administradores do canal.
/mute — Silencia as mensagens de status do bot no canal.
/unmute — Volta a mostrar as mensagens de status.
/tema [nome] — Muda o tema das fotos (ex: /tema meias, /tema descalço, /tema óleo).
/randomsource — Força o bot a escolher uma fonte completamente aleatória na próxima foto.

Observações:
- Este bot só funciona em canais. Em conversas privadas, responde com a mensagem padrão.
"""


# ------------------- /start ou /iniciar -------------------

@channel_only
async def h_start(update, context):
    bm = bot_manager
    if bm.sender_task is not None and not bm.sender_task.done() and bm.state.running:
        await bm.send_status("⚠️ Envio automático já está ativo.")
        return
    bm.ensure_sender()
    await bm.send_status("✅ Envio automático ativado. Fotos a cada %s segundos." % bm.state.interval)


# ------------------- /stop ou /parar -------------------

@channel_only
async def h_stop(update, context):
    bm = bot_manager
    if bm.state.running:
        bm.state.running = False
        if bm.sender_task is not None:
            bm.sender_task.cancel()
            bm.sender_task = None
    await bm.send_status("⏹ Envio automático parado.")


# ------------------- /status -------------------

@channel_only
async def h_status(update, context):
    bm = bot_manager
    if bm.state.running:
        await bm.send_status(
            "✅ Bot ativo | Fotos enviadas: %s | Tempo online: %s"
            % (bm.state.sent_count, format_uptime(bm.state.start_time))
        )
    else:
        await bm.send_status("❌ Bot inativo. Use /start para iniciar o envio automático.")


# ------------------- /help ou /ajuda -------------------

@channel_only
async def h_help(update, context):
    await bot_manager.send_status(HELP_TEXT)


# ------------------- /fonte -------------------

@channel_only
async def h_fonte(update, context):
    bm = bot_manager
    if bm.state.last_source:
        await bm.send_status("📍 Última foto veio da fonte: %s" % bm.state.last_source)
    else:
        await bm.send_status("Ainda não há fotos enviadas.")


# ------------------- /proxima -------------------

@channel_only
async def h_proxima(update, context):
    bm = bot_manager
    # Cria uma task para não bloquear a resposta do comando
    asyncio.create_task(bm.safe_send_next())
    await bm.send_status("⏩ Enviando próxima foto imediatamente...")


# ------------------- /intervalo -------------------

@channel_only
async def h_intervalo(update, context):
    bm = bot_manager
    args = context.args
    if not args:
        await bm.send_status("Intervalo atual: %s segundos. Use /intervalo [segundos]." % bm.state.interval)
        return
    try:
        value = int(args[0])
    except ValueError:
        await bm.send_status("❌ Valor inválido. Use /intervalo [segundos] com um número inteiro.")
        return
    if value <= 0:
        await bm.send_status("❌ O intervalo deve ser maior que zero.")
        return
    bm.state.interval = value
    await bm.send_status("✅ Intervalo definido para %s segundos." % value)


# ------------------- /soles -------------------

@channel_only
async def h_soles(update, context):
    bm = bot_manager
    bm.state.exclusive_mode = "soles"
    await bm.send_status("✅ Modo exclusivo ativado: apenas fotos de sole(s) (soles).")


# ------------------- /heels -------------------

@channel_only
async def h_heels(update, context):
    bm = bot_manager
    bm.state.exclusive_mode = "heels"
    await bm.send_status("✅ Modo exclusivo ativado: apenas fotos com salto alto (heels).")


# ------------------- /dirty -------------------

@channel_only
async def h_dirty(update, context):
    bm = bot_manager
    bm.state.exclusive_mode = "dirty"
    await bm.send_status("✅ Modo exclusivo ativado: apenas fotos de pés sujos (dirty feet).")


# ------------------- /clean -------------------

@channel_only
async def h_clean(update, context):
    bm = bot_manager
    bm.state.exclusive_mode = "clean"
    await bm.send_status("✅ Modo exclusivo ativado: apenas fotos de pés limpos (clean feet).")


# ------------------- /celebrity -------------------

@channel_only
async def h_celebrity(update, context):
    bm = bot_manager
    bm.state.priority_mode = "celebrity"
    await bm.send_status("✅ Prioridade ativada para fotos de celebridades (WikiFeet etc.).")


# ------------------- /amateur -------------------

@channel_only
async def h_amateur(update, context):
    bm = bot_manager
    bm.state.priority_mode = "amateur"
    await bm.send_status("✅ Prioridade ativada para fotos de amadoras.")


# ------------------- /aleatorio -------------------

@channel_only
async def h_aleatorio(update, context):
    bm = bot_manager
    bm.state.exclusive_mode = None
    bm.state.priority_mode = None
    bm.state.random_mode = True
    await bm.send_status("✅ Modo aleatório ativado (todas as fontes).")


# ------------------- /pause -------------------

@channel_only
async def h_pause(update, context):
    bm = bot_manager
    bm.state.paused = True
    await bm.send_status("⏸ Envio pausado. Use /resume para retomar.")


# ------------------- /resume -------------------

@channel_only
async def h_resume(update, context):
    bm = bot_manager
    bm.state.paused = False
    await bm.send_status("▶️ Envio retomado.")


# ------------------- /stats -------------------

@channel_only
async def h_stats(update, context):
    bm = bot_manager
    lines = []
    lines.append("📊 Estatísticas detalhadas")
    lines.append("Total de fotos enviadas: %s" % bm.state.sent_count)
    if bm.state.source_usage:
        top = sorted(bm.state.source_usage.items(), key=lambda kv: kv[1], reverse=True)[:5]
        lines.append("Fontes mais usadas: " + ", ".join(
            "%s (%s)" % (n, c) for n, c in top))
    else:
        lines.append("Fontes mais usadas: nenhuma")
    lines.append("Tempo online: %s" % format_uptime(bm.state.start_time))
    await bm.send_status("\n".join(lines))


# ------------------- /blacklist -------------------

@channel_only
async def h_blacklist(update, context):
    bm = bot_manager
    args = context.args
    if not args:
        await bm.send_status("❌ Uso: /blacklist [site]")
        return
    name = args[0].strip()
    # Remove prefixos comuns
    for prefix in ("@", "#", "/"):
        if name.startswith(prefix):
            name = name[len(prefix):]
    name = name.lower()
    bm.state.blacklist.add(name)
    await bm.send_status("🚫 Fonte '%s' bloqueada temporariamente." % name)


# ------------------- /whitelist -------------------

@channel_only
async def h_whitelist(update, context):
    bm = bot_manager
    bm.state.blacklist.clear()
    await bm.send_status("✅ Todos os bloqueios de fontes removidos.")


# ------------------- /qualidade -------------------

@channel_only
async def h_qualidade(update, context):
    bm = bot_manager
    args = context.args
    if not args:
        await bm.send_status("Qualidade atual: %s" % bm.state.quality)
        return
    q = args[0].lower()
    if q in ("baixa", "media", "alta"):
        bm.state.quality = q
        await bm.send_status("✅ Qualidade definida: %s" % q)
    else:
        await bm.send_status("❌ Qualidade inválida. Use baixa, media ou alta.")


# ------------------- /legenda -------------------

@channel_only
async def h_legenda(update, context):
    bm = bot_manager
    args = context.args
    if not args:
        current = bm.state.caption if bm.state.caption else "(padrão: 🦶 Feet — fonte)"
        await bm.send_status("Legenda atual: %s" % current)
        return
    bm.state.caption = " ".join(args)
    await bm.send_status("✅ Legenda personalizada definida.")


# ------------------- /canalinfo -------------------

@channel_only
async def h_canalinfo(update, context):
    bm = bot_manager
    try:
        chat = await bm.bot.get_chat(chat_id=bm.channel_id)
        member_count = getattr(chat, "member_count", None)
        text = "ID do canal: %s\nNome: %s\nMembros: %s" % (
            chat.id,
            chat.title or "sem nome",
            member_count if member_count is not None else "n/a",
        )
        await bm.send_status(text)
    except Exception as e:
        await bm.send_status("❌ Erro ao obter informações do canal: %s" % e)


# ------------------- /ping -------------------

@channel_only
async def h_ping(update, context):
    bm = bot_manager
    try:
        t0 = time.monotonic()
        me = await bm.bot.get_me()
        dt = (time.monotonic() - t0) * 1000
        name = me.username if me.username else (me.first_name or "sem nome")
        await bm.send_status("🏓 Bot online. Resposta em %.0f ms. Usuário: @%s" % (dt, name))
    except Exception as e:
        await bm.send_status("❌ Bot offline: %s" % e)


# ------------------- /restart -------------------

@channel_only
async def h_restart(update, context):
    bm = bot_manager
    # Limpa o cache
    bm.state.cache.clear()
    # Para o loop atual e recomeça
    if bm.state.running:
        bm.state.running = False
        if bm.sender_task is not None:
            bm.sender_task.cancel()
            bm.sender_task = None
    bm.ensure_sender()
    await bm.send_status("🔄 Sistema reiniciado: cache limpo e envio recomeçado.")


# ------------------- /log -------------------

@channel_only
async def h_log(update, context):
    bm = bot_manager
    log = bm.state.log[-10:]
    text = "\n".join(log) if log else "Nenhuma ação registrada."
    await bm.send_status(text)


# ------------------- /admin -------------------

@channel_only
async def h_admin(update, context):
    bm = bot_manager
    try:
        members = await bm.bot.get_chat_administrators(chat_id=bm.channel_id)
        names = []
        for m in members:
            u = m.user
            if u is None:
                continue
            nm = u.username or u.first_name or str(u.id)
            names.append(nm)
        text = "\n".join(names) if names else "Nenhum administrador encontrado."
        await bm.send_status(text)
    except Exception as e:
        await bm.send_status("❌ Erro ao obter administradores: %s" % e)


# ------------------- /mute -------------------

@channel_only
async def h_mute(update, context):
    bm = bot_manager
    bm.state.muted = True
    await bm.send_status("🔇 Mensagens de status silenciadas.")


# ------------------- /unmute -------------------

@channel_only
async def h_unmute(update, context):
    bm = bot_manager
    bm.state.muted = False
    await bm.send_status("🔊 Mensagens de status ativadas.")


# ------------------- /tema -------------------

@channel_only
async def h_tema(update, context):
    bm = bot_manager
    args = context.args
    if not args:
        current = bm.state.theme if bm.state.theme else "(padrão)"
        await bm.send_status("Tema atual: %s" % current)
        return
    bm.state.theme = args[0]
    await bm.send_status("✅ Tema definido: %s" % bm.state.theme)


# ------------------- /randomsource -------------------

@channel_only
async def h_randomsource(update, context):
    bm = bot_manager
    bm.state.random_next_source = True
    await bm.send_status("🎲 Próxima foto usará uma fonte completamente aleatória.")


# ---------------------------------------------------------------------------
# 6. Registro dos comandos e inicialização
# ---------------------------------------------------------------------------

def build_app():
    """Cria a Application do bot e registra todos os handlers."""
    app = ApplicationBuilder().token(TOKEN).build()

    # 1) Qualquer mensagem em conversa privada recebe a mensagem padrão.
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE, handle_private))

    # 2) Comandos (30 comandos, com aliases)
    command_specs = [
        (["start", "iniciar"], h_start),
        (["stop", "parar"], h_stop),
        (["status"], h_status),
        (["help", "ajuda"], h_help),
        (["fonte"], h_fonte),
        (["proxima"], h_proxima),
        (["intervalo"], h_intervalo),
        (["soles"], h_soles),
        (["heels"], h_heels),
        (["dirty"], h_dirty),
        (["clean"], h_clean),
        (["celebrity"], h_celebrity),
        (["amateur"], h_amateur),
        (["aleatorio"], h_aleatorio),
        (["pause"], h_pause),
        (["resume"], h_resume),
        (["stats"], h_stats),
        (["blacklist"], h_blacklist),
        (["whitelist"], h_whitelist),
        (["qualidade"], h_qualidade),
        (["legenda"], h_legenda),
        (["canalinfo"], h_canalinfo),
        (["ping"], h_ping),
        (["restart"], h_restart),
        (["log"], h_log),
        (["admin"], h_admin),
        (["mute"], h_mute),
        (["unmute"], h_unmute),
        (["tema"], h_tema),
        (["randomsource"], h_randomsource),
    ]
    for cmds, cb in command_specs:
        app.add_handler(CommandHandler(cmds, cb))

    # 3) Mensagens de canal que não são comandos (serve para detectar o canal)
    app.add_handler(MessageHandler(filters.ChatType.CHANNEL, handle_channel_message))

    return app


async def main():
    if not TOKEN:
        raise SystemExit(
            "ERRO: defina a variável de ambiente TELEGRAM_TOKEN com o token do bot."
        )
    app = build_app()
    await app.run_polling()


if __name__ == "__main__":
    asyncio.run(main())
