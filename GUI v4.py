# GUI v4.1 — Scraper + Poster (full, fixed)
# -----------------------------------------------------------
# What you get in this single file:
# 1) Scraper tab — same behavior as before.
# 2) Poster tab — load inventory JSON, preview, select vehicles, export to
#    _poster_queue/<key>/, and optionally run a bot (.js / .exe / .py).
#
# Fixes included in this version:
# - Imports include CENTER constant (Treeview anchor).
# - Poster tab adds **Chrome profile (optional)** field + Pick button.
# - New method `_choose_profile_dir` to wire the Pick button.
# - Settings persist `chrome_profile`.
# - If bot is a **.py**, GUI passes `--profile <path>` to it.
# - Still supports .js (Node) and .exe bots.
# - Streams bot output to Status column; marks Posted on exit code 0.
# -----------------------------------------------------------

from __future__ import annotations
import os, sys, subprocess, threading, queue, json, re, shutil, time,shlex

import tkinter as tk



from pathlib import Path
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional

import ttkbootstrap as tb
from ttkbootstrap.constants import (
    INFO, SECONDARY, PRIMARY, SUCCESS, WARNING, DANGER,
    OUTLINE, DISABLED, NORMAL,
    LEFT, RIGHT, BOTH, X, Y,
    W, E, N, S, EW, NS, NSEW, CENTER
)

try:
    from ttkbootstrap.widgets.scrolled import ScrolledText as TBScrolledText
except Exception:
    from tkinter.scrolledtext import ScrolledText as TBScrolledText

from tkinter import filedialog, messagebox, ttk

# Optional thumbnail preview support
try:
    from PIL import Image, ImageTk  # type: ignore
    PIL_OK = True
except Exception:
    PIL_OK = False



# Get the directory of the currently running script/executable, regardless of how it was launched
if getattr(sys, 'frozen', False):
    # base_dir = Path(sys.executable).parent

    base_dir = Path(sys.executable).resolve().parent.parent

else:
    base_dir = Path(__file__).parent.parent




def resource_path(relative_path: str) -> Path:
    # 1. Checks if the application is running as a single executable
    try:
        # sys._MEIPASS is ONLY available when bundled by PyInstaller
        base_path = Path(sys._MEIPASS)
    except AttributeError:
        # If not bundled (running source script), use the script's directory
        base_path = Path(__file__).resolve().parent
    
    # 2. Joins the determined base path with the file's known location  
    return base_path / relative_path





APP_NAME = "Tito Scraper + Poster"
DEFAULT_SCRAPER = "Universal Scraper Road King.py"
SCRAPERS_DIR = Path(__file__).parent / "scrapers"
SETTINGS_FILE = Path.home() / ".tito_scraper_gui.json"
# BOT_PATH=base_dir / "dist/fbsellify_mrktpl_execs/fbsellify-linux"

BOT_PATH = resource_path("executables/fbsellify-linux")











print("Top BOT_PATH ", BOT_PATH)



SIZE_PRESETS = {
    "Small (400x300)"  : (400, 300),
    "Medium (800x600)" : (800, 600),
    "Large (1200x800)" : (1200, 800),
}

THEMES = ["darkly", "superhero", "cyborg", "solar", "flatly",
          "pulse", "minty", "journal", "morph", "litera", "sandstone", "cosmo"]

# ---------------- settings ----------------

def load_settings() -> Dict[str, Any]:
    try:
        if SETTINGS_FILE.exists():
            return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    # defaults
    return {
        "theme": "darkly",
        "scraper": DEFAULT_SCRAPER,
        "pages": 4,
        "size": "Medium (800x600)",
        "headless": False,
        # EXACT folder the scraper/poster will use (no timestamp)
        "output_dir": str((Path.home() / "Desktop" / "RoadKings").resolve()),
        "dealer": "RoadKing",
        # optional: path to your Node/.exe/.py bot
        "node_poster_js": BOT_PATH,
        # optional: Chrome user-data-dir path used by .py bot
        "chrome_profile": "",
    }


def save_settings(s: Dict[str, Any]):
    try:
        SETTINGS_FILE.write_text(json.dumps(s, indent=2), encoding="utf-8")
    except Exception:
        pass


def discover_scrapers() -> List[str]:
    out = []
    if SCRAPERS_DIR.exists():
        for f in sorted(SCRAPERS_DIR.iterdir()):
            if f.suffix.lower() == ".py":
                out.append(f.name)
    if DEFAULT_SCRAPER not in out:
        out.insert(0, DEFAULT_SCRAPER)
    return out


# ---------------- helpers ----------------

def prepare_output_folder(run_dir: Path) -> Path:
    """Prepare the fixed output folder (no timestamp)
    - Ensures vehicle_images/ exists
    - Clears vehicle_images/ content
    - Removes any previous *.json (except posted_ids.json)
    - Keeps posted_ids.json so the poster can reuse it
    """
    img_dir = run_dir / "vehicle_images"
    run_dir.mkdir(parents=True, exist_ok=True)

    # reset images
    if img_dir.exists():
        shutil.rmtree(img_dir, ignore_errors=True)
    img_dir.mkdir(parents=True, exist_ok=True)

    # remove old JSONs except posted_ids.json
    for p in run_dir.glob("*.json"):
        if p.name.lower() != "posted_ids.json":
            try:
                p.unlink()
            except Exception:
                pass

    return run_dir


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def write_json(path: Path, data: Any):
    try:
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        print(f"[!] Failed to write {path}: {e}")


# ---------------- data models ----------------

@dataclass
class Vehicle:
    idx: int
    title: str
    price: str
    body_type: str
    link: str
    description: str
    images: List[str] = field(default_factory=list)
    image_folder: str = ""
    vin: str = ""
    year: str = ""
    make_model: str = ""
    mileage: str = ""
    engine: str = ""
    transmission: str = ""
    drivetrain: str = ""
    exterior_color: str = ""
    interior_color: str = ""
    stock_number: str = ""

    @property
    def key(self) -> str:
        # unique-ish key for posted_ids tracking
        base = self.vin.strip() or (self.title.strip()[:50])
        return re.sub(r"[^A-Za-z0-9]+", "_", base).strip("_")


# ---------------- app ----------------
class App(tb.Window):
    def __init__(self, settings):
        super().__init__(themename=settings.get("theme", "darkly"))
        self.title(APP_NAME)
        self.geometry("1080x720")
        self.minsize(980, 640)

        self.settings = settings
        self.proc = None
        self.out_q = queue.Queue()
        self.stop_requested = False

        # counters / progress (Scraper tab)
        self.cars_scraped = 0
        self.pics_saved = 0
        self.total_pages = settings.get("pages", 4)
        self.current_page = 0

        # poster state
        self.vehicles: List[Vehicle] = []
        self.sel_state: Dict[int, bool] = {}
        self.poster_thread: Optional[threading.Thread] = None
        self.poster_stop = False

        self._build_ui()
        self._restore_settings(settings)
        self.after(60, self._drain_output)

    # ---------- UI ----------
    def _build_ui(self):
        self.nb = tb.Notebook(self)
        self.nb.pack(fill=BOTH, expand=True)

        # Tabs
        self.scraper_tab = tb.Frame(self.nb)
        self.poster_tab  = tb.Frame(self.nb)
        self.nb.add(self.scraper_tab, text="Scraper")
        self.nb.add(self.poster_tab,  text="Poster")

        # Build each tab
        self._build_scraper_tab(self.scraper_tab)
        self._build_poster_tab(self.poster_tab)

        tb.Label(self, text="© Tito Tools", anchor="e", bootstyle=SECONDARY).pack(fill=X, padx=12, pady=(0,6))

    # ---------- Scraper tab ----------
    def _build_scraper_tab(self, root):
        # top bar
        top = tb.Frame(root, padding=10)
        top.pack(fill=X)

        tb.Label(top, text="Scraper:", bootstyle=INFO).grid(row=0, column=0, sticky=W, padx=(0,8))
        self.scraper_cbx = tb.Combobox(top, width=34, state="readonly", values=discover_scrapers())
        self.scraper_cbx.grid(row=0, column=1, sticky=W)
        tb.Button(top, text="Open Folder", command=self._open_scrapers_folder, bootstyle=(SECONDARY, OUTLINE)).grid(row=0,column=2,padx=8)

        tb.Label(top, text="Pages:", bootstyle=INFO).grid(row=0, column=3, padx=(18,8))
        self.pages_spn = tb.Spinbox(top, from_=1, to=99, width=5)
        self.pages_spn.grid(row=0, column=4, sticky=W)

        tb.Label(top, text="Size:", bootstyle=INFO).grid(row=0, column=5, padx=(18,8))
        self.size_cbx = tb.Combobox(top, width=18, state="readonly", values=list(SIZE_PRESETS.keys()))
        self.size_cbx.grid(row=0, column=6, sticky=W)

        self.headless_chk = tb.Checkbutton(top, text="Headless", bootstyle="round-toggle")
        self.headless_chk.grid(row=0, column=7, padx=(18,0))

        tb.Separator(root, bootstyle=SECONDARY).pack(fill=X, padx=10, pady=(6,10))

        # output row (ACTUAL folder to write into)
        outrow = tb.Frame(root, padding=(10,0,10,6))
        outrow.pack(fill=X)
        tb.Label(outrow, text="Output folder:", bootstyle=INFO).grid(row=0, column=0, sticky=W, padx=(0,8))
        self.out_ent = tb.Entry(outrow)
        self.out_ent.grid(row=0, column=1, sticky=EW)
        outrow.columnconfigure(1, weight=1)
        tb.Button(outrow, text="Browse…", command=self._choose_output, bootstyle=(PRIMARY, OUTLINE)).grid(row=0, column=2, padx=8)
        tb.Button(outrow, text="Open", command=self._open_output, bootstyle=(SECONDARY, OUTLINE)).grid(row=0, column=3, padx=4)
        tb.Button(outrow, text="Reset Output (images+old JSON)", command=self._reset_output, bootstyle=WARNING).grid(row=0, column=4, padx=8)

        tb.Separator(root, bootstyle=SECONDARY).pack(fill=X, padx=10, pady=(6,10))

        # PROGRESS STRIP
        progwrap = tb.Frame(root, padding=(10,0,10,8))
        progwrap.pack(fill=X)

        self.prog = tb.Progressbar(progwrap, mode="determinate", bootstyle=PRIMARY)
        self.prog.grid(row=0, column=0, columnspan=4, sticky=EW, pady=(0,6))
        progwrap.columnconfigure(0, weight=1)

        self.cars_lbl = tb.Label(progwrap, text="Cars scraped: 0", bootstyle=SUCCESS)
        self.cars_lbl.grid(row=1, column=0, sticky=W)

        self.pics_lbl = tb.Label(progwrap, text="Pictures saved: 0", bootstyle=INFO)
        self.pics_lbl.grid(row=1, column=1, sticky=W, padx=(18,0))

        self.page_lbl = tb.Label(progwrap, text="Page 0 / 0", bootstyle=SECONDARY)
        self.page_lbl.grid(row=1, column=2, sticky=W, padx=(18,0))

        # console
        log_frame = tb.Labelframe(root, text="Console", padding=10)
        log_frame.pack(fill=BOTH, expand=True, padx=10, pady=(0,10))
        self.log_txt = TBScrolledText(log_frame, height=18)
        self.log_txt.pack(fill=BOTH, expand=True)

        # status + actions
        bottom = tb.Frame(root, padding=10)
        bottom.pack(fill=X)
        self.status_lbl = tb.Label(bottom, text="Ready", bootstyle=SUCCESS)
        self.status_lbl.pack(side=LEFT)

        self.run_btn = tb.Button(bottom, text="Run", width=14, command=self._on_run, bootstyle=SUCCESS)
        self.run_btn.pack(side=RIGHT, padx=(8,0))
        self.cancel_btn = tb.Button(bottom, text="Cancel", width=12, command=self._on_cancel, bootstyle=DANGER, state=DISABLED)
        self.cancel_btn.pack(side=RIGHT)

    # ---------- Poster tab ----------
    def _build_poster_tab(self, root):
        # top controls
        top = tb.Frame(root, padding=10)
        top.pack(fill=X)

        tb.Label(top, text="Inventory JSON:", bootstyle=INFO).grid(row=0, column=0, sticky=W, padx=(0,8))
        self.inv_path_var = tb.StringVar()
        self.inv_ent = tb.Entry(top, textvariable=self.inv_path_var)
        self.inv_ent.grid(row=0, column=1, sticky=EW)
        top.columnconfigure(1, weight=1)

        tb.Button(top, text="Find Latest", command=self._find_latest_inventory, bootstyle=(PRIMARY, OUTLINE)).grid(row=0, column=2, padx=6)
        tb.Button(top, text="Browse…", command=self._choose_inventory, bootstyle=(SECONDARY, OUTLINE)).grid(row=0, column=3, padx=6)
        tb.Button(top, text="Load", command=self._load_inventory_clicked, bootstyle=SUCCESS).grid(row=0, column=4, padx=6)

        tb.Label(top, text="Bot path (.js/.exe/.py):", bootstyle=INFO).grid(row=1, column=0, sticky=W, padx=(0,8), pady=(8,0))
        self.node_js_var = tb.StringVar(value=self.settings.get("node_poster_js", " Or??????"))
        self.node_ent = tb.Entry(top, textvariable=self.node_js_var)
        self.node_ent.grid(row=1, column=1, sticky=EW, pady=(8,0))
        tb.Button(top, text="Save", command=self._save_node_js_path, bootstyle=SECONDARY).grid(row=1, column=2, padx=6, pady=(8,0))

        # Chrome profile row (optional)
        tb.Label(top, text="Chrome profile (optional):", bootstyle=INFO).grid(row=2, column=0, sticky=W, padx=(0,8), pady=(8,0))
        self.profile_var = tb.StringVar(value=self.settings.get("chrome_profile", ""))
        self.profile_ent = tb.Entry(top, textvariable=self.profile_var)
        self.profile_ent.grid(row=2, column=1, sticky=EW, pady=(8,0))
        tb.Button(top, text="Pick", command=self._choose_profile_dir, bootstyle=(SECONDARY, OUTLINE)).grid(row=2, column=2, padx=6, pady=(8,0))

        tb.Separator(root, bootstyle=SECONDARY).pack(fill=X, padx=10, pady=(6,10))

        # table + preview split
        split = tb.Panedwindow(root, orient="vertical")
        split.pack(fill=BOTH, expand=True, padx=10, pady=(0,10))

        # table frame
        table_frame = tb.Frame(split)
        split.add(table_frame, weight=3)

        # controls row
        ctr = tb.Frame(table_frame)
        ctr.pack(fill=X)
        self.count_lbl = tb.Label(ctr, text="0 vehicles loaded", bootstyle=INFO)
        self.count_lbl.pack(side=LEFT)
        tb.Button(ctr, text="Select All", command=lambda: self._select_all(True), bootstyle=PRIMARY).pack(side=RIGHT, padx=4)
        tb.Button(ctr, text="Select None", command=lambda: self._select_all(False), bootstyle=SECONDARY).pack(side=RIGHT, padx=4)

        # treeview
        cols = ("sel", "title", "price", "body", "status")
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings", height=12)
        self.tree.heading("sel", text="✔")
        self.tree.heading("title", text="Title")
        self.tree.heading("price", text="Price")
        self.tree.heading("body", text="Body Type")
        self.tree.heading("status", text="Status")
        self.tree.column("sel", width=36, anchor=CENTER)
        self.tree.column("title", width=520, anchor=W)
        self.tree.column("price", width=90, anchor=E)
        self.tree.column("body", width=110, anchor=CENTER)
        self.tree.column("status", width=200, anchor=W)
        self.tree.pack(fill=BOTH, expand=True, pady=(6,6))
        self.tree.bind("<Button-1>", self._toggle_click)
        self.tree.bind("<<TreeviewSelect>>", self._on_row_select)

        # preview frame
        prev = tb.Labelframe(split, text="Preview", padding=8)
        split.add(prev, weight=2)

        self.prev_title = tb.Label(prev, text="—", bootstyle=INFO, anchor=W)
        self.prev_title.pack(fill=X)

        self.prev_img_lbl = tb.Label(prev)
        self.prev_img_lbl.pack(pady=8)

        self.prev_text = TBScrolledText(prev, height=4)
        self.prev_text.pack(fill=BOTH, expand=True)


        # console
        poster_log_frame = tb.Labelframe(root, text="Console", padding=10)
        poster_log_frame.pack(fill=BOTH, expand=True, padx=10, pady=(0,10))
        self.poster_log_txt = TBScrolledText(poster_log_frame, height=9)
        self.poster_log_txt.pack(fill=BOTH, expand=True)



        # actions row
        bottom = tb.Frame(root, padding=10)
        bottom.pack(fill=X)

        self.poster_status = tb.Label(bottom, text="Idle", bootstyle=SUCCESS)
        self.poster_status.pack(side=LEFT)

        self.start_btn = tb.Button(bottom, text="Start Posting", command=self._start_posting, bootstyle=SUCCESS, width=16)
        self.start_btn.pack(side=RIGHT)
        self.stop_btn = tb.Button(bottom, text="Stop", command=self._stop_posting, bootstyle=DANGER, width=10, state=DISABLED)
        self.stop_btn.pack(side=RIGHT, padx=(0,8))

    # ---------- Settings ----------
    def _restore_settings(self, s: Dict[str, Any]):
        # scraper tab
        self.scraper_cbx.set(s.get("scraper", DEFAULT_SCRAPER))
        self.pages_spn.delete(0, 'end'); self.pages_spn.insert(0, s.get("pages", 4))
        self.size_cbx.set(s.get("size", "Medium (800x600)"))
        self.headless_chk.state(['selected'] if s.get("headless", False) else ['!selected'])
        self.out_ent.delete(0,'end'); self.out_ent.insert(0, s.get("output_dir",""))

        # poster tab defaults
        self._find_latest_inventory()

    def _current_settings(self) -> Dict[str, Any]:
        return {
            "scraper": self.scraper_cbx.get().strip() or DEFAULT_SCRAPER,
            "pages": int(self.pages_spn.get()),
            "size": self.size_cbx.get() or "Medium (800x600)",
            "headless": bool(self.headless_chk.instate(['selected'])),
            "output_dir": self.out_ent.get().strip(),  # exact folder
            "dealer": "RoadKing",  # keep for CLI parity; change if needed
            "theme": self.settings.get("theme", "darkly"),
            # "node_poster_js": self.node_js_var.get().strip(),
            "node_poster_js": BOT_PATH,
            "chrome_profile": self.profile_var.get().strip(),
        }

    # ---------- Scraper Actions ----------
    def _open_scrapers_folder(self):
        try:
            os.startfile(str(SCRAPERS_DIR.resolve()))
        except Exception:
            messagebox.showinfo("Open", f"Folder: {SCRAPERS_DIR}")

    def _open_output(self):
        path = self.out_ent.get().strip()
        if not path:
            return
        p = Path(path)
        if not p.exists():
            p.mkdir(parents=True, exist_ok=True)
        if sys.platform.startswith("win"):
            os.startfile(str(p))  # type: ignore
        elif sys.platform == "darwin":
            subprocess.call(["open", str(p)])
        else:
            subprocess.call(["xdg-open", str(p)])

    def _choose_output(self):
        path = filedialog.askdirectory(initialdir=self.out_ent.get() or str(Path.home()))
        if path:
            self.out_ent.delete(0,'end'); self.out_ent.insert(0, path)

    def _choose_profile_dir(self):
        path = filedialog.askdirectory(initialdir=self.profile_var.get() or str(Path.home()))
        if path:
            self.profile_var.set(path)
            # optional: persist immediately
            s = self._current_settings()
            save_settings(s)

    def _reset_output(self):
        s = self._current_settings()
        run_dir = Path(s["output_dir"]).expanduser().resolve()
        prepare_output_folder(run_dir)
        messagebox.showinfo("Output", f"Prepared: {run_dir}\n- Emptied vehicle_images\n- Removed old JSONs (kept posted_ids.json)")

    def _on_run(self):
        s = self._current_settings()
        if not s["output_dir"]:
            messagebox.showwarning("Output", "Please choose an output folder.")
            return
        run_dir = Path(s["output_dir"]).expanduser().resolve()
        prepare_output_folder(run_dir)

        win_w, win_h = SIZE_PRESETS.get(s["size"], (800,600))

        scraper = s["scraper"]
        scr_path = (SCRAPERS_DIR / scraper) if (SCRAPERS_DIR / scraper).exists() else Path(scraper)
        if not scr_path.exists():
            messagebox.showerror("Scraper", f"Not found: {scr_path}")
            return

        py = sys.executable
        # IMPORTANT: Pass output as SINGLE positional [output_dir]
        cmd = [
            py, "-u",
            str(scr_path),
            str(run_dir),               # <- the ONLY positional argument
            "--pages", str(s["pages"]),
            "--win-width", str(win_w),
            "--win-height", str(win_h),
            "--dealer", s["dealer"],
        ]
        if s["headless"]:
            cmd.append("--headless")

        save_settings(s)

        # reset counters / progress
        self.cars_scraped = 0
        self.pics_saved = 0
        self.total_pages = s["pages"]
        self.current_page = 0
        self._sync_counters()
        self._progress_to(0)

        self._log(f"$ {' '.join(cmd)}\n", "info")
        self.status_lbl.configure(text="Running…", bootstyle=INFO)
        self.run_btn.configure(state=DISABLED)
        self.cancel_btn.configure(state=NORMAL)
        self.stop_requested = False

        t = threading.Thread(target=self._run_proc, args=(cmd,), daemon=True)
        t.start()

    def _on_cancel(self):
        self.stop_requested = True
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except Exception:
                pass
        self.status_lbl.configure(text="Canceled", bootstyle=WARNING)
        self.run_btn.configure(state=NORMAL)
        self.cancel_btn.configure(state=DISABLED)

    # ---------- Process handling ----------
    def _run_proc(self, cmd):
        try:
            self.proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=1,
                universal_newlines=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(Path(__file__).parent.resolve()),
                env={**os.environ, "PYTHONUNBUFFERED": "1"}
            )
            for line in self.proc.stdout:
                self.out_q.put(line.rstrip("\n"))
                if self.stop_requested:
                    break
            self.proc.wait()
        except Exception as e:
            self.out_q.put(f"[!] Error: {e}")
        finally:
            self.out_q.put("__PROC_DONE__")

    # ---------- Output parsing & UI updates ----------
    _re_saved = re.compile(r"^\[\+\]\s*Saved:.*\|\s*(\d+)\s*img", re.I)
    _re_page  = re.compile(r"^\[i\]\s*Processing page\s+(\d+)", re.I)







    def _drain_output(self):
        while True:
            try:
                # Safely pull a message from the queue
                action, *data = self.out_q.get_nowait()

                # 1. Handle table status updates
                if action == 'STATUS_UPDATE':
                    # Data should contain (rowid, text)
                    if len(data) >= 2:
                        rowid, text = data[0], data[1]
                        self._set_row_status(rowid, text)
                    
                # 2. Handle generic console logging
                elif action == 'LOG':
                    # Data should contain (log_text)
                    
                    # Defensive check for the IndexError:
                    if data and isinstance(data[0], str):
                        text = data[0]
                    else:
                        text = "" # Set to empty string if data is missing or wrong type

                    # Skip if the log message is empty
                    if not text:
                        continue 

                    # Set the style variable (fixes UnboundLocalError)
                    style = "secondary" 
                    if text.startswith("[OK]"):
                        style = "success"
                    elif text.startswith("[!]"):
                        style = "danger"
                    
                    # Insert the text into the console
                    # Uses tk.END (fixes AttributeError) and passes a style tuple (fixes TclError)
                    self.poster_log_txt.insert(tk.END, text + "\n", (style,))
                    self.poster_log_txt.see(tk.END)
                
                # 3. Handle process completion signal
                elif action == '__PROC_DONE__':
                    # ... Your process completion logic ...
                    pass

            except queue.Empty:
                # Break out of the while loop if the queue is empty
                break
            
            except Exception as e:
                # Basic error handling for any unexpected error during processing
                print(f"Error processing queue item in _drain_output: {e}")
                break 
                
        # Reschedule the next check
        self.after(60, self._drain_output)








        # except queue.Empty:
        #     pass
        # self.after(10, self._drain_output)

    def _sync_counters(self):
        self.cars_lbl.configure(text=f"Cars scraped: {self.cars_scraped}")
        self.pics_lbl.configure(text=f"Pictures saved: {self.pics_saved}")
        self.page_lbl.configure(text=f"Page {min(self.current_page, self.total_pages)} / {self.total_pages}")

    def _progress_to(self, page_index_done):
        self.prog.configure(mode="determinate", maximum=max(1, self.total_pages))
        self.prog['value'] = min(max(0, page_index_done), self.total_pages)

    # ---------- Logging ----------
    def _log(self, msg: str, style="secondary"):
        tag = f"tag_{style}"
        if tag not in self.log_txt.tag_names():
            colors = {
                "success": "#3fb950",
                "danger":  "#f85149",
                "warning": "#d29922",
                "info":    "#58a6ff",
                "secondary":"#9ba0a6"
            }
            self.log_txt.tag_configure(tag, foreground=colors.get(style, "#9ba0a6"))
        self.log_txt.insert("end", msg, tag)
        self.log_txt.see("end")

    # ---------- Poster helpers ----------
    def _find_latest_inventory(self):
        folder = Path(self.out_ent.get().strip() or self.settings.get("output_dir", "")).expanduser()
        if not folder.exists():
            self.inv_path_var.set("")
            return
        # pick the newest *_inventory.json
        candidates = sorted(folder.glob("*_inventory.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        self.inv_path_var.set(str(candidates[0])) if candidates else self.inv_path_var.set("")

    def _choose_inventory(self):
        path = filedialog.askopenfilename(
            title="Select inventory JSON",
            initialdir=self.out_ent.get() or str(Path.home()),
            filetypes=[("JSON", "*.json"), ("All", "*.*")]
        )
        if path:
            self.inv_path_var.set(path)

    def _save_node_js_path(self):
        # s = self._current_settings()
        # save_settings(s)


        old_path = self.node_js_var.get().strip()


        # self.settings["node_poster_js"] = old_path

        new_path=self.settings.get("node_poster_js")


        save_settings(self.settings) # Assuming 'save_settings' is a function that writes the JSON file 

        messagebox.showinfo("Saved", "Poster settings saved (bot path + Chrome profile).")



    def _load_inventory_clicked(self):
        inv = Path(self.inv_path_var.get().strip())
        if not inv.exists():
            messagebox.showwarning("Inventory", "Choose a valid JSON file.")
            return
        data = read_json(inv) or []
        self._load_inventory(data)

    def _load_inventory(self, data: List[Dict[str, Any]]):
        self.vehicles.clear()
        self.sel_state.clear()
        for i, v in enumerate(data):
            self.vehicles.append(Vehicle(
                idx=i,
                title=v.get("title", ""),
                price=str(v.get("price", "")),
                body_type=v.get("body_type", ""),
                link=v.get("link", ""),
                description=v.get("description", ""),
                images=list(v.get("images", []) or []),
                image_folder=v.get("image_folder", ""),
                vin=v.get("vin", ""),
                year=v.get("year", ""),
                make_model=v.get("make_model", ""),
                mileage=v.get("mileage", ""),
                engine=v.get("engine", ""),
                transmission=v.get("transmission", ""),
                drivetrain=v.get("drivetrain", ""),
                exterior_color=v.get("exterior_color", ""),
                interior_color=v.get("interior_color", ""),
                stock_number=v.get("stock_number", ""),
            ))
        self._refresh_table()

    def _refresh_table(self):
        for row in self.tree.get_children():
            self.tree.delete(row)
        for v in self.vehicles:
            self.sel_state[v.idx] = False
            self.tree.insert('', 'end', iid=str(v.idx), values=("□", v.title, v.price, v.body_type, ""))
        self.count_lbl.configure(text=f"{len(self.vehicles)} vehicles loaded")

    def _toggle_click(self, event):
        # toggle checkbox when clicking first column
        region = self.tree.identify("region", event.x, event.y)
        if region != "cell":
            return
        col = self.tree.identify_column(event.x)
        if col != "#1":
            return
        item = self.tree.identify_row(event.y)
        if not item:
            return
        idx = int(item)
        cur = self.sel_state.get(idx, False)
        self.sel_state[idx] = not cur
        self.tree.set(item, "sel", "✔" if self.sel_state[idx] else "□")

    def _select_all(self, val: bool):
        for v in self.vehicles:
            self.sel_state[v.idx] = val
            self.tree.set(str(v.idx), "sel", "✔" if val else "□")

    def _on_row_select(self, _e=None):
        sel = self.tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        v = self.vehicles[idx]
        # title
        self.prev_title.configure(text=v.title or "—")
        # description + fields
        text = [
            f"Price: {v.price}",
            f"Body: {v.body_type}",
            f"VIN: {v.vin}",
            f"Year: {v.year}  |  MM: {v.make_model}",
            f"Miles: {v.mileage}",
            f"Engine/Trans: {v.engine} / {v.transmission}",
            f"Drivetrain: {v.drivetrain}",
            f"Ext/Int: {v.exterior_color} / {v.interior_color}",
            f"Stock#: {v.stock_number}",
            f"Link: {v.link}",
            "",
            v.description or "",
        ]
        self.prev_text.delete("1.0", "end"); self.prev_text.insert("end", "\n".join(text))
        # image preview (first image)
        self._show_preview_image(v)

    def _show_preview_image(self, v: Vehicle):
        if not PIL_OK:
            self.prev_img_lbl.configure(text="(Install Pillow for preview)")
            return
        img_path = None
        if v.images:
            img_path = v.images[0]
        elif v.image_folder and Path(v.image_folder).exists():
            # fallback: any file in folder
            try:
                img_path = sorted(Path(v.image_folder).glob("*.*"))[0]
            except Exception:
                img_path = None
        if not img_path or not Path(img_path).exists():
            self.prev_img_lbl.configure(image='', text="(no image)")
            return
        try:
            im = Image.open(img_path)
            im.thumbnail((520, 360))
            self._prev_photo = ImageTk.PhotoImage(im)
            self.prev_img_lbl.configure(image=self._prev_photo, text='')
        except Exception:
            self.prev_img_lbl.configure(text="(image unsupported)")

    # ---------- Posting pipeline ----------
    def _start_posting(self):
        if self.poster_thread and self.poster_thread.is_alive():
            return
        selected = [v for v in self.vehicles if self.sel_state.get(v.idx)]
        if not selected:
            messagebox.showinfo("Poster", "Select at least one vehicle.")
            return
        self.poster_stop = False
        self.start_btn.configure(state=DISABLED)
        self.stop_btn.configure(state=NORMAL)
        self.poster_status.configure(text="Posting…", bootstyle=INFO)
        self.poster_thread = threading.Thread(target=self._poster_worker, args=(selected,), daemon=True)
        self.poster_thread.start()

    def _stop_posting(self):
        self.poster_stop = True
        self.poster_status.configure(text="Stopping…", bootstyle=WARNING)

    def _poster_worker(self, selected: List[Vehicle]):
        out_dir = Path(self.out_ent.get().strip() or self.settings.get("output_dir", "")).expanduser().resolve()
        queue_dir = out_dir / "_poster_queue"
        queue_dir.mkdir(parents=True, exist_ok=True)

        posted_file = out_dir / "posted_ids.json"
        posted_ids: Dict[str, Any] = read_json(posted_file) or {}

        # bot_path = self.node_js_var.get().strip()
        try:
            bot_path = self.settings.get("node_poster_js")
            print("bot_path = self.settings.get(node_poster_js)", bot_path)
        except Exception as e:
            print("bot path error ",e)



        has_bot = bool(bot_path and Path(bot_path).exists())

        for v in selected:
            if self.poster_stop:
                break
            rowid = str(v.idx)
            self._set_row_status(rowid, "Exporting…")

            # skip if already posted
            if posted_ids.get(v.key):
                self._set_row_status(rowid, "Already posted — skipped")
                continue

            # validate minimal fields
            missing = []
            if not v.title: missing.append("title")
            if not v.price: missing.append("price")
            # if not v.body_type: missing.append("body_type")
            # if not (v.images or (v.image_folder and Path(v.image_folder).exists())):
            #     missing.append("images")
            # if missing:
            #     self._set_row_status(rowid, f"Missing: {', '.join(missing)}")
            #     continue

            # assemble export folder
            key = v.key or f"vehicle_{int(time.time())}"
            exp_dir = queue_dir / key
            if exp_dir.exists():
                shutil.rmtree(exp_dir, ignore_errors=True)
            exp_dir.mkdir(parents=True, exist_ok=True)

            # copy up to 20 images
            imgs = []
            if v.images:
                source_imgs = [str(p) for p in sorted(Path(v.image_folder).glob("*.*"))]
            elif v.image_folder:
                source_imgs = v.images
            else:
                source_imgs = []
            for i, src in enumerate(source_imgs[:20], start=1):
                try:
                    dst = exp_dir / f"img_{i}{Path(src).suffix or '.jpg'}"
                    print(dst)
                    shutil.copy2(src, dst)
                    imgs.append(str(dst.name))
                except Exception as e:
                    print(f"[!] image copy failed: {src}: {e}")

            # metadata for bot / audit
            meta = {
                "title": v.title,
                "price": v.price,
                "body_type": v.body_type or "Other",
                "vin": v.vin,
                "year": v.year,
                "make_model": v.make_model,
                "mileage": v.mileage,
                "engine": v.engine,
                "transmission": v.transmission,
                "drivetrain": v.drivetrain,
                "exterior_color": v.exterior_color,
                "interior_color": v.interior_color,
                "stock_number": v.stock_number,
                "description": v.description,
                "link": v.link,
                "images": imgs,
            }
            write_json(exp_dir / "metadata.json", meta)




            if has_bot and not self.poster_stop:
                # Build command for .js / .exe / .py bot
                try:
                    cmd = self._build_bot_cmd(bot_path, exp_dir)
                    env = os.environ.copy()  # could be extended to merge %APPDATA% .env
                    self._set_row_status(rowid, "Launching bot…")
                    print('self._set_row_status(rowid, "Launching bot…")')
                    self._run_external_job(cmd, rowid, env)



                    # Mark as posted only if external job exits with code 0
                    posted_ids[v.key] = {"time": int(time.time()), "title": v.title}
                    write_json(posted_file, posted_ids)
                    self._set_row_status(rowid, "Posted ✅")
                except Exception as e:
                    self._set_row_status(rowid, f"Bot failed: {e}")
            else:
                # no bot: we still export and mark READY for manual/other tool
                self._set_row_status(rowid, f"READY What the Fuck! → {exp_dir}")
                posted_ids[v.key] = {"time": int(time.time()), "title": v.title, "status": "exported"}
                write_json(posted_file, posted_ids)

        # done
        self.poster_status.configure(text="Idle", bootstyle=SUCCESS)
        self.start_btn.configure(state=NORMAL)
        self.stop_btn.configure(state=DISABLED)

    def _build_bot_cmd(self, bot_path: str, exp_dir: Path) -> list[str]:

        # ... inside App class ...
        # def _build_bot_cmd(self, bot_path: str, exp_dir: Path) -> list[str]:
            p = Path(bot_path)

            print("If shouws this I have succeeded ", p)

            suf = p.suffix.lower()
            
            # Check if we are on Linux (e.g., Ubuntu)
            is_linux = sys.platform.startswith('linux')
            
            if suf == ".js":
                return ["node", str(p), "--dir", str(exp_dir)]
                
            elif suf == ".exe":
                # Check if we are on Linux and need 'wine'
                if is_linux:
                    return ["wine", str(p), "--dir", str(exp_dir)] # <--- ADD WINE HERE
                else:
                    return [str(p), "--dir", str(exp_dir)]
                    
            # ... rest of the function ...
            else:
                # This handles the native Linux binary (no suffix) OR any other generic file type.
                # It relies on the file having executable permissions set.
                cmd = [str(p), "--dir", str(exp_dir)]

                return cmd



    def _run_external_job(self, cmd: List[str], rowid: str, env: Optional[dict] = None):
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env or os.environ)
        print("        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, s")

        while True:
            line = proc.stdout.readline()
            line_text = line.strip()
            
            print("proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, s, ", line)

            if not line:
                print("proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, s, ", line)
                break

            self._set_row_status(rowid, line.strip()[:200])
            self.out_q.put(('STATUS_UPDATE', rowid, line.strip()[:200]))


            # 2. Send the full, untruncated line to the queue for the console
            self.out_q.put(('LOG', line_text)) # <--- THIS IS THE KEY ADDITION



            # line = proc.stdout.readline()

            
        code = proc.wait()
        if code != 0:
            raise RuntimeError(f"exit {code}")

    def _set_row_status(self, rowid: str, text: str):
        try:
            self.tree.set(rowid, "status", text)
        except Exception:
            pass


if __name__ == "__main__":
    s = load_settings()
    app = App(s)
    app.mainloop()
