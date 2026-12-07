#!/usr/bin/env python3
"""
Appunti Audio - ascolta l'audio del dispositivo (italiano) e scrive appunti in Markdown.

1. Registra l'audio (di sistema o microfono) e lo trascrive offline con faster-whisper.
2. Quando premi INVIO, un modello linguistico RIELABORA la trascrizione e produce:
     - Riepilogo (testo scritto con parole nuove, non frasi copiate)
     - Schema degli argomenti (argomenti -> punti, rielaborati)
     - Da fare / Scadenze (se presenti)
     - Parole e concetti importanti (se utili)
   seguiti dalla trascrizione completa, senza orari.

Il modello che rielabora puo' essere:
   - Claude (API Anthropic): variabile d'ambiente ANTHROPIC_API_KEY  -> qualita' migliore, serve internet
   - un modello locale .gguf in  models/llm/  (llama-cpp-python)      -> tutto offline, piu' lento

Uso:
    python appunti.py                         # audio di sistema, INVIO per terminare
    python appunti.py --source mic            # microfono
    python appunti.py --notes local           # forza il modello locale
    python appunti.py --notes claude          # forza Claude
    python appunti.py --from-transcript f.txt # rifa' gli appunti da una trascrizione salvata
    python appunti.py --list-devices
    python appunti.py --download-model        # scarica il modello Whisper accanto al programma
"""

import argparse
import os
import queue
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16000          # Whisper lavora a 16 kHz
CHUNK_SECONDS = 25           # lunghezza dei blocchi da trascrivere
SILENCE_RMS = 0.003          # sotto questa soglia il blocco e' considerato silenzio
DEFAULT_MODEL = "small"      # tiny / base / small / medium
CLAUDE_MODEL = os.environ.get("APPUNTI_CLAUDE_MODEL", "claude-sonnet-5-5")


# --------------------------------------------------------------------------- utilita'

def app_dir() -> Path:
    """Cartella del programma (funziona anche dentro PyInstaller)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def fmt_time(seconds: float) -> str:
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d} h {m:02d} min" if h else f"{m:d} min {s:02d} s"


def default_out_dir() -> Path:
    """Cartella facile da trovare: Documenti/Appunti Audio."""
    return Path.home() / "Documents" / "Appunti Audio"


# Hook usati dalla versione con finestra (GUI); da terminale restano inattivi
_log_hook = None
_text_hook = None
_level_hook = None


def set_hooks(log_fn=None, text_fn=None, level_fn=None) -> None:
    global _log_hook, _text_hook, _level_hook
    _log_hook, _text_hook, _level_hook = log_fn, text_fn, level_fn


def log(msg: str = "") -> None:
    if _log_hook:
        _log_hook(msg)
    elif sys.stdout is not None:
        print(msg, flush=True)


def emit_text(text: str) -> None:
    """Testo appena trascritto (in diretta)."""
    if _text_hook:
        _text_hook(text)
    else:
        log(f"  {text}")


def word_count(text: str) -> int:
    return len(text.split())


# --------------------------------------------------------------------------- audio

def list_devices() -> None:
    import soundcard as sc

    log("Altoparlanti (usabili con --source system):")
    for s in sc.all_speakers():
        log(f"  - {s.name}")
    log("\nMicrofoni (usabili con --source mic):")
    for m in sc.all_microphones(include_loopback=False):
        log(f"  - {m.name}")


def open_source(source: str, device: str | None):
    import soundcard as sc

    if source == "mic":
        return sc.get_microphone(device) if device else sc.default_microphone()

    # "system": loopback dell'uscita audio
    speaker = sc.get_speaker(device) if device else sc.default_speaker()
    return sc.get_microphone(id=str(speaker.name), include_loopback=True)


def record_loop(source, device, stop: threading.Event, out_q: queue.Queue, chunk_seconds: int):
    """Registra e spezza l'audio in blocchi da passare al trascrittore."""
    try:
        mic = open_source(source, device)
    except Exception as exc:  # noqa: BLE001
        log(f"\n[errore] impossibile aprire la sorgente audio: {exc}")
        log("Su macOS l'audio di sistema richiede un driver virtuale (es. BlackHole); "
            "in alternativa usa --source mic.")
        stop.set()
        out_q.put(None)
        return

    log(f"Sorgente audio: {mic.name}")
    frames_per_read = SAMPLE_RATE // 2   # 0.5 secondi
    target = chunk_seconds * SAMPLE_RATE
    buf, n, offset = [], 0, 0.0

    def flush():
        nonlocal buf, n, offset
        if n >= SAMPLE_RATE:  # almeno 1 secondo
            out_q.put((offset, np.concatenate(buf)))
        offset += n / SAMPLE_RATE
        buf, n = [], 0

    try:
        with mic.recorder(samplerate=SAMPLE_RATE, channels=1) as rec:
            while not stop.is_set():
                data = rec.record(numframes=frames_per_read)
                mono = data[:, 0] if data.ndim > 1 else data
                if _level_hook:
                    _level_hook(float(np.sqrt(np.mean(mono ** 2))))
                buf.append(mono.astype(np.float32))
                n += len(mono)
                if n >= target:
                    flush()
    except Exception as exc:  # noqa: BLE001
        log(f"\n[errore] registrazione interrotta: {exc}")
        stop.set()
    finally:
        flush()
        out_q.put(None)  # sentinella: fine audio


# --------------------------------------------------------------------------- trascrizione

def load_whisper(model_name: str):
    from faster_whisper import WhisperModel

    local = app_dir() / "models" / model_name
    path = str(local) if local.exists() else model_name
    where = "locale" if local.exists() else "download da Hugging Face (solo la prima volta)"
    log(f"Carico il modello di trascrizione '{model_name}' ({where})...")
    return WhisperModel(path, device="cpu", compute_type="int8")


def transcribe_loop(model, in_q: queue.Queue, segments: list, live_path: Path):
    """segments: lista di (inizio, fine, testo). Gli orari servono solo per dividere in paragrafi."""
    while True:
        item = in_q.get()
        if item is None:
            break
        offset, audio = item
        if float(np.sqrt(np.mean(audio ** 2))) < SILENCE_RMS:
            continue  # silenzio
        try:
            result, _ = model.transcribe(
                audio,
                language="it",
                beam_size=5,
                vad_filter=True,
                condition_on_previous_text=False,
            )
            for seg in result:
                text = seg.text.strip()
                if text:
                    segments.append((offset + seg.start, offset + seg.end, text))
                    emit_text(text)
        except Exception as exc:  # noqa: BLE001
            log(f"[errore trascrizione] {exc}")
        live_path.write_text("\n".join(t for _, _, t in segments), encoding="utf-8")


def build_paragraphs(segments) -> list[str]:
    """Unisce i segmenti in paragrafi leggibili (pausa lunga o paragrafo gia' lungo)."""
    paras, cur, prev_end = [], [], None
    for start, end, text in segments:
        gap = (start - prev_end) if prev_end is not None else 0
        cur_len = sum(len(t) for t in cur)
        if cur and (gap > 2.5 or (cur_len > 500 and cur[-1].rstrip()[-1:] in ".!?")):
            paras.append(" ".join(cur))
            cur = []
        cur.append(text)
        prev_end = end
    if cur:
        paras.append(" ".join(cur))
    return paras


# --------------------------------------------------------------------------- modelli per gli appunti

LOCAL_HELP = """\
Per rielaborare gli appunti serve un modello linguistico. Scegli una delle due strade:

  A) Claude (migliore qualita', serve internet):
       imposta la variabile d'ambiente ANTHROPIC_API_KEY e rilancia.
         Windows (PowerShell):  $env:ANTHROPIC_API_KEY="la-tua-chiave"
         macOS / Linux:         export ANTHROPIC_API_KEY="la-tua-chiave"

  B) Modello locale, tutto offline (piu' lento):
       1. pip install llama-cpp-python
       2. scarica un modello .gguf "instruct" (es. Qwen2.5 7B Instruct Q4_K_M,
          oppure la versione 3B se il PC e' lento) e mettilo in:
            {llm_dir}
          (oppure indica il file con --llm percorso/modello.gguf)
"""


class ClaudeBackend:
    name = "Claude"
    chunk_words = 9000     # parole per blocco prima di dividere in parti
    part_tokens = 3000
    final_tokens = 6000

    def __init__(self):
        import anthropic

        self.client = anthropic.Anthropic()

    def generate(self, system: str, user: str, max_tokens: int) -> str:
        msg = self.client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")


class LocalBackend:
    name = "modello locale"
    chunk_words = 1400
    part_tokens = 1200
    final_tokens = 2500

    def __init__(self, path: Path):
        from llama_cpp import Llama

        log(f"Carico il modello locale: {path.name} ...")
        self.llm = Llama(model_path=str(path), n_ctx=8192, n_threads=os.cpu_count() or 4, verbose=False)

    def generate(self, system: str, user: str, max_tokens: int) -> str:
        out = self.llm.create_chat_completion(
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            max_tokens=max_tokens,
            temperature=0.3,
        )
        return out["choices"][0]["message"]["content"]


def find_gguf(explicit: str | None) -> Path | None:
    if explicit:
        p = Path(explicit)
        return p if p.exists() else None
    llm_dir = app_dir() / "models" / "llm"
    files = sorted(llm_dir.glob("*.gguf")) if llm_dir.exists() else []
    return files[0] if files else None


def get_backend(choice: str, llm_path: str | None):
    has_key = bool(os.environ.get("ANTHROPIC_API_KEY"))
    gguf = find_gguf(llm_path)

    if choice == "claude" and not has_key:
        raise RuntimeError("Hai scelto --notes claude ma ANTHROPIC_API_KEY non e' impostata.")
    if choice == "local" and not gguf:
        raise RuntimeError(LOCAL_HELP.format(llm_dir=app_dir() / "models" / "llm"))

    if choice in ("auto", "claude") and has_key:
        return ClaudeBackend()
    if gguf:
        return LocalBackend(gguf)
    raise RuntimeError(LOCAL_HELP.format(llm_dir=app_dir() / "models" / "llm"))


# --------------------------------------------------------------------------- rielaborazione

BASE_RULES = (
    "Sei un assistente esperto nel prendere appunti. Ricevi la trascrizione automatica, in italiano, "
    "di un audio: puo' contenere errori di riconoscimento, ripetizioni, esitazioni e frasi spezzate. "
    "Correggi cio' che e' evidente dal contesto. NON copiare le frasi della trascrizione: rielaborale "
    "con parole tue, in modo chiaro, sintetico e ordinato, come farebbe uno studente molto bravo. "
    "Non inventare informazioni che non sono presenti nella trascrizione. "
    "Scrivi in italiano e rispondi solo con Markdown, senza introduzioni e senza blocchi di codice."
)

PART_SYSTEM = BASE_RULES + (
    "\n\nQuesto e' solo un PEZZO di una registrazione piu' lunga. Produci appunti parziali rielaborati: "
    "per ogni argomento trattato scrivi '### Nome dell'argomento' seguito da un elenco puntato dei concetti, "
    "definizioni, esempi, dati importanti (numeri, nomi, date). Se ci sono cose da fare o scadenze, "
    "elencale in fondo sotto '### Da fare'."
)

MERGE_SYSTEM = BASE_RULES + (
    "\n\nRicevi appunti parziali gia' rielaborati. Uniscili e condensali in un unico insieme di appunti: "
    "fondi gli argomenti uguali o simili, elimina le ripetizioni, mantieni i dati importanti. "
    "Formato: '### Nome dell'argomento' + elenco puntato; in fondo '### Da fare' se necessario."
)

FINAL_SYSTEM = BASE_RULES + (
    "\n\nCrea gli appunti finali con ESATTAMENTE questa struttura:\n"
    "1. Prima riga: '# ' seguito da un titolo breve che descrive il contenuto.\n"
    "2. '## Riepilogo' - uno-tre paragrafi scorrevoli che riassumono di cosa si e' parlato, il filo logico "
    "e le conclusioni, con parole tue.\n"
    "3. '## Schema degli argomenti' - un vero schema: per ogni argomento un '### Titolo' e sotto un elenco "
    "puntato gerarchico (massimo due livelli) con concetti chiave, definizioni, esempi e dati. Ordina gli "
    "argomenti in modo logico; usa il grassetto per i termini importanti.\n"
    "4. '## Da fare / Scadenze' - checklist con '- [ ]', SOLO se nella registrazione ci sono compiti, "
    "scadenze o cose da ricordare; altrimenti ometti la sezione.\n"
    "5. '## Parole e concetti importanti' - breve glossario, SOLO se utile; altrimenti ometti la sezione."
)


def clean_md(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^```(?:markdown|md)?\s*\n", "", text)
    text = re.sub(r"\n```\s*$", "", text)
    return text.strip()


def group_by_words(items: list[str], limit: int) -> list[list[str]]:
    groups, cur, n = [], [], 0
    for it in items:
        w = word_count(it)
        if cur and n + w > limit:
            groups.append(cur)
            cur, n = [], 0
        cur.append(it)
        n += w
    if cur:
        groups.append(cur)
    return groups


def make_notes(backend, paragraphs: list[str]) -> str:
    """Trascrizione -> appunti rielaborati (anche per registrazioni molto lunghe)."""
    groups = group_by_words(paragraphs, backend.chunk_words)

    if len(groups) == 1:
        log("Elaboro gli appunti (riepilogo e schema)...")
        return clean_md(backend.generate(FINAL_SYSTEM, "\n\n".join(groups[0]), backend.final_tokens))

    partials = []
    for i, g in enumerate(groups, 1):
        log(f"Elaboro la parte {i} di {len(groups)}...")
        partials.append(clean_md(backend.generate(PART_SYSTEM, "\n\n".join(g), backend.part_tokens)))

    # Se gli appunti parziali sono ancora troppo lunghi, condensali a gruppi
    while word_count("\n\n".join(partials)) > backend.chunk_words * 1.3:
        merge_groups = group_by_words(partials, backend.chunk_words)
        if len(merge_groups) >= len(partials):
            break
        log(f"Condenso gli appunti ({len(partials)} -> {len(merge_groups)} blocchi)...")
        partials = [clean_md(backend.generate(MERGE_SYSTEM, "\n\n".join(g), backend.part_tokens))
                    for g in merge_groups]

    log("Scrivo gli appunti finali (riepilogo e schema)...")
    return clean_md(backend.generate(FINAL_SYSTEM, "\n\n".join(partials), backend.final_tokens))


def assemble_markdown(notes: str, paragraphs: list[str], started: datetime, duration: float | None) -> str:
    lines = notes.splitlines()
    if lines and lines[0].startswith("# "):
        title, body = lines[0], "\n".join(lines[1:]).strip()
    else:
        title, body = f"# Appunti del {started:%d/%m/%Y}", notes

    meta = [f"- **Data:** {started:%d/%m/%Y alle %H:%M}"]
    if duration:
        meta.append(f"- **Durata registrazione:** {fmt_time(duration)}")
    meta.append(f"- **Parole trascritte:** {sum(word_count(p) for p in paragraphs)}")

    parts = [title, "", "\n".join(meta), "", body, "", "---", "", "## Trascrizione completa", "",
             "\n\n".join(paragraphs), ""]
    return "\n".join(parts)


# --------------------------------------------------------------------------- main

def read_transcript(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if len(paras) <= 1:
        paras = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return paras


def main() -> int:
    ap = argparse.ArgumentParser(description="Ascolta l'audio (italiano) e crea appunti rielaborati in Markdown.")
    ap.add_argument("--source", choices=["system", "mic"], default="system",
                    help="system = audio del dispositivo (default), mic = microfono")
    ap.add_argument("--device", help="nome del dispositivo (vedi --list-devices)")
    ap.add_argument("--model", default=DEFAULT_MODEL, help="modello Whisper: tiny, base, small, medium")
    ap.add_argument("--notes", choices=["auto", "claude", "local"], default="auto",
                    help="chi rielabora gli appunti (default: auto = Claude se c'e' la chiave, altrimenti locale)")
    ap.add_argument("--llm", help="percorso di un modello .gguf locale")
    ap.add_argument("--out", default=None, help="cartella di output (default: Documenti/Appunti Audio)")
    ap.add_argument("--chunk", type=int, default=CHUNK_SECONDS, help="secondi per blocco audio (default 25)")
    ap.add_argument("--from-transcript", metavar="FILE", help="crea gli appunti da una trascrizione .txt gia' salvata")
    ap.add_argument("--list-devices", action="store_true")
    ap.add_argument("--download-model", action="store_true",
                    help="scarica il modello Whisper nella cartella 'models' accanto al programma ed esci")
    args = ap.parse_args()

    if args.list_devices:
        list_devices()
        return 0

    if args.download_model:
        from faster_whisper import download_model

        target = app_dir() / "models" / args.model
        target.mkdir(parents=True, exist_ok=True)
        download_model(args.model, output_dir=str(target))
        log(f"Modello salvato in {target}")
        return 0

    out_dir = Path(args.out) if args.out else default_out_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    started = datetime.now()
    stamp = f"{started:%Y%m%d_%H%M%S}"
    md_path = out_dir / f"appunti_{stamp}.md"
    trans_path = out_dir / f"trascrizione_{stamp}.txt"
    duration = None

    if args.from_transcript:
        paragraphs = read_transcript(Path(args.from_transcript))
        if not paragraphs:
            log("La trascrizione e' vuota.")
            return 1
    else:
        whisper = load_whisper(args.model)
        audio_q: queue.Queue = queue.Queue()
        stop = threading.Event()
        segments: list = []

        rec_t = threading.Thread(target=record_loop,
                                 args=(args.source, args.device, stop, audio_q, args.chunk), daemon=True)
        trn_t = threading.Thread(target=transcribe_loop, args=(whisper, audio_q, segments, trans_path),
                                 daemon=True)
        trn_t.start()
        rec_t.start()
        t0 = time.time()

        log("\nIn ascolto... premi INVIO (o Ctrl+C) per terminare e creare gli appunti.\n")
        try:
            input()
        except (KeyboardInterrupt, EOFError):
            pass
        stop.set()
        duration = time.time() - t0

        log("\nTermino la registrazione e finisco di trascrivere...")
        rec_t.join(timeout=10)
        trn_t.join()

        if not segments:
            log("Nessun parlato rilevato: nessun file creato.")
            return 1
        paragraphs = build_paragraphs(segments)

    # Salva subito la trascrizione pulita: se qualcosa va storto non si perde nulla
    trans_path.write_text("\n\n".join(paragraphs), encoding="utf-8")

    try:
        backend = get_backend(args.notes, args.llm)
        log(f"\nRielaboro gli appunti con: {backend.name}. Puo' richiedere qualche minuto...")
        notes = make_notes(backend, paragraphs)
    except Exception as exc:  # noqa: BLE001
        log(f"\n[errore] non sono riuscito a creare gli appunti:\n{exc}\n")
        log(f"La trascrizione e' stata salvata in:\n  {trans_path}")
        log("Quando il modello e' pronto, rigenera gli appunti con:\n"
            f'  appunti --from-transcript "{trans_path}"')
        return 2

    md_path.write_text(assemble_markdown(notes, paragraphs, started, duration), encoding="utf-8")
    try:
        trans_path.unlink()
    except OSError:
        pass
    log(f"\nFatto! Appunti salvati in:\n  {md_path}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
