#!/usr/bin/env python3
"""
Appunti Audio - versione con finestra.

Un solo pulsante: ascolta l'audio (italiano), poi scrive appunti rielaborati in Markdown.
Gli appunti vengono salvati in  Documenti/Appunti Audio  (cartella modificabile da Impostazioni).

Avvio:  python appunti_gui.py      (serve appunti.py nella stessa cartella)
"""

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

CONFIG_DIR = Path.home() / ".appunti_audio"
CONFIG_PATH = CONFIG_DIR / "config.json"
LOG_PATH = CONFIG_DIR / "log.txt"


def setup_stdio() -> None:
    """Nell'eseguibile senza console stdout/stderr sono None: li giro su un file di log."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or sys.stderr is None:
        f = open(LOG_PATH, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = f
        if sys.stderr is None:
            sys.stderr = f


setup_stdio()
import appunti  # noqa: E402  (dopo setup_stdio)

QUALITY = {
    "Veloce (meno preciso)": "base",
    "Bilanciata (consigliata)": "small",
    "Precisa (più lenta)": "medium",
}
CHUNK = 20  # secondi per blocco audio

DEFAULT_CFG = {
    "api_key": "",
    "gguf": "",
    "out_dir": str(appunti.default_out_dir()),
    "quality": "small",
    "source": "system",
}

NO_BRAIN_MSG = (
    "Non ho ancora un modo per scrivere gli appunti.\n\n"
    "Apri «⚙ Impostazioni» e:\n"
    "  • incolla la chiave di Claude (consigliato), oppure\n"
    "  • scegli un modello locale (file .gguf).\n\n"
    "La trascrizione è al sicuro in:\n{path}\n\n"
    "Quando hai finito, premi «Riprova a creare gli appunti»."
)


# --------------------------------------------------------------------------- utilita'

def load_cfg() -> dict:
    cfg = dict(DEFAULT_CFG)
    try:
        cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001
        pass
    return cfg


def save_cfg(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def log_exc(where: str) -> None:
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"\n--- {datetime.now():%Y-%m-%d %H:%M:%S} {where}\n")
            f.write(traceback.format_exc())
    except OSError:
        pass


def open_path(p) -> None:
    p = str(p)
    if sys.platform.startswith("win"):
        os.startfile(p)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", p])
    else:
        subprocess.Popen(["xdg-open", p])


def explain_error(exc: Exception, trans_path: Path | None = None) -> str:
    name, msg = type(exc).__name__, str(exc)
    if isinstance(exc, RuntimeError):
        return NO_BRAIN_MSG.format(path=trans_path or "")
    if isinstance(exc, ImportError):
        return ("Manca un componente del programma necessario per scrivere gli appunti.\n"
                f"Dettaglio: {msg}")
    if name in ("AuthenticationError", "PermissionDeniedError"):
        return "La chiave di Claude non sembra valida. Controllala in «⚙ Impostazioni»."
    if name in ("APIConnectionError", "APITimeoutError"):
        return "Non riesco a collegarmi a internet. Controlla la connessione e riprova."
    if name == "RateLimitError":
        return "Claude è troppo occupato o il credito è finito. Riprova tra poco."
    return f"Errore imprevisto: {msg}\n\n(Dettagli tecnici in: {LOG_PATH})"


def render_md(widget: tk.Text, md: str) -> None:
    """Mostra il Markdown in modo leggibile (titoli, elenchi, grassetto)."""
    widget.config(state="normal")
    widget.delete("1.0", "end")
    for raw in md.splitlines():
        line, tag = raw.rstrip(), "p"
        if line.startswith("### "):
            tag, line = "h3", line[4:]
        elif line.startswith("## "):
            tag, line = "h2", line[3:]
        elif line.startswith("# "):
            tag, line = "h1", line[2:]
        elif line.strip() == "---":
            widget.insert("end", "─" * 60 + "\n", "rule")
            continue
        elif line.startswith("> "):
            tag, line = "quote", line[2:]
        else:
            m = re.match(r"^(\s*)[-*] (\[[ xX]\] )?(.*)$", line)
            if m:
                tag = f"b{min(len(m.group(1)) // 2, 3)}"
                line = ("☐  " if m.group(2) else "•  ") + m.group(3)
        for part in re.split(r"(\*\*[^*]+\*\*)", line):
            if part.startswith("**") and part.endswith("**") and len(part) > 4:
                widget.insert("end", part[2:-2], (tag, "bold"))
            else:
                widget.insert("end", part, (tag,))
        widget.insert("end", "\n", (tag,))
    widget.config(state="disabled")


def style_text_tags(w: tk.Text) -> None:
    base = tkfont.nametofont("TkDefaultFont")
    fam = base.actual("family")
    w.tag_configure("h1", font=tkfont.Font(family=fam, size=19, weight="bold"), spacing1=4, spacing3=8)
    w.tag_configure("h2", font=tkfont.Font(family=fam, size=15, weight="bold"), spacing1=14, spacing3=4,
                    foreground="#1f4e8c")
    w.tag_configure("h3", font=tkfont.Font(family=fam, size=12, weight="bold"), spacing1=10, spacing3=2)
    w.tag_configure("quote", lmargin1=12, lmargin2=12, foreground="#444444")
    w.tag_configure("rule", foreground="#999999", spacing1=10, spacing3=10)
    for d in range(4):
        w.tag_configure(f"b{d}", lmargin1=14 + d * 22, lmargin2=36 + d * 22, spacing1=2)
    w.tag_configure("bold", font=tkfont.Font(family=fam, size=base.actual("size"), weight="bold"))


# --------------------------------------------------------------------------- impostazioni

class SettingsDialog(tk.Toplevel):
    def __init__(self, app: "App"):
        super().__init__(app.root)
        self.app = app
        self.title("Impostazioni")
        self.transient(app.root)
        self.resizable(False, False)
        cfg = app.cfg
        self.columnconfigure(1, weight=1)

        def label(row, text, hint=None):
            ttk.Label(self, text=text, font=("", 11, "bold")).grid(row=row, column=0, columnspan=3,
                                                                     sticky="w", padx=14, pady=(12, 0))
            if hint:
                ttk.Label(self, text=hint, foreground="#666666", wraplength=520, justify="left").grid(
                    row=row + 1, column=0, columnspan=3, sticky="w", padx=14)

        label(0, "Chiave di Claude (consigliata)",
              "Serve per scrivere appunti di alta qualità. Incollala qui. Se la lasci vuota uso il modello "
              "locale (se ce l'hai).")
        self.key_var = tk.StringVar(value=cfg.get("api_key", ""))
        ttk.Entry(self, textvariable=self.key_var, show="•", width=60).grid(
            row=2, column=0, columnspan=3, sticky="we", padx=14, pady=4)

        found = appunti.find_gguf(None)
        label(3, "Modello locale (facoltativo, funziona senza internet)",
              f"Trovato automaticamente: {found.name}" if found else
              "Nessun modello trovato nella cartella «models/llm». Puoi sceglierne uno (.gguf).")
        self.gguf_var = tk.StringVar(value=cfg.get("gguf", ""))
        ttk.Entry(self, textvariable=self.gguf_var, width=48).grid(row=5, column=0, columnspan=2,
                                                                    sticky="we", padx=(14, 4), pady=4)
        ttk.Button(self, text="Scegli…", command=self.pick_gguf).grid(row=5, column=2, padx=(0, 14))

        label(6, "Dove salvo gli appunti")
        self.out_var = tk.StringVar(value=cfg.get("out_dir", ""))
        ttk.Entry(self, textvariable=self.out_var, width=48).grid(row=7, column=0, columnspan=2,
                                                                   sticky="we", padx=(14, 4), pady=4)
        ttk.Button(self, text="Scegli…", command=self.pick_out).grid(row=7, column=2, padx=(0, 14))

        label(8, "Qualità del riconoscimento vocale",
              "«Bilanciata» va bene quasi sempre. «Precisa» capisce meglio ma è più lenta.")
        current = next((k for k, v in QUALITY.items() if v == cfg.get("quality", "small")),
                       "Bilanciata (consigliata)")
        self.q_var = tk.StringVar(value=current)
        ttk.Combobox(self, textvariable=self.q_var, values=list(QUALITY), state="readonly", width=30).grid(
            row=10, column=0, columnspan=2, sticky="w", padx=14, pady=4)

        btns = ttk.Frame(self)
        btns.grid(row=11, column=0, columnspan=3, sticky="e", padx=14, pady=14)
        ttk.Button(btns, text="Annulla", command=self.destroy).pack(side="right", padx=(8, 0))
        ttk.Button(btns, text="Salva", command=self.save).pack(side="right")
        self.grab_set()

    def pick_gguf(self):
        p = filedialog.askopenfilename(parent=self, title="Scegli un modello .gguf",
                                       filetypes=[("Modelli GGUF", "*.gguf"), ("Tutti i file", "*.*")])
        if p:
            self.gguf_var.set(p)

    def pick_out(self):
        p = filedialog.askdirectory(parent=self, title="Scegli la cartella per gli appunti")
        if p:
            self.out_var.set(p)

    def save(self):
        c = self.app.cfg
        c["api_key"] = self.key_var.get().strip()
        c["gguf"] = self.gguf_var.get().strip()
        c["out_dir"] = self.out_var.get().strip() or str(appunti.default_out_dir())
        c["quality"] = QUALITY.get(self.q_var.get(), "small")
        save_cfg(c)
        self.app.apply_env()
        self.destroy()


# --------------------------------------------------------------------------- applicazione

class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("Appunti Audio")
        root.geometry("920x760")
        root.minsize(800, 640)
        base = tkfont.nametofont("TkDefaultFont")
        base.configure(size=11)

        self.cfg = load_cfg()
        self.apply_env()
        self.ui_q: queue.Queue = queue.Queue()
        appunti.set_hooks(
            log_fn=lambda m: self.ui_q.put(("log", m)),
            text_fn=lambda t: self.ui_q.put(("text", t)),
            level_fn=lambda lv: self.ui_q.put(("level", lv)),
        )

        self.state = "idle"
        self.whisper = None
        self.whisper_name = None
        self.stop: threading.Event | None = None
        self.segments: list = []
        self.rec_t = self.trn_t = None
        self.user_stopped = False
        self.last_error = ""
        self.silent_secs = 0.0
        self.t0 = 0.0
        self.duration = 0.0
        self.started = datetime.now()
        self.out_dir = Path(self.cfg["out_dir"])
        self.trans_path = Path()
        self.md_path: Path | None = None
        self.md_text = ""
        self.pending_transcript: Path | None = None
        self.source_var = tk.StringVar(value=self.cfg.get("source", "system"))

        self._build_menu()
        self._build_ui()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.report_callback_exception = self.on_tk_error
        root.after(250, self.poll)

    # ---------------------------------------------------------------- ui
    def _build_menu(self):
        m = tk.Menu(self.root)
        f = tk.Menu(m, tearoff=0)
        f.add_command(label="Impostazioni…", command=lambda: SettingsDialog(self))
        f.add_command(label="Crea appunti da una trascrizione salvata…", command=self.pick_transcript)
        f.add_command(label="Apri la cartella degli appunti", command=self.open_folder)
        f.add_separator()
        f.add_command(label="Esci", command=self.on_close)
        m.add_cascade(label="File", menu=f)
        self.root.config(menu=m)

    def _build_ui(self):
        main = ttk.Frame(self.root, padding=14)
        main.pack(fill="both", expand=True)

        top = ttk.Frame(main)
        top.pack(fill="x")
        ttk.Label(top, text="🎙 Appunti Audio", font=("", 22, "bold")).pack(side="left")
        ttk.Button(top, text="⚙ Impostazioni", command=lambda: SettingsDialog(self)).pack(side="right")
        ttk.Label(main, text="Ascolto l'audio in italiano e ti scrivo degli appunti ordinati.",
                  foreground="#555555").pack(anchor="w", pady=(0, 8))

        # Passo 1
        s1 = ttk.LabelFrame(main, text=" 1. Cosa devo ascoltare? ", padding=10)
        s1.pack(fill="x", pady=4)
        self.radios = [
            ttk.Radiobutton(s1, value="system", variable=self.source_var,
                            text="🔊  L'audio del computer  (video, lezioni online, riunioni, chiamate)"),
            ttk.Radiobutton(s1, value="mic", variable=self.source_var,
                            text="🎤  Il microfono  (una persona che parla vicino al computer)"),
        ]
        for r in self.radios:
            r.pack(anchor="w", pady=2)

        # Passo 2
        s2 = ttk.LabelFrame(main, text=" 2. Premi il pulsante ", padding=10)
        s2.pack(fill="x", pady=4)
        self.btn = tk.Button(s2, text="▶  Avvia registrazione", font=("", 16, "bold"), height=2,
                             fg="white", bg="#2e9e4f", activebackground="#27843f", activeforeground="white",
                             relief="flat", cursor="hand2", command=self.on_button)
        self.btn.pack(fill="x")
        self.status_var = tk.StringVar(value="Pronto. Scegli cosa ascoltare e premi «Avvia registrazione».")
        ttk.Label(s2, textvariable=self.status_var, font=("", 12), wraplength=820,
                  justify="left").pack(anchor="w", pady=(8, 0))
        self.timer_var = tk.StringVar()
        ttk.Label(s2, textvariable=self.timer_var, foreground="#b00020", font=("", 11, "bold")).pack(anchor="w")
        self.hint_var = tk.StringVar()
        ttk.Label(s2, textvariable=self.hint_var, foreground="#b45f06", wraplength=820,
                  justify="left").pack(anchor="w")
        bars = ttk.Frame(s2)
        bars.pack(fill="x", pady=(4, 0))
        self.level_bar = ttk.Progressbar(bars, mode="determinate", maximum=100)
        self.busy_bar = ttk.Progressbar(bars, mode="indeterminate")

        # Passo 3
        s3 = ttk.LabelFrame(main, text=" 3. Gli appunti ", padding=6)
        s3.pack(fill="both", expand=True, pady=4)
        self.nb = ttk.Notebook(s3)
        self.nb.pack(fill="both", expand=True)
        self.live_txt = self._make_text(self.nb)
        self.notes_txt = self._make_text(self.nb)
        style_text_tags(self.notes_txt)
        self.nb.add(self.live_txt.master, text="  In diretta  ")
        self.nb.add(self.notes_txt.master, text="  Appunti  ")
        self._set_text(self.live_txt, "Qui vedrai il testo man mano che lo sento.")
        self._set_text(self.notes_txt, "Qui compariranno gli appunti, quando avrai fermato la registrazione.")

        # Risultato
        self.result_frame = ttk.Frame(main)
        self.result_lbl = ttk.Label(self.result_frame, font=("", 11, "bold"), foreground="#1b6e2f",
                                    wraplength=840, justify="left")
        self.result_lbl.pack(anchor="w", pady=(4, 4))
        rb = ttk.Frame(self.result_frame)
        rb.pack(anchor="w")
        ttk.Button(rb, text="📄 Apri gli appunti", command=self.open_notes).pack(side="left", padx=(0, 6))
        ttk.Button(rb, text="📁 Apri la cartella", command=self.open_folder).pack(side="left", padx=6)
        ttk.Button(rb, text="📋 Copia il testo", command=self.copy_notes).pack(side="left", padx=6)

        # Riprova
        self.retry_frame = ttk.Frame(main)
        ttk.Label(self.retry_frame, foreground="#b45f06", wraplength=840, justify="left",
                  text="La trascrizione è salvata. Quando hai sistemato le impostazioni, riprova:").pack(
            anchor="w", pady=(4, 4))
        ttk.Button(self.retry_frame, text="🔁 Riprova a creare gli appunti", command=self.retry_notes).pack(
            anchor="w")

    def _make_text(self, parent) -> tk.Text:
        fr = ttk.Frame(parent)
        t = tk.Text(fr, wrap="word", font=("", 12), padx=10, pady=8, relief="flat", height=10)
        sb = ttk.Scrollbar(fr, command=t.yview)
        t.config(yscrollcommand=sb.set, state="disabled")
        sb.pack(side="right", fill="y")
        t.pack(side="left", fill="both", expand=True)
        return t

    def _set_text(self, t: tk.Text, text: str):
        t.config(state="normal")
        t.delete("1.0", "end")
        t.insert("end", text)
        t.config(state="disabled")

    def _append_text(self, t: tk.Text, text: str):
        t.config(state="normal")
        t.insert("end", text)
        t.see("end")
        t.config(state="disabled")

    def set_state(self, state: str):
        self.state = state
        self.busy_bar.stop()
        self.busy_bar.pack_forget()
        self.level_bar.pack_forget()
        radios_state = "normal" if state == "idle" else "disabled"
        for r in self.radios:
            r.config(state=radios_state)
        if state == "idle":
            self.btn.config(text="▶  Avvia registrazione", bg="#2e9e4f", activebackground="#27843f",
                            state="normal")
            self.timer_var.set("")
            self.hint_var.set("")
        elif state == "preparing":
            self.btn.config(text="Un attimo…", bg="#888888", activebackground="#888888", state="disabled")
            self.busy_bar.pack(fill="x")
            self.busy_bar.start(12)
        elif state == "recording":
            self.btn.config(text="■  Stop e crea gli appunti", bg="#c62828", activebackground="#a31f1f",
                            state="normal")
            self.level_bar.pack(fill="x")
        elif state == "processing":
            self.btn.config(text="Sto scrivendo gli appunti…", bg="#888888", activebackground="#888888",
                            state="disabled")
            self.timer_var.set("")
            self.hint_var.set("")
            self.busy_bar.pack(fill="x")
            self.busy_bar.start(12)

    # ---------------------------------------------------------------- impostazioni
    def apply_env(self):
        key = self.cfg.get("api_key", "").strip()
        if key:
            os.environ["ANTHROPIC_API_KEY"] = key

    def has_brain(self) -> bool:
        return bool(os.environ.get("ANTHROPIC_API_KEY")) or bool(appunti.find_gguf(self.cfg.get("gguf") or None))

    # ---------------------------------------------------------------- azioni
    def on_button(self):
        if self.state == "idle":
            self.start()
        elif self.state == "recording":
            self.user_stopped = True
            self.stop.set()
            self.begin_processing()

    def start(self):
        self.apply_env()
        if not self.has_brain():
            if messagebox.askyesno(
                "Manca un passaggio",
                "Non ho ancora un modo per scrivere gli appunti (serve la chiave di Claude oppure un modello "
                "locale).\n\nVuoi sistemarlo adesso? (consigliato)\n\n"
                "Se rispondi «No» registro lo stesso, e gli appunti li crei dopo."):
                SettingsDialog(self)
                return
        self.out_dir = Path(self.cfg["out_dir"])
        try:
            self.out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("Cartella non valida", f"Non riesco a usare la cartella:\n{self.out_dir}\n\n{exc}")
            return

        self.cfg["source"] = self.source_var.get()
        save_cfg(self.cfg)
        self.started = datetime.now()
        stamp = f"{self.started:%Y%m%d_%H%M%S}"
        self.trans_path = self.out_dir / f"trascrizione_{stamp}.txt"
        self.md_path = self.out_dir / f"appunti_{stamp}.md"
        self.segments = []
        self.user_stopped = False
        self.last_error = ""
        self.silent_secs = 0.0
        self.pending_transcript = None
        self.result_frame.pack_forget()
        self.retry_frame.pack_forget()
        self._set_text(self.live_txt, "")
        self.nb.select(0)

        name = self.cfg.get("quality", "small")
        self.status_var.set("Preparo il riconoscimento vocale… la prima volta può servire qualche minuto "
                            "(e internet, per scaricarlo).")
        self.set_state("preparing")
        threading.Thread(target=self._start_worker, args=(self.source_var.get(), name), daemon=True).start()

    def _start_worker(self, source: str, model_name: str):
        try:
            if self.whisper is None or self.whisper_name != model_name:
                self.whisper = appunti.load_whisper(model_name)
                self.whisper_name = model_name
            import queue as _q
            self.stop = threading.Event()
            audio_q: _q.Queue = _q.Queue()
            self.rec_t = threading.Thread(target=appunti.record_loop,
                                          args=(source, None, self.stop, audio_q, CHUNK), daemon=True)
            self.trn_t = threading.Thread(target=appunti.transcribe_loop,
                                          args=(self.whisper, audio_q, self.segments, self.trans_path),
                                          daemon=True)
            self.trn_t.start()
            self.rec_t.start()
            self.ui_q.put(("ready",))
        except Exception as exc:  # noqa: BLE001
            log_exc("avvio")
            self.ui_q.put(("start_failed", "Non riesco a preparare il riconoscimento vocale.\n\n"
                           "La prima volta serve internet per scaricarlo (poi funziona anche offline).\n\n"
                           f"Dettaglio: {exc}"))

    def begin_processing(self):
        self.duration = time.time() - self.t0
        self.status_var.set("Finisco di trascrivere l'ultima parte…")
        self.set_state("processing")
        threading.Thread(target=self._finish_worker, daemon=True).start()

    def _finish_worker(self):
        try:
            self.rec_t.join(timeout=15)
            self.trn_t.join()
            if not self.segments:
                self.ui_q.put(("no_speech",))
                return
            paragraphs = appunti.build_paragraphs(self.segments)
            self._make_and_save(paragraphs, self.duration, delete_transcript=True)
        except Exception as exc:  # noqa: BLE001
            log_exc("fine registrazione")
            self.ui_q.put(("failed", explain_error(exc, self.trans_path), str(self.trans_path)))

    def _make_and_save(self, paragraphs: list[str], duration, delete_transcript: bool):
        self.trans_path.write_text("\n\n".join(paragraphs), encoding="utf-8")
        try:
            backend = appunti.get_backend("auto", self.cfg.get("gguf") or None)
            self.ui_q.put(("log", f"Sto scrivendo gli appunti con: {backend.name}. "
                                  "Può servire qualche minuto, non chiudere la finestra."))
            notes = appunti.make_notes(backend, paragraphs)
        except Exception as exc:  # noqa: BLE001
            log_exc("creazione appunti")
            self.ui_q.put(("failed", explain_error(exc, self.trans_path), str(self.trans_path)))
            return
        md = appunti.assemble_markdown(notes, paragraphs, self.started, duration)
        self.md_path.write_text(md, encoding="utf-8")
        if delete_transcript:
            try:
                self.trans_path.unlink()
            except OSError:
                pass
        self.ui_q.put(("done", str(self.md_path), md))

    # ---------------------------------------------------------------- riprova / da trascrizione
    def retry_notes(self):
        if self.pending_transcript and self.pending_transcript.exists():
            self.notes_from_transcript(self.pending_transcript, delete_after=True)
        else:
            self.pick_transcript()

    def pick_transcript(self):
        if self.state != "idle":
            return
        p = filedialog.askopenfilename(title="Scegli una trascrizione salvata",
                                       initialdir=str(self.cfg["out_dir"]),
                                       filetypes=[("Trascrizioni", "*.txt"), ("Tutti i file", "*.*")])
        if p:
            self.notes_from_transcript(Path(p), delete_after=False)

    def notes_from_transcript(self, path: Path, delete_after: bool):
        self.apply_env()
        paragraphs = appunti.read_transcript(path)
        if not paragraphs:
            messagebox.showinfo("Trascrizione vuota", "Il file scelto non contiene testo.")
            return
        self.out_dir = Path(self.cfg["out_dir"])
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.started = datetime.now()
        stamp = f"{self.started:%Y%m%d_%H%M%S}"
        self.md_path = self.out_dir / f"appunti_{stamp}.md"
        self.trans_path = path
        self.retry_frame.pack_forget()
        self.result_frame.pack_forget()
        self.status_var.set("Sto scrivendo gli appunti…")
        self.set_state("processing")

        def work():
            try:
                self._make_and_save(paragraphs, None, delete_transcript=delete_after)
            except Exception as exc:  # noqa: BLE001
                log_exc("da trascrizione")
                self.ui_q.put(("failed", explain_error(exc, path), str(path)))

        threading.Thread(target=work, daemon=True).start()

    # ---------------------------------------------------------------- eventi dai thread
    def poll(self):
        try:
            while True:
                self.handle(self.ui_q.get_nowait())
        except queue.Empty:
            pass
        if self.state == "recording":
            el = int(time.time() - self.t0)
            self.timer_var.set(f"●  Registrazione in corso: {el // 60:02d}:{el % 60:02d}")
            if self.stop is not None and self.stop.is_set() and not self.user_stopped:
                self.user_stopped = True
                self.on_unexpected_stop()
        self.root.after(250, self.poll)

    def handle(self, ev: tuple):
        kind = ev[0]
        if kind == "log":
            msg = ev[1].strip()
            if msg.startswith("[errore]"):
                self.last_error = msg.replace("[errore]", "").strip()
            elif self.state != "recording" and msg:
                self.status_var.set(msg)
        elif kind == "text":
            self._append_text(self.live_txt, ev[1] + " ")
        elif kind == "level":
            if self.state == "recording":
                lv = ev[1]
                self.level_bar["value"] = min(100, int((lv ** 0.5) * 250))
                if lv < appunti.SILENCE_RMS:
                    self.silent_secs += 0.5
                else:
                    self.silent_secs = 0.0
                if self.silent_secs >= 20:
                    self.hint_var.set("⚠ Non sento nessun suono da 20 secondi. Controlla che l'audio stia "
                                      "partendo e che il volume non sia a zero (o prova l'altra opzione al "
                                      "passo 1).")
                else:
                    self.hint_var.set("")
        elif kind == "ready":
            self.t0 = time.time()
            self.set_state("recording")
            self.status_var.set("🔴  Sto ascoltando. Quando hai finito, premi il pulsante rosso.")
        elif kind == "start_failed":
            self.set_state("idle")
            self.status_var.set("Non sono riuscito a partire.")
            messagebox.showerror("Non riesco a partire", ev[1])
        elif kind == "no_speech":
            self.set_state("idle")
            self.status_var.set("Non ho sentito nessun parlato.")
            messagebox.showinfo(
                "Nessun parlato",
                "Non ho sentito nessuna voce, quindi non ho creato appunti.\n\n"
                "Controlla che l'audio fosse acceso e di aver scelto l'opzione giusta al passo 1.")
        elif kind == "failed":
            self.set_state("idle")
            self.status_var.set("Gli appunti non sono stati creati, ma la trascrizione è salva.")
            self.pending_transcript = Path(ev[2])
            self.retry_frame.pack(fill="x")
            messagebox.showwarning("Appunti non creati", ev[1])
        elif kind == "done":
            self.show_done(ev[1], ev[2])

    def on_unexpected_stop(self):
        detail = f"\n\nDettaglio: {self.last_error}" if self.last_error else ""
        messagebox.showwarning(
            "La registrazione si è fermata",
            "Non riesco più ad ascoltare l'audio." + detail +
            "\n\nSu Mac, l'audio del computer richiede un componente aggiuntivo (BlackHole): "
            "in alternativa scegli «Il microfono».\n\nCreo gli appunti con quello che ho sentito finora.")
        self.begin_processing()

    def show_done(self, md_path: str, md: str):
        self.md_path, self.md_text = Path(md_path), md
        render_md(self.notes_txt, md)
        self.nb.select(1)
        self.result_lbl.config(text=f"✅  Appunti pronti!  Salvati in:  {md_path}")
        self.result_frame.pack(fill="x")
        self.retry_frame.pack_forget()
        self.set_state("idle")
        self.status_var.set("Fatto! Puoi registrare di nuovo quando vuoi.")

    # ---------------------------------------------------------------- risultato
    def open_notes(self):
        try:
            open_path(self.md_path)
        except Exception:  # noqa: BLE001
            self.open_folder()

    def open_folder(self):
        try:
            Path(self.cfg["out_dir"]).mkdir(parents=True, exist_ok=True)
            open_path(self.cfg["out_dir"])
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Non riesco ad aprire la cartella", str(exc))

    def copy_notes(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.md_text)
        self.status_var.set("📋 Testo copiato (in formato Markdown). Ora puoi incollarlo dove vuoi.")

    # ---------------------------------------------------------------- chiusura / errori
    def on_close(self):
        if self.state in ("recording", "processing", "preparing"):
            msg = ("Sto ancora lavorando. Se chiudi adesso potresti perdere gli appunti.\n\nChiudo lo stesso?")
            if not messagebox.askyesno("Chiudere?", msg):
                return
        if self.stop is not None:
            self.stop.set()
        self.root.destroy()

    def on_tk_error(self, exc, val, tb):
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(f"\n--- {datetime.now():%Y-%m-%d %H:%M:%S} errore interfaccia\n")
                f.write("".join(traceback.format_exception(exc, val, tb)))
        except OSError:
            pass
        messagebox.showerror("Qualcosa non ha funzionato",
                             f"{val}\n\nSe il problema continua, i dettagli sono in:\n{LOG_PATH}")


def main() -> None:
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
