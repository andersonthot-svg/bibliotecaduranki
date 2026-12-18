"""Biblioteca Duranki - servidor local (somente biblioteca padrão do Python).

Criado por Francisco Anderson Ferreira Mendes - andersonthot@gmail.com - (85) 98962-5841
"""
import hashlib
import hmac
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time
import wave
import re
import sqlite3
import sys
import threading
import webbrowser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote, quote

# Pasta onde o .exe está (dados ficam ao lado dele)
if getattr(sys, "frozen", False):
    BASE = os.path.dirname(sys.executable)
    WEB = os.path.join(sys._MEIPASS, "web")
else:
    BASE = os.path.dirname(os.path.abspath(__file__))
    WEB = os.path.join(BASE, "web")

# Onde ficam os dados (banco, livros, capas, config). Por padrão, ao lado do programa;
# no Linux o instalador define DURANKI_DADOS=~/.local/share/biblioteca-duranki.
DADOS = os.environ.get("DURANKI_DADOS") or BASE
os.makedirs(DADOS, exist_ok=True)
CONFIG_PATH = os.path.join(DADOS, "config.json")
DEFAULT_CONFIG = {"porta": 8765, "pasta_livros": "livro"}


def carregar_config():
    if not os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, indent=2, ensure_ascii=False)
    with open(CONFIG_PATH, encoding="utf-8") as f:
        cfg = {**DEFAULT_CONFIG, **json.load(f)}
    return cfg


CFG = carregar_config()
PASTA = CFG["pasta_livros"]
if not os.path.isabs(PASTA):
    PASTA = os.path.join(DADOS, PASTA)
os.makedirs(PASTA, exist_ok=True)
CAPAS = os.path.join(DADOS, "capas")
os.makedirs(CAPAS, exist_ok=True)
AUDIOBOOKS = os.path.join(DADOS, "audiobooks")
os.makedirs(AUDIOBOOKS, exist_ok=True)
DB_PATH = os.path.join(DADOS, "biblioteca.db")
ULTIMO_PING = [time.time(), False]   # usado pelo encerramento automático
LOCK = threading.Lock()


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def hash_senha(senha, salt_hex):
    return hashlib.pbkdf2_hmac("sha256", senha.encode("utf-8"), bytes.fromhex(salt_hex), 200_000).hex()


def criar_sessao(usuario_id):
    token = secrets.token_urlsafe(32)
    with db() as con:
        con.execute("INSERT INTO sessoes (token, usuario_id, criado_em) VALUES (?,?,?)", (token, usuario_id, int(time.time())))
    return token


def iniciar_db():
    with db() as con:
        con.execute(
            """CREATE TABLE IF NOT EXISTS usuarios (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nome TEXT NOT NULL,
                login TEXT NOT NULL UNIQUE,
                salt TEXT NOT NULL,
                senha_hash TEXT NOT NULL,
                criado_em TEXT DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        con.execute(
            """CREATE TABLE IF NOT EXISTS sessoes (
                token TEXT PRIMARY KEY,
                usuario_id INTEGER NOT NULL,
                criado_em INTEGER NOT NULL
            )"""
        )
        con.execute("DELETE FROM sessoes WHERE criado_em < ?", (int(time.time()) - 30 * 86400,))
        con.execute(
            """CREATE TABLE IF NOT EXISTS marcas (
                usuario_id INTEGER NOT NULL,
                livro_id INTEGER NOT NULL,
                dados TEXT NOT NULL,
                atualizado INTEGER NOT NULL,
                PRIMARY KEY (usuario_id, livro_id)
            )"""
        )
        con.execute(
            """CREATE TABLE IF NOT EXISTS progresso (
                usuario_id INTEGER NOT NULL,
                livro_id INTEGER NOT NULL,
                pagina INTEGER NOT NULL DEFAULT 0,
                total INTEGER NOT NULL DEFAULT 0,
                atualizado INTEGER NOT NULL,
                PRIMARY KEY (usuario_id, livro_id)
            )"""
        )
        con.execute(
            """CREATE TABLE IF NOT EXISTS livros (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                titulo TEXT NOT NULL,
                autor TEXT DEFAULT '',
                categoria TEXT DEFAULT '',
                arquivo TEXT NOT NULL UNIQUE,
                criado_em TEXT DEFAULT CURRENT_TIMESTAMP
            )"""
        )


def nome_seguro(nome):
    nome = os.path.basename(nome)
    nome = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", nome).strip()
    return nome or "livro.pdf"


def sincronizar():
    """Adiciona ao banco os PDFs que estão na pasta mas ainda não foram cadastrados."""
    novos = 0
    with LOCK, db() as con:
        existentes = {r["arquivo"] for r in con.execute("SELECT arquivo FROM livros")}
        for nome in sorted(os.listdir(PASTA)):
            if nome.lower().endswith(".pdf") and nome not in existentes:
                titulo = os.path.splitext(nome)[0].replace("_", " ")
                con.execute("INSERT INTO livros (titulo, arquivo) VALUES (?, ?)", (titulo, nome))
                novos += 1
    return novos


# ---------------- Audiobook (voz do sistema + ffmpeg) ----------------
JOBS = {}   # (usuario_id, livro_id) -> estado da geração
ESPEAK_VOZES = {"pt": "pt-br", "en": "en-us", "es": "es", "fr": "fr", "de": "de", "it": "it", "ru": "ru", "ja": "ja", "zh": "cmn", "ar": "ar"}
CULTURAS = {"pt": "pt-BR", "en": "en-US", "es": "es-ES", "fr": "fr-FR", "de": "de-DE", "it": "it-IT", "ru": "ru-RU", "ja": "ja-JP", "zh": "zh-CN", "ar": "ar-SA"}


class Cancelado(Exception):
    pass


def achar_ffmpeg():
    nome = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    for pasta in (DADOS, BASE):
        c = os.path.join(pasta, nome)
        if os.path.isfile(c):
            return c
    return shutil.which("ffmpeg")


def motor_tts():
    if os.name == "nt":
        return "windows"
    for nome in ("espeak-ng", "espeak"):
        if shutil.which(nome):
            return nome
    return None


def capacidades_audiobook():
    motor = motor_tts()
    ff = achar_ffmpeg()
    return {
        "motor": motor,
        "ffmpeg": bool(ff),
        "dica_motor": ("Instale um sintetizador de voz: no Ubuntu, rode  sudo apt install espeak-ng  e abra o programa de novo."
                       if os.name != "nt" else "Não foi possível usar a voz do Windows."),
        "dica_ffmpeg": ("O ffmpeg é necessário para MP3 e MP4. No Ubuntu: sudo apt install ffmpeg. No Windows: winget install Gyan.FFmpeg "
                        "(ou coloque o ffmpeg.exe na pasta do programa). Enquanto isso, você pode gerar em WAV."),
    }


def _sem_janela():
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$cult = $env:DURANKI_CULTURA
$voz = $s.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -eq $cult } | Select-Object -First 1
if (-not $voz) { $voz = $s.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.TwoLetterISOLanguageName -eq $cult.Substring(0,2) } | Select-Object -First 1 }
if (-not $voz) { exit 3 }
$s.SelectVoice($voz.VoiceInfo.Name)
$s.Rate = [int]$env:DURANKI_RATE
$s.SetOutputToWaveFile($env:DURANKI_SAIDA)
$s.Speak([IO.File]::ReadAllText($env:DURANKI_TEXTO, [Text.Encoding]::UTF8))
$s.Dispose()
"""


def sintetizar(texto, idioma, vel, saida_wav, tmp):
    """Gera um WAV com a voz do sistema. Lança RuntimeError com mensagem clara em caso de falha."""
    txt = os.path.join(tmp, "texto.txt")
    with open(txt, "w", encoding="utf-8") as f:
        f.write(texto)
    motor = motor_tts()
    if motor == "windows":
        ps = os.path.join(tmp, "voz.ps1")
        with open(ps, "w", encoding="utf-8-sig") as f:
            f.write(PS_SCRIPT)
        env = dict(os.environ, DURANKI_CULTURA=CULTURAS.get(idioma, "pt-BR"), DURANKI_SAIDA=saida_wav,
                   DURANKI_TEXTO=txt, DURANKI_RATE=str(max(-10, min(10, round((vel - 1) * 10)))))
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps],
                           env=env, capture_output=True, text=True, **_sem_janela())
        if r.returncode == 3:
            raise RuntimeError("O Windows não tem uma voz instalada para este idioma. Instale em Configurações > Hora e idioma > Fala.")
        if r.returncode != 0:
            raise RuntimeError("Falha na voz do Windows: " + (r.stderr or r.stdout)[-300:])
    elif motor:
        cmd = [motor, "-v", ESPEAK_VOZES.get(idioma, "pt-br"), "-s", str(int(175 * vel)), "-w", saida_wav, "-f", txt]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError("Falha no espeak: " + (r.stderr or r.stdout)[-300:])
    else:
        raise RuntimeError(capacidades_audiobook()["dica_motor"])
    if not os.path.isfile(saida_wav) or os.path.getsize(saida_wav) < 100:
        raise RuntimeError("A voz não gerou áudio para esta página.")


def juntar_wavs(arquivos, destino, pausa=0.6):
    with wave.open(arquivos[0], "rb") as w0:
        params = w0.getparams()
    silencio = b"\x00" * (int(params.framerate * pausa) * params.sampwidth * params.nchannels)
    with wave.open(destino, "wb") as out:
        out.setparams(params)
        for i, arq in enumerate(arquivos):
            with wave.open(arq, "rb") as w:
                if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (params.nchannels, params.sampwidth, params.framerate):
                    raise RuntimeError("Os trechos de áudio têm formatos diferentes.")
                out.writeframes(w.readframes(w.getnframes()))
            if i < len(arquivos) - 1:
                out.writeframes(silencio)


def _ffmpeg(ff, args):
    r = subprocess.run([ff, "-y", "-hide_banner", "-loglevel", "error"] + args, capture_output=True, text=True, **_sem_janela())
    if r.returncode != 0:
        raise RuntimeError("Falha ao codificar com o ffmpeg: " + (r.stderr or "")[-300:])


def codificar(ff, wav, fmt, capa, destino, titulo, autor):
    meta = ["-metadata", "title=" + titulo] + (["-metadata", "artist=" + autor] if autor else [])
    if fmt == "mp4":
        if not capa:
            raise RuntimeError("Não encontrei a capa do livro para montar o vídeo.")
        _ffmpeg(ff, ["-loop", "1", "-framerate", "2", "-i", capa, "-i", wav,
                     "-vf", "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2:color=0x1d1814,format=yuv420p",
                     "-c:v", "libx264", "-tune", "stillimage", "-r", "2", "-c:a", "aac", "-b:a", "128k",
                     "-shortest", "-movflags", "+faststart"] + meta + [destino])
    elif fmt == "mp3":
        try:
            if not capa:
                raise RuntimeError("sem capa")
            _ffmpeg(ff, ["-i", wav, "-i", capa, "-map", "0:a", "-map", "1:v", "-c:a", "libmp3lame", "-q:a", "4",
                         "-c:v", "mjpeg", "-id3v2_version", "3", "-metadata:s:v", "title=Capa",
                         "-metadata:s:v", "comment=Cover (front)"] + meta + [destino])
        except RuntimeError:
            _ffmpeg(ff, ["-i", wav, "-c:a", "libmp3lame", "-q:a", "4"] + meta + [destino])


def tarefa_audiobook(chave, livro_id, titulo, autor, itens, idioma, vel, fmt):
    job = JOBS[chave]
    tmp = tempfile.mkdtemp(prefix="duranki_")
    try:
        wavs = []
        for i, (n, texto) in enumerate(itens):
            if job["cancelar"]:
                raise Cancelado()
            job["mensagem"] = f"Narrando a página {n + 1}… ({i + 1}/{len(itens)})"
            pasta = os.path.join(tmp, f"p{i}")
            os.makedirs(pasta)
            saida = os.path.join(tmp, f"p{i}.wav")
            sintetizar(texto, idioma, vel, saida, pasta)
            wavs.append(saida)
            job["feito"] = i + 1
        if job["cancelar"]:
            raise Cancelado()
        job["mensagem"] = "Juntando o áudio…"
        completo = os.path.join(tmp, "completo.wav")
        juntar_wavs(wavs, completo)
        base = re.sub(r"[^\w\- ]+", "_", titulo, flags=re.UNICODE).strip()[:60] or "audiobook"
        nome = f"{base} ({livro_id}).{fmt}"
        destino = os.path.join(AUDIOBOOKS, nome)
        if fmt == "wav":
            shutil.copyfile(completo, destino)
        else:
            job["mensagem"] = "Codificando " + fmt.upper() + "…"
            capa = os.path.join(CAPAS, f"{livro_id}.jpg")
            codificar(achar_ffmpeg(), completo, fmt, capa if os.path.isfile(capa) else None, destino, titulo, autor)
        job.update(estado="pronto", arquivo=nome, mensagem="Audiobook pronto!")
    except Cancelado:
        job.update(estado="cancelado", mensagem="Geração cancelada.")
    except Exception as e:   # noqa: BLE001 - qualquer falha vira mensagem para o usuário
        job.update(estado="erro", mensagem=str(e))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, status=200, cookie=None):
        dados = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(dados)))
        self.end_headers()
        self.wfile.write(dados)

    def _usuario(self):
        """Usuário logado (a partir do cookie de sessão) ou None."""
        c = SimpleCookie(self.headers.get("Cookie", ""))
        if "sessao" not in c:
            return None
        with db() as con:
            r = con.execute(
                "SELECT u.id, u.nome, u.login FROM sessoes s JOIN usuarios u ON u.id = s.usuario_id WHERE s.token=?",
                (c["sessao"].value,),
            ).fetchone()
        return dict(r) if r else None

    def _corpo_json(self, limite=20000):
        try:
            tam = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(tam).decode("utf-8")) if 0 < tam < limite else {}
        except (ValueError, UnicodeDecodeError):
            return {}

    @staticmethod
    def _cookie_sessao(token, max_age=30 * 86400):
        return f"sessao={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}"

    def _arquivo(self, caminho, tipo):
        try:
            tam = os.path.getsize(caminho)
            self.send_response(200)
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(tam))
            self.end_headers()
            with open(caminho, "rb") as f:
                while chunk := f.read(65536):
                    self.wfile.write(chunk)
        except FileNotFoundError:
            self._json({"erro": "não encontrado"}, 404)

    def _baixar(self, caminho, tipo, nome):
        try:
            tam = os.path.getsize(caminho)
            self.send_response(200)
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(tam))
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(nome))
            self.end_headers()
            with open(caminho, "rb") as f:
                while chunk := f.read(65536):
                    self.wfile.write(chunk)
        except FileNotFoundError:
            self._json({"erro": "não encontrado"}, 404)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path in ("/", "/index.html"):
            return self._arquivo(os.path.join(WEB, "index.html"), "text/html; charset=utf-8")
        if url.path == "/leitor":
            return self._arquivo(os.path.join(WEB, "leitor.html"), "text/html; charset=utf-8")
        if url.path == "/fundo.jpg":
            return self._arquivo(os.path.join(WEB, "fundo.jpg"), "image/jpeg")
        if url.path == "/api/ping":
            ULTIMO_PING[0] = time.time()
            ULTIMO_PING[1] = True
            return self._json({"ok": True})
        if url.path == "/api/eu":
            u = self._usuario()
            return self._json({"nome": u["nome"], "login": u["login"]}) if u else self._json({"erro": "não autenticado"}, 401)
        u = self._usuario()
        if not u:
            return self._json({"erro": "não autenticado"}, 401)
        m = re.fullmatch(r"/api/marcas/(\d+)", url.path)
        if m:
            with db() as con:
                r = con.execute("SELECT dados FROM marcas WHERE usuario_id=? AND livro_id=?", (u["id"], int(m.group(1)))).fetchone()
            try:
                return self._json({"marcas": json.loads(r["dados"]) if r else []})
            except ValueError:
                return self._json({"marcas": []})
        if url.path == "/api/audiobook/capacidades":
            return self._json(capacidades_audiobook())
        m = re.fullmatch(r"/api/audiobook/(\d+)/estado", url.path)
        if m:
            job = JOBS.get((u["id"], int(m.group(1))))
            return self._json({k: v for k, v in job.items() if k != "cancelar"} if job else {"estado": "nenhum"})
        m = re.fullmatch(r"/audiobooks/([^/]+)", url.path)
        if m:
            nome = os.path.basename(unquote(m.group(1)))
            caminho = os.path.join(AUDIOBOOKS, nome)
            if not os.path.isfile(caminho):
                return self._json({"erro": "arquivo não encontrado"}, 404)
            tipo = {".mp4": "video/mp4", ".mp3": "audio/mpeg", ".wav": "audio/wav"}.get(os.path.splitext(nome)[1].lower(), "application/octet-stream")
            return self._baixar(caminho, tipo, nome)
        if url.path == "/api/livros":
            q = parse_qs(url.query).get("q", [""])[0].strip().lower()
            with db() as con:
                linhas = [dict(r) for r in con.execute("SELECT * FROM livros ORDER BY titulo COLLATE NOCASE")]
                prog = {r["livro_id"]: (r["pagina"], r["total"]) for r in con.execute(
                    "SELECT livro_id, pagina, total FROM progresso WHERE usuario_id=?", (u["id"],))}
            for l in linhas:
                cp = os.path.join(CAPAS, f"{l['id']}.jpg")
                l["tem_capa"] = int(os.path.getmtime(cp)) if os.path.exists(cp) else 0
                l["pagina"], l["total_paginas"] = prog.get(l["id"], (0, 0))
            if q:
                linhas = [l for l in linhas if q in (l["titulo"] + " " + l["autor"] + " " + l["categoria"]).lower()]
            return self._json(linhas)
        m = re.fullmatch(r"/capa/(\d+)", url.path)
        if m:
            return self._arquivo(os.path.join(CAPAS, m.group(1) + ".jpg"), "image/jpeg")
        m = re.fullmatch(r"/pdf/(\d+)", url.path)
        if m:
            with db() as con:
                r = con.execute("SELECT arquivo FROM livros WHERE id=?", (m.group(1),)).fetchone()
            if not r:
                return self._json({"erro": "livro não encontrado"}, 404)
            return self._arquivo(os.path.join(PASTA, r["arquivo"]), "application/pdf")
        self._json({"erro": "não encontrado"}, 404)

    def do_POST(self):
        url = urlparse(self.path)
        if url.path == "/api/cadastro":
            d = self._corpo_json()
            nome = str(d.get("nome") or "").strip()
            login = str(d.get("login") or "").strip().lower()
            senha = str(d.get("senha") or "")
            if not nome or len(nome) > 80:
                return self._json({"erro": "Informe seu nome."}, 400)
            if not re.fullmatch(r"[a-z0-9._-]{3,30}", login):
                return self._json({"erro": "O login deve ter de 3 a 30 caracteres (letras, números, ponto, hífen ou sublinhado)."}, 400)
            if len(senha) < 6:
                return self._json({"erro": "A senha deve ter pelo menos 6 caracteres."}, 400)
            salt = secrets.token_hex(16)
            try:
                with LOCK, db() as con:
                    cur = con.execute(
                        "INSERT INTO usuarios (nome, login, salt, senha_hash) VALUES (?,?,?,?)",
                        (nome, login, salt, hash_senha(senha, salt)),
                    )
            except sqlite3.IntegrityError:
                return self._json({"erro": "Esse login já existe."}, 409)
            token = criar_sessao(cur.lastrowid)
            return self._json({"nome": nome, "login": login}, 201, cookie=self._cookie_sessao(token))
        if url.path == "/api/login":
            d = self._corpo_json()
            login = str(d.get("login") or "").strip().lower()
            senha = str(d.get("senha") or "")
            with db() as con:
                u = con.execute("SELECT * FROM usuarios WHERE login=?", (login,)).fetchone()
            if not u or not hmac.compare_digest(hash_senha(senha, u["salt"]), u["senha_hash"]):
                time.sleep(0.6)   # atrasa tentativas erradas
                return self._json({"erro": "Login ou senha incorretos."}, 401)
            token = criar_sessao(u["id"])
            return self._json({"nome": u["nome"], "login": u["login"]}, 200, cookie=self._cookie_sessao(token))
        if url.path == "/api/logout":
            c = SimpleCookie(self.headers.get("Cookie", ""))
            if "sessao" in c:
                with db() as con:
                    con.execute("DELETE FROM sessoes WHERE token=?", (c["sessao"].value,))
            return self._json({"ok": True}, 200, cookie=self._cookie_sessao("", 0))
        u = self._usuario()
        if not u:
            return self._json({"erro": "não autenticado"}, 401)
        m = re.fullmatch(r"/api/marcas/(\d+)", url.path)
        if m:
            d = self._corpo_json(3_000_000)
            lista = d.get("marcas")
            if not isinstance(lista, list) or len(lista) > 20000:
                return self._json({"erro": "dados inválidos"}, 400)
            with LOCK, db() as con:
                con.execute(
                    "INSERT INTO marcas (usuario_id, livro_id, dados, atualizado) VALUES (?,?,?,?) "
                    "ON CONFLICT(usuario_id, livro_id) DO UPDATE SET dados=excluded.dados, atualizado=excluded.atualizado",
                    (u["id"], int(m.group(1)), json.dumps(lista, ensure_ascii=False), int(time.time())),
                )
            return self._json({"ok": True})
        m = re.fullmatch(r"/api/audiobook/(\d+)/cancelar", url.path)
        if m:
            job = JOBS.get((u["id"], int(m.group(1))))
            if job and job.get("estado") == "gerando":
                job["cancelar"] = True
            return self._json({"ok": True})
        m = re.fullmatch(r"/api/audiobook/(\d+)", url.path)
        if m:
            livro_id = int(m.group(1))
            d = self._corpo_json(40_000_000)
            paginas = d.get("paginas")
            if not isinstance(paginas, list) or not any(isinstance(t, str) and t.strip() for t in paginas):
                return self._json({"erro": "Não há texto para narrar neste PDF (parece escaneado)."}, 400)
            cap = capacidades_audiobook()
            fmt = d.get("formato", "mp4")
            if fmt not in ("mp4", "mp3", "wav"):
                return self._json({"erro": "formato inválido"}, 400)
            if not cap["motor"]:
                return self._json({"erro": cap["dica_motor"]}, 400)
            if fmt != "wav" and not cap["ffmpeg"]:
                return self._json({"erro": cap["dica_ffmpeg"]}, 400)
            chave = (u["id"], livro_id)
            if JOBS.get(chave, {}).get("estado") == "gerando":
                return self._json({"erro": "Já existe um audiobook sendo gerado para este livro."}, 409)
            with db() as con:
                r = con.execute("SELECT titulo, autor FROM livros WHERE id=?", (livro_id,)).fetchone()
            if not r:
                return self._json({"erro": "livro não encontrado"}, 404)
            try:
                vel = max(0.5, min(2.0, float(d.get("velocidade", 1))))
            except (TypeError, ValueError):
                vel = 1.0
            itens = [(n, t.strip()) for n, t in enumerate(paginas) if isinstance(t, str) and t.strip()]
            JOBS[chave] = {"estado": "gerando", "feito": 0, "total": len(itens), "mensagem": "Iniciando…", "arquivo": None, "formato": fmt, "cancelar": False}
            threading.Thread(target=tarefa_audiobook, args=(chave, livro_id, r["titulo"], r["autor"], itens, str(d.get("idioma", "pt")), vel, fmt), daemon=True).start()
            return self._json({"ok": True})
        m = re.fullmatch(r"/api/progresso/(\d+)", url.path)
        if m:
            d = self._corpo_json()
            try:
                total = max(0, int(d.get("total", 0)))
                pagina = max(0, min(int(d.get("pagina", 0)), max(total - 1, 0)))
            except (TypeError, ValueError):
                return self._json({"erro": "dados inválidos"}, 400)
            with LOCK, db() as con:
                con.execute(
                    "INSERT INTO progresso (usuario_id, livro_id, pagina, total, atualizado) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(usuario_id, livro_id) DO UPDATE SET pagina=excluded.pagina, total=excluded.total, atualizado=excluded.atualizado",
                    (u["id"], int(m.group(1)), pagina, total, int(time.time())),
                )
            return self._json({"ok": True})
        m = re.fullmatch(r"/api/capa/(\d+)", url.path)
        if m:
            tam = int(self.headers.get("Content-Length", 0))
            corpo = self.rfile.read(tam) if 0 < tam < 5_000_000 else b""
            if not corpo.startswith(b"\xff\xd8"):
                return self._json({"erro": "capa inválida"}, 400)
            with open(os.path.join(CAPAS, m.group(1) + ".jpg"), "wb") as f:
                f.write(corpo)
            return self._json({"ok": True})
        if url.path == "/api/sincronizar":
            return self._json({"novos": sincronizar()})
        if url.path == "/api/livros":
            qs = parse_qs(url.query)
            titulo = qs.get("titulo", [""])[0].strip()
            autor = qs.get("autor", [""])[0].strip()
            categoria = qs.get("categoria", [""])[0].strip()
            arquivo = nome_seguro(unquote(self.headers.get("X-Filename", "livro.pdf")))
            tam = int(self.headers.get("Content-Length", 0))
            if not arquivo.lower().endswith(".pdf"):
                arquivo += ".pdf"
            if tam <= 0:
                return self._json({"erro": "PDF vazio"}, 400)
            corpo = self.rfile.read(tam)
            if not corpo.startswith(b"%PDF"):
                return self._json({"erro": "o arquivo não é um PDF válido"}, 400)
            with LOCK:
                base, ext = os.path.splitext(arquivo)
                n = 1
                while os.path.exists(os.path.join(PASTA, arquivo)):
                    n += 1
                    arquivo = f"{base}_{n}{ext}"
                with open(os.path.join(PASTA, arquivo), "wb") as f:
                    f.write(corpo)
                titulo = titulo or os.path.splitext(arquivo)[0].replace("_", " ")
                with db() as con:
                    cur = con.execute(
                        "INSERT INTO livros (titulo, autor, categoria, arquivo) VALUES (?,?,?,?)",
                        (titulo, autor, categoria, arquivo),
                    )
            return self._json({"id": cur.lastrowid}, 201)
        self._json({"erro": "não encontrado"}, 404)

    def do_DELETE(self):
        if not self._usuario():
            return self._json({"erro": "não autenticado"}, 401)
        m = re.fullmatch(r"/api/livros/(\d+)", urlparse(self.path).path)
        if not m:
            return self._json({"erro": "não encontrado"}, 404)
        # Remove só do catálogo; o PDF permanece na pasta.
        with LOCK, db() as con:
            con.execute("DELETE FROM livros WHERE id=?", (m.group(1),))
            con.execute("DELETE FROM progresso WHERE livro_id=?", (m.group(1),))
            con.execute("DELETE FROM marcas WHERE livro_id=?", (m.group(1),))
        try:
            os.remove(os.path.join(CAPAS, m.group(1) + ".jpg"))
        except OSError:
            pass
        self._json({"ok": True})


def vigiar(srv):
    """Encerra o servidor quando nenhuma janela do navegador está aberta (modo --auto-encerrar)."""
    ocioso = os.environ.get("DURANKI_OCIOSO")
    while True:
        time.sleep(5)
        limite = float(ocioso) if ocioso else (180 if ULTIMO_PING[1] else 300)
        if time.time() - ULTIMO_PING[0] > limite:
            print("Nenhuma janela aberta; encerrando.")
            srv.shutdown()
            return


def main():
    auto = "--auto-encerrar" in sys.argv or os.environ.get("DURANKI_AUTOENCERRAR") == "1"
    iniciar_db()
    sincronizar()
    porta = int(CFG["porta"])
    url = f"http://127.0.0.1:{porta}/"
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", porta), Handler)
    except OSError:
        print("A Biblioteca Duranki já está em execução; abrindo o navegador.")
        webbrowser.open(url)
        return
    print(f"Biblioteca Duranki rodando em {url}")
    print(f"Dados em: {DADOS}")
    print(f"Pasta dos livros: {PASTA}")
    print("Feche esta janela (ou Ctrl+C) para encerrar." if not auto else "Encerra sozinha quando você fechar o navegador.")
    ULTIMO_PING[0] = time.time()
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    if auto:
        threading.Thread(target=vigiar, args=(srv,), daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
