# Ultimate UBE Conversion Tool - one start window for the male and female UBE AIOs. GNU GPL v3 or later (see LICENSE).
"""Pick a conversion pipeline, then the matching AIO starts with its own (tested) code.

Male pipelines run the male AIO (this folder); female pipelines run the female AIO in the 'female' subfolder (one
package; both use this folder's Python and PyNifly). Either AIO makes the HIMBO / CBBE BodySlide
files itself for every piece that lacks them, so a pipeline that starts at HIMBO or CBBE still converts vanilla pieces.
The pipeline picked last is remembered in %LOCALAPPDATA%\\UBE AIO Loader\\settings.json.
"""
import json
import os
import subprocess
import sys
import tkinter as tk
from tkinter import messagebox

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "UBE AIO Loader")
SETTINGS = os.path.join(HOME, "settings.json")

# id, group, title, explanation, which AIO
PIPELINES = [
    ("male_vanilla", "Male", "vanilla / SOS / SAM  ->  HIMBO  ->  UBE male",
     "Armor made for the vanilla male body (or SOS / SAM). A HIMBO BodySlide project is made first, then the UBE "
     "male one.", "male"),
    ("male_himbo", "Male", "HIMBO  ->  UBE male",
     "Armor that ships HIMBO BodySlide files. Pieces without them still get HIMBO files made first.", "male"),
    ("female_vanilla", "Female", "vanilla  ->  CBBE 3BA  ->  UBE female",
     "Outfits made for the vanilla female body. A CBBE 3BA BodySlide project is made first, then the UBE one.",
     "female"),
    ("female_cbbe", "Female", "CBBE / 3BA  ->  UBE female",
     "Outfits that ship CBBE / 3BA BodySlide files. Pieces without them still get CBBE files made first.", "female"),
]

BG, PANEL, FG, MUTED, GOLD, ACCENT = "#0b0b0b", "#161616", "#f0f0f0", "#a3a3a3", "#d9b45a", "#d0d0d0"


def load_settings():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_settings(s):
    try:
        os.makedirs(HOME, exist_ok=True)
        with open(SETTINGS, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=1)
    except OSError:
        pass


def _is_female(d):
    return os.path.isfile(os.path.join(d, "UBE Tailor.bat")) and os.path.isfile(os.path.join(d, "s1_projects.py"))


def female_folder():
    """The female AIO's folder: the 'female' subfolder of this package (one package), else - older setups - a
    sibling folder with 'UBE Tailor.bat' and s1_projects.py (its stage 1)."""
    sub = os.path.join(HERE, "female")
    if _is_female(sub):
        return sub
    parent = os.path.dirname(HERE)
    for name in sorted(os.listdir(parent)):
        d = os.path.join(parent, name)
        if os.path.normcase(d) == os.path.normcase(HERE) or not os.path.isdir(d):
            continue
        if _is_female(d):
            return d
    return None


def python_exe():
    """This folder's bundled pythonw.exe, else the one running the loader."""
    p = os.path.join(HERE, "python", "pythonw.exe")
    if os.path.isfile(p):
        return p
    exe = sys.executable
    w = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return w if os.path.isfile(w) else exe


def tool_folder(which):
    return HERE if which == "male" else female_folder()


def launch(pid):
    p = next(x for x in PIPELINES if x[0] == pid)
    folder = tool_folder(p[4])
    if not folder or not os.path.isfile(os.path.join(folder, "tailor_gui.py")):
        messagebox.showerror("Ultimate UBE Conversion Tool", "The female AIO was not found: it belongs in the 'female' folder "
                             f"inside {HERE}.")
        return False
    envv = dict(os.environ)
    envv["UBE_AIO_PIPELINE"] = pid                 # the AIO may show which pipeline it was started for
    flags = 0x00000008 if os.name == "nt" else 0     # DETACHED_PROCESS: the AIO keeps running when the loader closes
    subprocess.Popen([python_exe(), "-s", "-E", os.path.join(folder, "tailor_gui.py")], cwd=folder, env=envv,
                     creationflags=flags)
    return True


def main():
    s = load_settings()
    root = tk.Tk()
    root.title("Ultimate UBE Conversion Tool")
    root.configure(bg=BG)
    root.resizable(False, False)
    tk.Label(root, text="Ultimate UBE Conversion Tool", bg=BG, fg=FG, font=("Segoe UI Semibold", 22)).pack(anchor="w", padx=22, pady=(18, 0))
    tk.Label(root, text="Pick your conversion pipeline", bg=BG, fg=GOLD, font=("Segoe UI Semibold", 11)).pack(
        anchor="w", padx=22, pady=(0, 10))
    choice = tk.StringVar(value=s.get("pipeline") or PIPELINES[0][0])
    female_ok = female_folder() is not None
    group = None
    for pid, grp, title, text, which in PIPELINES:
        if grp != group:
            group = grp
            tk.Label(root, text=grp, bg=BG, fg=MUTED, font=("Segoe UI Semibold", 10)).pack(anchor="w", padx=22,
                                                                                            pady=(8, 2))
        row = tk.Frame(root, bg=PANEL, padx=12, pady=8)
        row.pack(fill="x", padx=22, pady=3)
        ok = which == "male" or female_ok
        tk.Radiobutton(row, text=title, variable=choice, value=pid, bg=PANEL, fg=FG, selectcolor=BG,
                       activebackground=PANEL, activeforeground=FG, font=("Segoe UI Semibold", 11), anchor="w",
                       state="normal" if ok else "disabled").pack(fill="x")
        tk.Label(row, text=text if ok else "female AIO not found (the 'female' folder of this package)", bg=PANEL, fg=MUTED,
                 font=("Segoe UI", 9), wraplength=520, justify="left", anchor="w").pack(fill="x", padx=(24, 0))
    tk.Label(root, text="Pieces without HIMBO / CBBE BodySlide files always get them made first.", bg=BG, fg=MUTED,
             font=("Segoe UI", 9)).pack(anchor="w", padx=22, pady=(10, 0))
    btns = tk.Frame(root, bg=BG)
    btns.pack(fill="x", padx=22, pady=(12, 18))

    def go():
        if launch(choice.get()):
            s["pipeline"] = choice.get()
            save_settings(s)
            root.destroy()

    tk.Label(btns, text="Credits: see CREDITS.md", bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(side="left")
    tk.Button(btns, text="Start", command=go, bg=ACCENT, fg="#041417", activebackground=GOLD, relief="flat",
              font=("Segoe UI Semibold", 11), padx=22, pady=4).pack(side="right")
    root.bind("<Return>", lambda _e: go())
    root.mainloop()


if __name__ == "__main__":
    main()
