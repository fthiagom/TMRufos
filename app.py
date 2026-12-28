#!/usr/bin/env python3
import json
import os
import subprocess
import sys
import threading
import tkinter as tk
import urllib.request
from tkinter import filedialog, messagebox, scrolledtext, ttk

try:
    from PIL import Image, ImageEnhance, ImageTk
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

from core.devices import list_usb_devices
from core.hash_check import compute_hashes

CLUSTER_OPTIONS = {
    "Padrão": 0,
    "4096 bytes (4K)": 4096,
    "8192 bytes (8K)": 8192,
    "16384 bytes (16K)": 16384,
    "32768 bytes (32K)": 32768,
    "65536 bytes (64K)": 65536,
}

VENTOY_API_URL = "https://api.github.com/repos/ventoy/Ventoy/releases/latest"
CACHE_DIR = os.path.join(os.path.expanduser("~"), ".cache", "tmrufus")


def detect_dark_theme() -> bool:
    for schema, key in (
        ("org.gnome.desktop.interface", "color-scheme"),
        ("org.cinnamon.theme", "name"),
    ):
        try:
            res = subprocess.run(
                ["gsettings", "get", schema, key],
                capture_output=True, text=True, timeout=1,
            )
            if "dark" in res.stdout.lower():
                return True
        except Exception:
            pass
    return True


class TMRufusApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("TMRufus Linux - TM Informática")
        self.geometry("680x840")
        self.minsize(630, 740)

        self.dark = detect_dark_theme()
        self.devices = []
        self.iso_path = tk.StringVar()
        self.ventoy_tgz = tk.StringVar()
        self.ventoy_reserve_mb = tk.IntVar(value=0)
        self.bios_file = tk.StringVar()
        self.bios_rename = tk.StringVar()
        self.freedos_img = tk.StringVar()
        self.wim_index = tk.IntVar(value=1)

        self.include_fixed = tk.BooleanVar(value=False)
        self.mode = tk.StringVar(value="iso")
        self.scheme = tk.StringVar(value="GPT")
        self.fs_type = tk.StringVar(value="FAT32")
        self.cluster_choice = tk.StringVar(value="Padrão")
        self.vol_label = tk.StringVar(value="BOOT_USB")
        self.persistence_mb = tk.IntVar(value=0)
        self.bypass_tpm = tk.BooleanVar(value=True)
        self.bypass_account = tk.BooleanVar(value=True)
        self.disable_bitlocker = tk.BooleanVar(value=True)
        self.ensure_hybrid = tk.BooleanVar(value=True)

        self.running = False
        self.current_proc = None
        self._bg_photo = None
        self._bg_raw = None

        self._apply_theme()
        self._build_ui()
        self._load_bg_image()
        self.bind("<Configure>", self._on_resize_bg)
        self.refresh_devices()

    def _apply_theme(self):
        if self.dark:
            self.bg = "#181a1f"
            self.fg = "#f2f4f8"
            self.card = "#232730"
            self.accent = "#2ecc71"
        else:
            self.bg = "#f4f5f7"
            self.fg = "#16181d"
            self.card = "#ffffff"
            self.accent = "#1b7f4b"

        self.configure(bg=self.bg)
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(".", background=self.bg, foreground=self.fg, font=("Sans", 10))
        style.configure("TFrame", background=self.bg)
        style.configure("TLabelframe", background=self.bg, foreground=self.fg)
        style.configure("TLabelframe.Label", background=self.bg, foreground=self.fg, font=("Sans", 10, "bold"))
        style.configure("TLabel", background=self.bg, foreground=self.fg)
        style.configure("TCheckbutton", background=self.bg, foreground=self.fg)
        style.configure("TRadiobutton", background=self.bg, foreground=self.fg)
        style.configure("TButton", background=self.card, foreground=self.fg, padding=6)
        style.map("TButton", background=[("active", "#363c4a" if self.dark else "#dddddd")])
        style.configure("Accent.TButton", background=self.accent, foreground="#ffffff", font=("Sans", 10, "bold"), padding=8)
        style.map("Accent.TButton", background=[("active", "#27ae60")])
        style.configure("TEntry", fieldbackground=self.card, foreground=self.fg, insertcolor=self.fg)
        style.configure("TCombobox", fieldbackground=self.card, background=self.card, foreground=self.fg)
        style.configure("Horizontal.TProgressbar", troughcolor=self.card, background=self.accent)

    def _load_bg_image(self):
        if not HAS_PIL:
            self.log("Pillow não instalado (sudo apt install python3-pil python3-pil.imagetk) — usando cor sólida.")
            return
        base_dir = os.path.dirname(os.path.abspath(__file__))
        candidates = [
            os.path.join(base_dir, "logo.png"),
            os.path.join(base_dir, "assets", "logo.png"),
            os.path.join(base_dir, "assets", "tm_informatica_bg.png"),
        ]
        found = next((p for p in candidates if os.path.isfile(p)), None)
        if not found:
            self.log("logo.png não encontrada (usando cor sólida).")
            return
        try:
            img = Image.open(found).convert("RGBA")
            overlay = Image.new("RGBA", img.size, (16, 18, 24, 195) if self.dark else (244, 245, 247, 210))
            img = Image.alpha_composite(img, overlay).convert("RGB")
            img = ImageEnhance.Contrast(img).enhance(0.95)
            self._bg_raw = img
            self._render_bg(self.winfo_width() or 680, self.winfo_height() or 840)
        except Exception as e:
            self.log(f"Aviso ao carregar logo.png: {e}")

    def _render_bg(self, w: int, h: int):
        if not self._bg_raw or w < 10 or h < 10:
            return
        resized = self._bg_raw.resize((w, h), Image.Resampling.LANCZOS)
        self._bg_photo = ImageTk.PhotoImage(resized)
        if not hasattr(self, "lbl_bg"):
            self.lbl_bg = tk.Label(self, image=self._bg_photo, borderwidth=0)
            self.lbl_bg.place(x=0, y=0, relwidth=1, relheight=1)
            self.lbl_bg.lower()
        else:
            self.lbl_bg.configure(image=self._bg_photo)

    def _on_resize_bg(self, event):
        if event.widget is self:
            self._render_bg(event.width, event.height)

    def _build_ui(self):
        pad = {"padx": 12, "pady": 5}

        # 1. Dispositivo
        f_dev = ttk.LabelFrame(self, text="1. Dispositivo USB / Disco")
        f_dev.pack(fill="x", **pad)
        row_dev = ttk.Frame(f_dev)
        row_dev.pack(fill="x", padx=8, pady=5)
        self.combo_dev = ttk.Combobox(row_dev, state="readonly")
        self.combo_dev.pack(side="left", fill="x", expand=True)
        ttk.Button(row_dev, text="Atualizar", command=self.refresh_devices).pack(side="left", padx=(6, 0))
        ttk.Checkbutton(
            f_dev, text="Mostrar HDs externos / não removíveis",
            variable=self.include_fixed, command=self.refresh_devices,
        ).pack(anchor="w", padx=8, pady=(0, 5))

        # 2. Imagem ISO / IMG
        f_iso = ttk.LabelFrame(self, text="2. Imagem de Boot (ISO / IMG)")
        f_iso.pack(fill="x", **pad)
        row_iso = ttk.Frame(f_iso)
        row_iso.pack(fill="x", padx=8, pady=5)
        self.entry_iso = ttk.Entry(row_iso, textvariable=self.iso_path)
        self.entry_iso.pack(side="left", fill="x", expand=True)
        self.btn_pick_iso = ttk.Button(row_iso, text="Selecionar...", command=self.pick_iso)
        self.btn_pick_iso.pack(side="left", padx=(6, 0))
        self.btn_hash = ttk.Button(row_iso, text="Hash", command=self.calc_hash)
        self.btn_hash.pack(side="left", padx=(6, 0))

        # 3. Modo de Gravação e Opções
        f_opt = ttk.LabelFrame(self, text="3. Modo de Gravação e Opções")
        f_opt.pack(fill="x", **pad)

        row_mode1 = ttk.Frame(f_opt)
        row_mode1.pack(fill="x", padx=8, pady=(4, 2))
        ttk.Radiobutton(row_mode1, text="ISO Linux", value="iso", variable=self.mode, command=self._toggle_opts).pack(side="left", padx=(0, 12))
        ttk.Radiobutton(row_mode1, text="Windows 10/11", value="windows", variable=self.mode, command=self._toggle_opts).pack(side="left", padx=(0, 12))
        ttk.Radiobutton(row_mode1, text="Windows To Go", value="wintogo", variable=self.mode, command=self._toggle_opts).pack(side="left", padx=(0, 12))
        ttk.Radiobutton(row_mode1, text="Ventoy", value="ventoy", variable=self.mode, command=self._toggle_opts).pack(side="left")

        row_mode2 = ttk.Frame(f_opt)
        row_mode2.pack(fill="x", padx=8, pady=(0, 4))
        ttk.Radiobutton(row_mode2, text="Flash BIOS (Todas as placas)", value="bios", variable=self.mode, command=self._toggle_opts).pack(side="left", padx=(0, 14))
        ttk.Radiobutton(row_mode2, text="Modo DD (direto)", value="dd", variable=self.mode, command=self._toggle_opts).pack(side="left")

        grid_opt = ttk.Frame(f_opt)
        grid_opt.pack(fill="x", padx=8, pady=4)
        ttk.Label(grid_opt, text="Esquema:").grid(row=0, column=0, sticky="w", padx=(0, 6), pady=3)
        self.combo_scheme = ttk.Combobox(grid_opt, textvariable=self.scheme, values=["GPT", "MBR"], state="readonly", width=10)
        self.combo_scheme.grid(row=0, column=1, sticky="w", pady=3)

        ttk.Label(grid_opt, text="Sistema arq.:").grid(row=0, column=2, sticky="w", padx=(14, 6), pady=3)
        self.combo_fs = ttk.Combobox(grid_opt, textvariable=self.fs_type, values=["FAT32", "NTFS", "EXFAT", "EXT4"], state="readonly", width=10)
        self.combo_fs.grid(row=0, column=3, sticky="w", pady=3)

        ttk.Label(grid_opt, text="Cluster:").grid(row=0, column=4, sticky="w", padx=(14, 6), pady=3)
        self.combo_cluster = ttk.Combobox(grid_opt, textvariable=self.cluster_choice, values=list(CLUSTER_OPTIONS.keys()), state="readonly", width=16)
        self.combo_cluster.grid(row=0, column=5, sticky="w", pady=3)

        ttk.Label(grid_opt, text="Rótulo:").grid(row=1, column=0, sticky="w", padx=(0, 6), pady=3)
        self.entry_label = ttk.Entry(grid_opt, textvariable=self.vol_label, width=14)
        self.entry_label.grid(row=1, column=1, sticky="w", pady=3)

        ttk.Label(grid_opt, text="Persistência (MB):").grid(row=1, column=2, sticky="w", padx=(14, 6), pady=3)
        self.spin_persist = ttk.Spinbox(grid_opt, from_=0, to=65536, increment=512, textvariable=self.persistence_mb, width=10)
        self.spin_persist.grid(row=1, column=3, sticky="w", pady=3)

        f_flags = ttk.Frame(f_opt)
        f_flags.pack(fill="x", padx=8, pady=(2, 6))
        ttk.Checkbutton(
            f_flags,
            text="Limpar BitLocker na criação do disco + bloquear criptografia automática",
            variable=self.disable_bitlocker,
        ).pack(anchor="w")

        # Opção ISO Híbrida
        self.chk_hybrid = ttk.Checkbutton(
            f_flags,
            text="Inspecionar / aplicar ISO Híbrida (isohybrid para Legacy + UEFI)",
            variable=self.ensure_hybrid,
        )

        # Opções Windows
        self.f_win = ttk.Frame(f_flags)
        ttk.Checkbutton(self.f_win, text="Bypass TPM / Secure Boot / RAM / CPU (Win11)", variable=self.bypass_tpm).pack(anchor="w")
        ttk.Checkbutton(self.f_win, text="Bypass Conta Microsoft online (BypassNRO)", variable=self.bypass_account).pack(anchor="w")

        # Opções Windows To Go
        self.f_wintogo = ttk.Frame(f_flags)
        row_wtg = ttk.Frame(self.f_wintogo)
        row_wtg.pack(fill="x", pady=2)
        ttk.Label(row_wtg, text="Índice da edição no install.wim/esd (ex: 1=Home, 6=Pro):").pack(side="left", padx=(0, 6))
        ttk.Spinbox(row_wtg, from_=1, to=20, textvariable=self.wim_index, width=6).pack(side="left")

        # Opções Ventoy (download automático do GitHub + opção local)
        self.f_ventoy = ttk.Frame(f_flags)
        ttk.Label(
            self.f_ventoy,
            text="Deixe vazio para baixar automaticamente a versão mais recente do Ventoy (GitHub).",
        ).pack(anchor="w", pady=(0, 2))
        row_v = ttk.Frame(self.f_ventoy)
        row_v.pack(fill="x", pady=2)
        ttk.Label(row_v, text="Pacote local (opcional):").pack(side="left", padx=(0, 6))
        ttk.Entry(row_v, textvariable=self.ventoy_tgz).pack(side="left", fill="x", expand=True)
        ttk.Button(row_v, text="Buscar...", command=self.pick_ventoy).pack(side="left", padx=(6, 0))

        row_vr = ttk.Frame(self.f_ventoy)
        row_vr.pack(fill="x", pady=2)
        ttk.Label(row_vr, text="Espaço reservado (MB):").pack(side="left", padx=(0, 6))
        ttk.Spinbox(row_vr, from_=0, to=65536, increment=512, textvariable=self.ventoy_reserve_mb, width=10).pack(side="left")

        # Opções Flash BIOS
        self.f_bios = ttk.Frame(f_flags)
        row_b1 = ttk.Frame(self.f_bios)
        row_b1.pack(fill="x", pady=2)
        ttk.Label(row_b1, text="Arquivo BIOS (.CAP/.ROM/.BIN):").pack(side="left", padx=(0, 6))
        ttk.Entry(row_b1, textvariable=self.bios_file).pack(side="left", fill="x", expand=True)
        ttk.Button(row_b1, text="Buscar...", command=self.pick_bios).pack(side="left", padx=(6, 0))

        row_b2 = ttk.Frame(self.f_bios)
        row_b2.pack(fill="x", pady=2)
        ttk.Label(row_b2, text="Renomear p/ Flashback (opcional):").pack(side="left", padx=(0, 6))
        ttk.Entry(row_b2, textvariable=self.bios_rename, width=22).pack(side="left")
        ttk.Label(row_b2, text=" (ex: MSI.ROM, GIGABYTE.BIN)").pack(side="left")

        row_b3 = ttk.Frame(self.f_bios)
        row_b3.pack(fill="x", pady=2)
        ttk.Label(row_b3, text="Base FreeDOS .img (opcional):").pack(side="left", padx=(0, 6))
        ttk.Entry(row_b3, textvariable=self.freedos_img).pack(side="left", fill="x", expand=True)
        ttk.Button(row_b3, text="Buscar...", command=self.pick_freedos).pack(side="left", padx=(6, 0))

        # Ações
        row_act = ttk.Frame(self)
        row_act.pack(fill="x", padx=12, pady=6)
        self.btn_start = ttk.Button(row_act, text="INICIAR GRAVAÇÃO", style="Accent.TButton", command=self.start_burn)
        self.btn_start.pack(side="left", fill="x", expand=True)
        ttk.Button(row_act, text="Testar Bad Blocks...", command=self.open_badblocks_dialog).pack(side="left", padx=(8, 0))

        # Progresso
        f_prog = ttk.Frame(self)
        f_prog.pack(fill="x", padx=12, pady=4)
        self.progress = ttk.Progressbar(f_prog, mode="determinate", maximum=100)
        self.progress.pack(fill="x")
        self.lbl_status = ttk.Label(f_prog, text="Pronto.")
        self.lbl_status.pack(anchor="w", pady=(3, 0))

        # Log
        f_log = ttk.LabelFrame(self, text="Log")
        f_log.pack(fill="both", expand=True, padx=12, pady=(4, 12))
        self.txt_log = scrolledtext.ScrolledText(
            f_log, height=10, bg=self.card, fg=self.fg,
            insertbackground=self.fg, font=("Monospace", 9), relief="flat",
        )
        self.txt_log.pack(fill="both", expand=True, padx=6, pady=6)

        self._toggle_opts()

    def _toggle_opts(self):
        m = self.mode.get()
        is_dd = m == "dd"
        is_win = m == "windows"
        is_wtg = m == "wintogo"
        is_ventoy = m == "ventoy"
        is_bios = m == "bios"

        self.combo_scheme.configure(state="disabled" if (is_dd or is_wtg or is_bios) else "readonly")
        self.combo_fs.configure(state="disabled" if (is_dd or is_wtg or is_ventoy or is_bios) else "readonly")
        self.combo_cluster.configure(state="disabled" if (is_dd or is_ventoy) else "readonly")
        self.entry_label.configure(state="disabled" if (is_dd or is_ventoy) else "normal")
        self.spin_persist.configure(state="normal" if m == "iso" else "disabled")

        iso_state = "disabled" if (is_ventoy or is_bios) else "normal"
        self.entry_iso.configure(state=iso_state)
        self.btn_pick_iso.configure(state=iso_state)
        self.btn_hash.configure(state=iso_state)

        for widget in (self.chk_hybrid, self.f_win, self.f_wintogo, self.f_ventoy, self.f_bios):
            widget.pack_forget()

        if m in ("iso", "dd"):
            self.chk_hybrid.pack(anchor="w", pady=(2, 0))
        if is_win:
            self.f_win.pack(fill="x", pady=(2, 0))
        elif is_wtg:
            self.scheme.set("GPT")
            self.fs_type.set("NTFS")
            self.f_wintogo.pack(fill="x", pady=(4, 0))
        elif is_ventoy:
            self.f_ventoy.pack(fill="x", pady=(4, 0))
        elif is_bios:
            self.scheme.set("MBR")
            self.fs_type.set("FAT32")
            if self.vol_label.get() == "BOOT_USB":
                self.vol_label.set("BIOS_FLASH")
            self.f_bios.pack(fill="x", pady=(4, 0))

    def log(self, msg: str):
        self.after(0, lambda: (
            self.txt_log.insert("end", msg + "\n"),
            self.txt_log.see("end"),
        ))

    def set_status(self, text: str, pct: float = None):
        def _upd():
            self.lbl_status.config(text=text)
            if pct is not None:
                self.progress["value"] = max(0, min(100, pct))
        self.after(0, _upd)

    def refresh_devices(self):
        try:
            self.devices = list_usb_devices(include_fixed=self.include_fixed.get())
            labels = [d.label() for d in self.devices]
            self.combo_dev["values"] = labels
            if labels:
                self.combo_dev.current(0)
            else:
                self.combo_dev.set("")
            self.log(f"{len(self.devices)} dispositivo(s) encontrado(s).")
        except Exception as e:
            messagebox.showerror("Erro ao listar dispositivos", str(e))

    def pick_iso(self):
        path = filedialog.askopenfilename(
            title="Selecionar imagem",
            filetypes=[("Imagens ISO/IMG", "*.iso *.img *.ISO *.IMG"), ("Todos os arquivos", "*.*")],
        )
        if path:
            self.iso_path.set(path)
            base = os.path.splitext(os.path.basename(path))[0].upper()
            if "WIN" in base and self.mode.get() == "iso":
                self.mode.set("windows")
                self._toggle_opts()
            self.vol_label.set(base.replace(" ", "_")[:11] or "BOOT_USB")

    def pick_ventoy(self):
        path = filedialog.askopenfilename(
            title="Selecionar pacote Ventoy (.tar.gz)",
            filetypes=[("Pacote Ventoy", "*.tar.gz *.tgz"), ("Todos os arquivos", "*.*")],
        )
        if path:
            self.ventoy_tgz.set(path)

    def pick_bios(self):
        path = filedialog.askopenfilename(
            title="Selecionar arquivo de BIOS",
            filetypes=[
                ("Arquivos BIOS", "*.cap *.rom *.bin *.bio *.fd *.CAP *.ROM *.BIN *.BIO *.FD"),
                ("Todos os arquivos", "*.*"),
            ],
        )
        if path:
            self.bios_file.set(path)

    def pick_freedos(self):
        path = filedialog.askopenfilename(
            title="Selecionar imagem FreeDOS (.img)",
            filetypes=[("Imagem IMG", "*.img *.IMG"), ("Todos os arquivos", "*.*")],
        )
        if path:
            self.freedos_img.set(path)

    def download_ventoy_latest(self) -> str:
        """Consulta a API do GitHub e baixa o ventoy-*-linux.tar.gz mais recente (com cache)."""
        os.makedirs(CACHE_DIR, exist_ok=True)
        self.log("Consultando versão mais recente do Ventoy no GitHub...")
        self.set_status("Consultando GitHub (Ventoy)...", 0)

        req = urllib.request.Request(
            VENTOY_API_URL,
            headers={"User-Agent": "TMRufus-Linux"},
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            release = json.loads(resp.read().decode("utf-8"))

        asset = None
        for a in release.get("assets", []):
            name = a.get("name", "")
            if name.endswith("-linux.tar.gz"):
                asset = a
                break
        if not asset:
            raise RuntimeError("Pacote ventoy-*-linux.tar.gz não encontrado na release oficial.")

        filename = asset["name"]
        dl_url = asset["browser_download_url"]
        total_size = int(asset.get("size") or 0)
        cached_path = os.path.join(CACHE_DIR, filename)

        if os.path.isfile(cached_path) and (total_size == 0 or os.path.getsize(cached_path) == total_size):
            self.log(f"Usando Ventoy em cache: {cached_path}")
            return cached_path

        self.log(f"Baixando {filename}...")
        tmp_path = cached_path + ".part"
        dl_req = urllib.request.Request(dl_url, headers={"User-Agent": "TMRufus-Linux"})
        done = 0
        with urllib.request.urlopen(dl_req, timeout=60) as resp, open(tmp_path, "wb") as out:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if total_size > 0:
                    pct = (done / total_size) * 100
                    self.set_status(
                        f"Baixando {filename}: {pct:.1f}% ({done / (1024 * 1024):.1f} MB)",
                        pct,
                    )

        os.replace(tmp_path, cached_path)
        self.log(f"Download concluído: {cached_path}")
        return cached_path

    def calc_hash(self):
        path = self.iso_path.get().strip()
        if not path or not os.path.isfile(path):
            messagebox.showwarning("Aviso", "Selecione um arquivo ISO/IMG válido primeiro.")
            return

        def worker():
            self.log(f"Calculando hashes de {os.path.basename(path)}...")
            try:
                hashes = compute_hashes(
                    path,
                    progress_cb=lambda d, t: self.set_status(
                        f"Calculando hash... {(d / max(1, t)) * 100:.1f}%",
                        (d / max(1, t)) * 100,
                    ),
                )
                for k, v in hashes.items():
                    self.log(f"{k}: {v}")
                self.set_status("Hash concluído.", 100)
            except Exception as e:
                self.log(f"Erro no hash: {e}")
                self.set_status("Erro ao calcular hash.")

        threading.Thread(target=worker, daemon=True).start()

    def _selected_device(self):
        idx = self.combo_dev.current()
        if idx < 0 or idx >= len(self.devices):
            return None
        return self.devices[idx]

    def _run_helper(self, args):
        helper_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pkexec_helper.py")
        cmd = ["pkexec", sys.executable, helper_path] + args
        self.running = True
        self.after(0, lambda: self.btn_start.config(state="disabled"))

        def worker():
            try:
                self.current_proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                assert self.current_proc.stdout is not None
                for raw in self.current_proc.stdout:
                    line = raw.strip()
                    if not line:
                        continue
                    try:
                        evt = json.loads(line)
                    except json.JSONDecodeError:
                        self.log(line)
                        continue
                    kind = evt.get("event")
                    if kind == "log":
                        self.log(evt.get("msg", ""))
                    elif kind == "progress":
                        d = evt.get("done", 0)
                        t = max(1, evt.get("total", 1))
                        spd = evt.get("speed_mbs", 0)
                        pct = (d / t) * 100
                        self.set_status(f"Gravando: {pct:.1f}% ({spd:.1f} MB/s)", pct)
                    elif kind == "done":
                        msg = evt.get("msg", "Concluído.")
                        self.log(msg)
                        self.set_status(msg, 100)
                        self.after(0, lambda m=msg: messagebox.showinfo("Concluído", m))
                    elif kind == "error":
                        msg = evt.get("msg", "Falha desconhecida.")
                        self.log(f"ERRO: {msg}")
                        self.set_status("Erro na operação.")
                        self.after(0, lambda m=msg: messagebox.showerror("Erro", m))
                self.current_proc.wait()
            except Exception as e:
                self.log(f"Falha ao executar helper: {e}")
                self.set_status("Erro.")
            finally:
                self.running = False
                self.current_proc = None
                self.after(0, lambda: self.btn_start.config(state="normal"))

        threading.Thread(target=worker, daemon=True).start()

    def start_burn(self):
        if self.running:
            return
        dev = self._selected_device()
        if not dev:
            messagebox.showwarning("Aviso", "Selecione um dispositivo USB.")
            return

        mode = self.mode.get()
        if mode == "bios":
            bf = self.bios_file.get().strip()
            if not bf or not os.path.isfile(bf):
                messagebox.showwarning("Aviso", "Selecione o arquivo de BIOS (.CAP, .ROM, .BIN, etc.).")
                return
        elif mode != "ventoy":
            iso = self.iso_path.get().strip()
            if not iso or not os.path.isfile(iso):
                messagebox.showwarning("Aviso", "Selecione um arquivo ISO/IMG válido.")
                return

        if not messagebox.askyesno(
            "Confirmar gravação",
            f"ATENÇÃO: TODOS os dados em {dev.label()} serão APAGADOS.\n\nDeseja continuar?",
        ):
            return

        cluster_bytes = CLUSTER_OPTIONS.get(self.cluster_choice.get(), 0)
        args = [
            "--mode", mode,
            "--dev", dev.path,
            "--scheme", self.scheme.get(),
            "--fs", self.fs_type.get(),
            "--cluster-bytes", str(cluster_bytes),
            "--label", self.vol_label.get().strip() or "BOOT_USB",
            "--persistence-mb", str(self.persistence_mb.get() or 0),
        ]

        if self.bypass_tpm.get():
            args.append("--bypass-tpm")
        if self.bypass_account.get():
            args.append("--bypass-account")
        if self.disable_bitlocker.get():
            args.append("--disable-bitlocker")
        if self.ensure_hybrid.get() and mode in ("iso", "dd"):
            args.append("--ensure-hybrid")

        if mode == "ventoy":
            vtgz = self.ventoy_tgz.get().strip()
            if vtgz and os.path.isfile(vtgz):
                args.extend([
                    "--ventoy-tgz", vtgz,
                    "--ventoy-reserve-mb", str(self.ventoy_reserve_mb.get() or 0),
                ])
                self.set_status("Iniciando...", 0)
                self._run_helper(args)
            else:
                # Baixa automaticamente do GitHub antes de chamar o helper
                self.running = True
                self.btn_start.config(state="disabled")

                def dl_and_run():
                    try:
                        downloaded = self.download_ventoy_latest()
                        args.extend([
                            "--ventoy-tgz", downloaded,
                            "--ventoy-reserve-mb", str(self.ventoy_reserve_mb.get() or 0),
                        ])
                        self.set_status("Instalando Ventoy...", 0)
                        self._run_helper(args)
                    except Exception as e:
                        self.running = False
                        self.log(f"ERRO ao baixar Ventoy: {e}")
                        self.set_status("Erro ao baixar Ventoy.")
                        self.after(0, lambda: self.btn_start.config(state="normal"))
                        self.after(0, lambda err=str(e): messagebox.showerror("Erro no download", err))

                threading.Thread(target=dl_and_run, daemon=True).start()
            return

        if mode == "bios":
            args.extend([
                "--bios-file", self.bios_file.get().strip(),
                "--bios-rename", self.bios_rename.get().strip(),
                "--freedos-img", self.freedos_img.get().strip(),
            ])
        elif mode == "wintogo":
            args.extend([
                "--iso", self.iso_path.get().strip(),
                "--wim-index", str(self.wim_index.get() or 1),
            ])
        else:
            args.extend(["--iso", self.iso_path.get().strip()])

        self.set_status("Iniciando...", 0)
        self._run_helper(args)

    def open_badblocks_dialog(self):
        if self.running:
            return
        dev = self._selected_device()
        if not dev:
            messagebox.showwarning("Aviso", "Selecione um dispositivo USB.")
            return

        dlg = tk.Toplevel(self)
        dlg.title("Configurar Teste de Bad Blocks")
        dlg.configure(bg=self.bg)
        dlg.resizable(False, False)
        dlg.transient(self)
        dlg.grab_set()

        bb_write = tk.BooleanVar(value=False)
        bb_passes = tk.IntVar(value=1)

        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text=f"Dispositivo: {dev.label()}").pack(anchor="w", pady=(0, 8))
        ttk.Radiobutton(frm, text="Somente leitura (-sv) — preserva os dados", value=False, variable=bb_write).pack(anchor="w", pady=2)
        ttk.Radiobutton(frm, text="Escrita + Leitura (-wsv) — DESTRUTIVO (apaga tudo)", value=True, variable=bb_write).pack(anchor="w", pady=2)

        row_p = ttk.Frame(frm)
        row_p.pack(fill="x", pady=(10, 12))
        ttk.Label(row_p, text="Número de passes:").pack(side="left", padx=(0, 8))
        ttk.Spinbox(row_p, from_=1, to=4, textvariable=bb_passes, width=6).pack(side="left")

        def confirm():
            is_w = bb_write.get()
            passes = bb_passes.get()
            if is_w and not messagebox.askyesno(
                "Confirmar teste destrutivo",
                f"ATENÇÃO: O modo Escrita + Leitura vai APAGAR TUDO em {dev.label()}.\n\nContinuar?",
                parent=dlg,
            ):
                return
            dlg.destroy()
            args = ["--mode", "badblocks", "--dev", dev.path, "--badblocks-passes", str(passes)]
            if is_w:
                args.append("--badblocks-write")
            self.set_status("Verificando bad blocks...", 0)
            self._run_helper(args)

        row_btn = ttk.Frame(frm)
        row_btn.pack(fill="x")
        ttk.Button(row_btn, text="Cancelar", command=dlg.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(row_btn, text="Iniciar Teste", style="Accent.TButton", command=confirm).pack(side="right")


if __name__ == "__main__":
    app = TMRufusApp()
    app.mainloop()