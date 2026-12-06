#!/usr/bin/env python3
"""Aero 15 Control Center - GUI for tangalbert919/p37-ec-aero-15 (p37ec-aero).

Run:   python3 aero_control_center.py        (asks for root via pkexec)
  or:  sudo python3 aero_control_center.py
Needs: python3-tk   (sudo apt install python3-tk)
Tool:  looks for bin/p37ec-aero next to this script, in
       ~/p37-ec-aero-15/bin/, or in $P37EC.

Register map comes from the repo's "Aero 15 Fan Control Registers.md".
Writing EC registers is unofficial and can harm hardware. Use at your own risk.
"""
import json
import os
import pwd
import queue
import re
import subprocess
import sys
import threading
from collections import deque
import tkinter as tk
from tkinter import ttk, messagebox

APP = "Aero 15 Control Center"
POLL_S = 2.0
MIN_FAN = 30          # repo warns: never go below 30%
HIST = 150            # samples kept in the graph
SAFE_TEMP = 90        # software curve forces 100% at/above this


# --------------------------------------------------------------------- helpers
def user_home():
    name = os.environ.get("SUDO_USER") or os.environ.get("USER") or ""
    try:
        return pwd.getpwnam(name).pw_dir
    except KeyError:
        return os.path.expanduser("~")


def find_tool():
    here = os.path.dirname(os.path.abspath(__file__))
    cands = [
        os.environ.get("P37EC"),
        os.path.join(here, "bin", "p37ec-aero"),
        os.path.join(user_home(), "p37-ec-aero-15/bin/p37ec-aero"),
    ]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def pct_to_raw(pct):
    """30%->0x44 ... 100%->0xE5 (matches the table in the repo docs)."""
    return max(0, min(0xE5, int(pct * 229 / 100)))


def hx(v):
    return "0x%02X" % v


CONFIG = os.path.join(user_home(), ".config", "aero-control", "config.json")


def load_cfg():
    try:
        with open(CONFIG) as f:
            return json.load(f)
    except Exception:
        return {}


def save_cfg(cfg):
    try:
        os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
        with open(CONFIG, "w") as f:
            json.dump(cfg, f, indent=2)
    except Exception:
        pass


# ------------------------------------------------------------------- EC access
LINE_RE = re.compile(r"^\s*(.+?)\s*\[(0x[0-9A-Fa-f]{2}(?:\.\d)?)\]:\s*(-?\d+)")
OFF_RE = re.compile(r"^0x[0-9A-Fa-f]{1,2}(\.[0-7])?$")
VAL_RE = re.compile(r"^(0x[0-9A-Fa-f]{1,2}|[01])$")


class EC:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def _run(self, *args):
        with self.lock:
            return subprocess.run([self.path, *args], capture_output=True,
                                  text=True, timeout=8)

    def read(self):
        r = self._run()
        if r.returncode != 0 and not r.stdout:
            raise RuntimeError(r.stderr.strip() or "p37ec-aero failed")
        regs = {}
        for line in r.stdout.splitlines():
            m = LINE_RE.match(line)
            if m:
                regs[m.group(2).lower()] = int(m.group(3))
        if not regs:
            raise RuntimeError("No EC values returned. Is ec_sys loadable and "
                               "Secure Boot off? " + r.stderr.strip())
        return regs, r.stdout

    def write(self, off, val):
        off, val = str(off), str(val)
        if not OFF_RE.match(off) or not VAL_RE.match(val):
            raise ValueError(f"Bad register/value: {off} {val}")
        r = self._run(off, val)
        if r.returncode != 0:
            raise RuntimeError(r.stderr.strip() or r.stdout.strip() or "write failed")


# ------------------------------------------------------------------------- GUI
class App(tk.Tk):
    def __init__(self, ec):
        super().__init__()
        self.ec = ec
        self.title(APP)
        self.minsize(640, 560)
        try:
            ttk.Style().theme_use("clam")
        except tk.TclError:
            pass
        self.cfg = load_cfg()

        self.q = queue.Queue()
        self.stop = threading.Event()
        self.regs = {}
        self.hist = {k: deque(maxlen=HIST) for k in ("cpu", "gpu", "mlb")}
        self.deep_active = False
        self.curve_primed = False
        self.curve_last = None
        self.curve_last_temp = None

        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=6, pady=6)
        self.status = ttk.Label(self, text="Starting...", anchor="w")
        self.status.pack(fill="x", padx=8, pady=(0, 6))

        self.build_dashboard(nb)
        self.build_fan(nb)
        self.build_curve(nb)
        self.build_battery(nb)
        self.build_devices(nb)
        self.build_advanced(nb)

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        threading.Thread(target=self.poll_loop, daemon=True).start()
        self.after(200, self.drain)

    # ----------------------------------------------------------- background
    def poll_loop(self):
        while not self.stop.is_set():
            self.poll_once()
            self.stop.wait(POLL_S)

    def poll_once(self):
        try:
            regs, raw = self.ec.read()
            self.q.put(("ok", regs, raw))
        except Exception as e:
            self.q.put(("err", str(e)))

    def refresh_now(self):
        threading.Thread(target=self.poll_once, daemon=True).start()

    def drain(self):
        try:
            while True:
                item = self.q.get_nowait()
                if item[0] == "ok":
                    self.on_regs(item[1], item[2])
                else:
                    self.status.config(text="Read error: " + item[1])
        except queue.Empty:
            pass
        if not self.stop.is_set():
            self.after(200, self.drain)

    def on_regs(self, regs, raw):
        self.regs = regs
        g = regs.get
        for key, off in (("cpu", "0x60"), ("gpu", "0x61"), ("mlb", "0x62")):
            self.dash[key].config(text=f"{g(off, '?')} °C")
            if g(off) is not None:
                self.hist[key].append(g(off))
        self.dash["fan0"].config(text=f"{g('0xfc', '?')} RPM")
        self.dash["fan1"].config(text=f"{g('0xfe', '?')} RPM")
        self.dash["set"].config(text=f"{g('0xb0', '?')}% / {g('0xb1', '?')}%")
        self.dash["mode"].config(text=self.detect_mode(regs))
        lim = g("0xa9", "?")
        if g("0x0f.2") == 1 and g("0xc6.0") == 1:
            chg = f"Custom limit {lim}%"
        elif g("0x0f.2") == 1:
            chg = "Express charge"
        else:
            chg = "Default"
        self.dash["charge"].config(text=chg)
        self.draw_graph()

        # device tab sync
        for off, var in self.dev_vars.items():
            if off in regs:
                var.set(regs[off])
        if "0xd7" in regs:
            self.kbd_var.set(regs["0xd7"])
        self.raw_text.config(state="normal")
        self.raw_text.delete("1.0", "end")
        self.raw_text.insert("1.0", raw)
        self.raw_text.config(state="disabled")

        self.curve_tick(regs)
        if not self.curve_on.get():
            self.status.config(text="OK")

    @staticmethod
    def detect_mode(r):
        if r.get("0x0d.0") == 1:
            return "Custom fixed" if r.get("0x06.4") == 1 else "Custom auto-max"
        if r.get("0x0c.4") == 1:
            return "Gaming"
        if r.get("0x08.6") == 1:
            return "Quiet"
        return "Normal"

    # --------------------------------------------------------------- writes
    def do(self, seq, msg):
        try:
            for off, val in seq:
                self.ec.write(off, val)
        except Exception as e:
            messagebox.showerror(APP, str(e))
            return False
        self.status.config(text=msg)
        self.after(300, self.refresh_now)
        return True

    # ------------------------------------------------------------ dashboard
    def build_dashboard(self, nb):
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text="Dashboard")
        box = ttk.LabelFrame(f, text="Live status")
        box.pack(fill="x")
        self.dash = {}
        rows = [("cpu", "CPU temp"), ("gpu", "GPU temp"), ("mlb", "Motherboard temp"),
                ("fan0", "Fan 0 (CPU)"), ("fan1", "Fan 1 (GPU)"),
                ("mode", "Fan mode"), ("set", "Custom speed setting"),
                ("charge", "Charge mode")]
        for i, (k, name) in enumerate(rows):
            r, c = divmod(i, 2)
            ttk.Label(box, text=name + ":").grid(row=r, column=c * 2, sticky="w",
                                                 padx=(10, 4), pady=2)
            self.dash[k] = ttk.Label(box, text="-", width=18)
            self.dash[k].grid(row=r, column=c * 2 + 1, sticky="w")
        gb = ttk.LabelFrame(f, text="Temperatures (last ~5 min)")
        gb.pack(fill="both", expand=True, pady=(8, 0))
        self.canvas = tk.Canvas(gb, height=200, bg="#1e1e1e", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, padx=6, pady=6)
        self.canvas.bind("<Configure>", lambda e: self.draw_graph())

    def draw_graph(self):
        c = self.canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 50 or h < 50:
            return
        left, top, bottom = 34, 10, h - 20
        lo, hi = 20, 100
        for t in range(lo, hi + 1, 20):
            y = bottom - (t - lo) / (hi - lo) * (bottom - top)
            c.create_line(left, y, w - 8, y, fill="#444")
            c.create_text(left - 4, y, text=str(t), fill="#aaa", anchor="e")
        colors = {"cpu": "#ff5555", "gpu": "#55dd77", "mlb": "#55aaff"}
        for i, (k, col) in enumerate(colors.items()):
            data = list(self.hist[k])
            c.create_text(left + 8 + i * 70, bottom + 10, text="■ " + k.upper(),
                          fill=col, anchor="w")
            if len(data) < 2:
                continue
            step = (w - 8 - left) / (HIST - 1)
            x0 = w - 8 - step * (len(data) - 1)
            pts = []
            for j, v in enumerate(data):
                v = max(lo, min(hi, v))
                pts += [x0 + j * step, bottom - (v - lo) / (hi - lo) * (bottom - top)]
            c.create_line(*pts, fill=col, width=2)

    # ------------------------------------------------------------------ fan
    def build_fan(self, nb):
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text="Fan")
        self.fan_mode = tk.StringVar(value="normal")
        modes = [
            ("normal", "Normal", "EC default: balanced."),
            ("quiet", "Quiet", "Slower fans AND no CPU turbo (CPU much cooler/slower)."),
            ("gaming", "Gaming", "Faster, louder fans for heavy CPU/GPU load."),
            ("auto", "Custom - auto max",
             "Fans follow temperature but never exceed the ceiling below."),
            ("fixed", "Custom - fixed speed", "Constant speed regardless of temperature."),
            ("deep", "Deep control (experimental)",
             "Gigabyte's curve mode via bit 0x0D.7. Where the curve is stored is unknown."),
        ]
        box = ttk.LabelFrame(f, text="Mode")
        box.pack(fill="x")
        for val, name, tip in modes:
            r = ttk.Frame(box)
            r.pack(fill="x", padx=8, pady=1)
            ttk.Radiobutton(r, text=name, value=val, variable=self.fan_mode,
                            command=self.fan_mode_changed).pack(side="left")
            ttk.Label(r, text="  " + tip, foreground="gray").pack(side="left")

        self.sp = ttk.LabelFrame(f, text="Speed / ceiling (30-100%)")
        self.sp.pack(fill="x", pady=8)
        self.s0 = tk.DoubleVar(value=self.cfg.get("fan0", 100))
        self.s1 = tk.DoubleVar(value=self.cfg.get("fan1", 100))
        self.link = tk.BooleanVar(value=True)
        self.lv = []
        for i, var in enumerate((self.s0, self.s1)):
            ttk.Label(self.sp, text=f"Fan {i}").grid(row=i, column=0, padx=8, pady=3)
            ttk.Scale(self.sp, from_=MIN_FAN, to=100, variable=var, length=300,
                      command=lambda v, i=i: self.slide(i)).grid(row=i, column=1)
            lab = ttk.Label(self.sp, width=6)
            lab.grid(row=i, column=2)
            self.lv.append(lab)
        ttk.Checkbutton(self.sp, text="Link both fans", variable=self.link
                        ).grid(row=2, column=0, columnspan=3, sticky="w", padx=8)
        self.slide(0)

        bt = ttk.Frame(f)
        bt.pack(fill="x")
        ttk.Button(bt, text="Apply", command=self.apply_fan).pack(side="left")
        for p in (30, 50, 70, 100):
            ttk.Button(bt, text=f"{p}%", width=5,
                       command=lambda p=p: self.fan_preset(p)).pack(side="left", padx=2)
        ttk.Label(f, foreground="gray", wraplength=560, justify="left",
                  text="Below 30% is blocked: the fan uses PWM and lower values "
                       "are unsafe. Custom modes need B0/B1 set to the same value."
                  ).pack(anchor="w", pady=8)
        self.fan_mode_changed()

    def fan_mode_changed(self):
        on = self.fan_mode.get() in ("auto", "fixed")
        for w in self.sp.winfo_children():
            try:
                w.state(["!disabled"] if on else ["disabled"])
            except Exception:
                pass

    def slide(self, i):
        if self.link.get():
            v = (self.s0 if i == 0 else self.s1).get()
            self.s0.set(v)
            self.s1.set(v)
        self.lv[0].config(text=f"{round(self.s0.get())}%")
        self.lv[1].config(text=f"{round(self.s1.get())}%")

    def fan_preset(self, p):
        self.fan_mode.set("fixed")
        self.fan_mode_changed()
        self.s0.set(p)
        self.s1.set(p)
        self.slide(0)
        self.apply_fan()

    def apply_fan(self):
        mode = self.fan_mode.get()
        if self.curve_on.get():
            self.curve_on.set(False)
            self.curve_toggle()
        seq = {
            "normal": [("0x08.6", 0), ("0x0C.4", 0), ("0x0D.0", 0)],
            "quiet": [("0x08.6", 1), ("0x0C.4", 0), ("0x0D.0", 0)],
            "gaming": [("0x08.6", 0), ("0x0C.4", 1), ("0x0D.0", 0)],
        }.get(mode)
        if seq is None:
            seq = [("0x08.6", 0), ("0x0C.4", 0), ("0x0D.0", 1),
                   ("0x06.4", 0 if mode == "auto" else 1)]
            if mode == "deep":
                seq.append(("0x0D.7", 1))
            else:
                p0 = max(MIN_FAN, round(self.s0.get()))
                p1 = max(MIN_FAN, round(self.s1.get()))
                seq += [("0xB0", hx(pct_to_raw(p0))), ("0xB1", hx(pct_to_raw(p1)))]
        if mode != "deep" and self.deep_active:
            seq.append(("0x0D.7", 0))
        if self.do(seq, f"Fan mode applied: {mode}"):
            self.deep_active = mode == "deep"
            self.save()

    # ---------------------------------------------------------------- curve
    def build_curve(self, nb):
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text="Fan curve")
        ttk.Label(f, wraplength=580, justify="left", foreground="gray",
                  text="Software fan curve: while this window is open, the app reads "
                       "the hotter of CPU/GPU every 2 s and sets a fixed fan speed from "
                       "the table (linear between points). At "
                       f"{SAFE_TEMP} °C or on sensor failure it forces 100%. Closing "
                       "the app or switching it off returns the laptop to Normal mode."
                  ).pack(anchor="w")
        pts = self.cfg.get("curve", [[40, 30], [55, 40], [65, 55], [75, 75], [85, 100]])
        grid = ttk.LabelFrame(f, text="Points (temp °C -> fan %)")
        grid.pack(fill="x", pady=8)
        self.curve_vars = []
        for i, (t, s) in enumerate(pts):
            tv, sv = tk.IntVar(value=t), tk.IntVar(value=s)
            ttk.Label(grid, text=f"Point {i + 1}").grid(row=i, column=0, padx=8, pady=3)
            ttk.Spinbox(grid, from_=20, to=100, width=5, textvariable=tv
                        ).grid(row=i, column=1)
            ttk.Label(grid, text="°C  ->").grid(row=i, column=2, padx=4)
            ttk.Spinbox(grid, from_=MIN_FAN, to=100, width=5, textvariable=sv
                        ).grid(row=i, column=3)
            ttk.Label(grid, text="%").grid(row=i, column=4)
            self.curve_vars.append((tv, sv))
        self.curve_on = tk.BooleanVar(value=False)
        ttk.Checkbutton(f, text="Enable software fan curve", variable=self.curve_on,
                        command=self.curve_toggle).pack(anchor="w")
        self.curve_lbl = ttk.Label(f, text="Curve off")
        self.curve_lbl.pack(anchor="w", pady=4)

    def curve_points(self):
        pts = []
        for tv, sv in self.curve_vars:
            try:
                pts.append((int(tv.get()), max(MIN_FAN, min(100, int(sv.get())))))
            except (tk.TclError, ValueError):
                pass
        return sorted(pts)

    def curve_target(self, temp):
        pts = self.curve_points()
        if temp >= SAFE_TEMP or not pts:
            return 100
        if temp <= pts[0][0]:
            return pts[0][1]
        for (t0, s0), (t1, s1) in zip(pts, pts[1:]):
            if t0 <= temp <= t1:
                return round(s0 + (s1 - s0) * (temp - t0) / max(1, t1 - t0))
        return pts[-1][1]

    def curve_toggle(self):
        self.curve_primed = False
        self.curve_last = self.curve_last_temp = None
        if self.curve_on.get():
            self.curve_lbl.config(text="Curve starting...")
            self.refresh_now()
        else:
            self.curve_lbl.config(text="Curve off")
            self.do([("0x08.6", 0), ("0x0C.4", 0), ("0x0D.0", 0)],
                    "Curve off: back to Normal mode")
        self.save()

    def curve_tick(self, regs):
        if not self.curve_on.get():
            return
        temps = [t for t in (regs.get("0x60"), regs.get("0x61")) if t and t > 0]
        temp = max(temps) if temps else None
        target = 100 if temp is None else self.curve_target(temp)
        if regs.get("0x0d.0") != 1 or regs.get("0x06.4") != 1:
            self.curve_primed = False
        # hysteresis: go up immediately, come down only after a 3 °C drop
        if (self.curve_last is not None and target < self.curve_last
                and temp is not None and self.curve_last_temp is not None
                and temp > self.curve_last_temp - 3):
            target = self.curve_last
        try:
            if not self.curve_primed:
                for off, v in (("0x08.6", 0), ("0x0C.4", 0), ("0x0D.0", 1), ("0x06.4", 1)):
                    self.ec.write(off, v)
                self.curve_primed = True
                self.curve_last = None
            if target != self.curve_last:
                raw = hx(pct_to_raw(target))
                self.ec.write("0xB0", raw)
                self.ec.write("0xB1", raw)
                self.curve_last, self.curve_last_temp = target, temp
        except Exception as e:
            self.curve_on.set(False)
            self.curve_lbl.config(text="Curve stopped: error")
            messagebox.showerror(APP, f"Fan curve stopped: {e}")
            return
        self.curve_lbl.config(text=f"Curve active: {temp} °C -> {self.curve_last}%")
        self.status.config(text="Software fan curve running")

    # -------------------------------------------------------------- battery
    def build_battery(self, nb):
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text="Battery")
        self.chg_mode = tk.StringVar(value="default")
        self.chg_pct = tk.DoubleVar(value=self.cfg.get("charge_limit", 80))
        box = ttk.LabelFrame(f, text="Charge mode")
        box.pack(fill="x")
        for val, name, tip in (
                ("default", "Default", "Charge to 97%."),
                ("express", "Express charge", "Faster charging; register state per repo notes."),
                ("custom", "Custom limit", "Stop charging at the limit below (less battery wear).")):
            r = ttk.Frame(box)
            r.pack(fill="x", padx=8, pady=2)
            ttk.Radiobutton(r, text=name, value=val, variable=self.chg_mode
                            ).pack(side="left")
            ttk.Label(r, text="  " + tip, foreground="gray").pack(side="left")
        sl = ttk.LabelFrame(f, text="Custom limit (50-100%)")
        sl.pack(fill="x", pady=8)
        ttk.Scale(sl, from_=50, to=100, variable=self.chg_pct, length=300,
                  command=lambda v: self.chg_lbl.config(
                      text=f"{round(self.chg_pct.get())}%")).grid(row=0, column=0, padx=8, pady=6)
        self.chg_lbl = ttk.Label(sl, text=f"{round(self.chg_pct.get())}%", width=6)
        self.chg_lbl.grid(row=0, column=1)
        ttk.Button(f, text="Apply", command=self.apply_charge).pack(anchor="w")

    def apply_charge(self):
        m = self.chg_mode.get()
        if m == "default":
            seq = [("0x0F.2", 0), ("0xC6.0", 0), ("0xA9", "0x61")]
        elif m == "express":
            seq = [("0x0F.2", 1), ("0xC6.0", 0), ("0xA9", "0x61")]
        else:
            seq = [("0x0F.2", 1), ("0xC6.0", 1),
                   ("0xA9", hx(round(self.chg_pct.get())))]
        if self.do(seq, f"Charge mode applied: {m}"):
            self.save()

    # -------------------------------------------------------------- devices
    def build_devices(self, nb):
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text="Devices")
        ttk.Label(f, wraplength=580, justify="left", foreground="#b36b00",
                  text="Experimental: the repo notes say these registers may not "
                       "actually control hardware on the Aero 15 (Fn keys also don't "
                       "work on Linux). Values shown are what the EC reports."
                  ).pack(anchor="w", pady=(0, 8))
        box = ttk.LabelFrame(f, text="Enable / disable")
        box.pack(fill="x")
        self.dev_vars = {}
        for off, name in (("0x01.6", "Camera"), ("0x01.7", "Bluetooth"),
                          ("0x02.6", "WiFi"), ("0x03.5", "Touchpad")):
            v = tk.IntVar()
            self.dev_vars[off] = v
            ttk.Checkbutton(box, text=f"{name} enabled  [{off}]", variable=v,
                            command=lambda o=off, v=v, n=name: self.do(
                                [(o, v.get())], f"{n} set to {v.get()}")
                            ).pack(anchor="w", padx=8, pady=2)
        v = tk.IntVar()
        self.dev_vars["0x09.3"] = v
        ttk.Checkbutton(box, text="Screen disabled  [0x09.3]", variable=v,
                        command=self.screen_toggle).pack(anchor="w", padx=8, pady=2)

        kb = ttk.LabelFrame(f, text="Keyboard backlight [0xD7]")
        kb.pack(fill="x", pady=8)
        self.kbd_var = tk.IntVar()
        for val, name in ((0, "Off"), (1, "Level 1"), (2, "Level 2 (bright)")):
            ttk.Radiobutton(kb, text=name, value=val, variable=self.kbd_var,
                            command=lambda: self.do(
                                [("0xD7", hx(self.kbd_var.get()))], "Keyboard backlight set")
                            ).pack(side="left", padx=8, pady=4)

    def screen_toggle(self):
        v = self.dev_vars["0x09.3"]
        if v.get() == 1 and not messagebox.askyesno(
                APP, "This may turn your screen off and you may not be able to "
                     "turn it back on from here. Continue?"):
            v.set(0)
            return
        self.do([("0x09.3", v.get())], f"Screen disabled = {v.get()}")

    # ------------------------------------------------------------- advanced
    def build_advanced(self, nb):
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text="Advanced")
        self.raw_text = tk.Text(f, height=16, state="disabled", font="TkFixedFont")
        self.raw_text.pack(fill="both", expand=True)
        row = ttk.LabelFrame(f, text="Write a raw register (dangerous)")
        row.pack(fill="x", pady=8)
        self.raw_off, self.raw_val = tk.StringVar(), tk.StringVar()
        ttk.Label(row, text="Offset[.bit]").grid(row=0, column=0, padx=6, pady=4)
        ttk.Entry(row, textvariable=self.raw_off, width=10).grid(row=0, column=1)
        ttk.Label(row, text="Value").grid(row=0, column=2, padx=6)
        ttk.Entry(row, textvariable=self.raw_val, width=10).grid(row=0, column=3)
        ttk.Button(row, text="Write", command=self.raw_write).grid(row=0, column=4, padx=8)
        ttk.Label(row, foreground="gray", text="e.g. 0x0D.0  1   or   0xB0  0xE5"
                  ).grid(row=1, column=0, columnspan=5, sticky="w", padx=6)

    def raw_write(self):
        off, val = self.raw_off.get().strip(), self.raw_val.get().strip()
        if not OFF_RE.match(off) or not VAL_RE.match(val):
            messagebox.showerror(APP, "Use hex like 0x0D.0 and 1, or 0xB0 and 0xE5.")
            return
        if messagebox.askyesno(APP, f"Write {val} to EC register {off}?\n\n"
                                    "Wrong values can damage your laptop."):
            self.do([(off, val)], f"Wrote {val} to {off}")

    # ----------------------------------------------------------------- misc
    def save(self):
        self.cfg.update({
            "fan0": round(self.s0.get()), "fan1": round(self.s1.get()),
            "charge_limit": round(self.chg_pct.get()),
            "curve": [list(p) for p in self.curve_points()],
        })
        save_cfg(self.cfg)

    def on_close(self):
        if self.curve_on.get():
            try:
                for off, v in (("0x08.6", 0), ("0x0C.4", 0), ("0x0D.0", 0)):
                    self.ec.write(off, v)
            except Exception:
                pass
        self.save()
        self.stop.set()
        self.destroy()


def main():
    if os.geteuid() != 0:
        env = ["DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR"]
        args = ["pkexec", "env"] + [f"{k}={os.environ[k]}" for k in env if k in os.environ]
        args += [f"SUDO_USER={os.environ.get('USER', '')}", f"P37EC={os.environ.get('P37EC', '')}",
                 sys.executable, os.path.abspath(__file__)]
        try:
            os.execvp("pkexec", args)
        except FileNotFoundError:
            sys.exit("Run with: sudo python3 " + os.path.abspath(__file__))
    tool = find_tool()
    if not tool:
        sys.exit("p37ec-aero not found. Put this script in the repo folder or set "
                 "P37EC=/path/to/p37ec-aero")
    App(EC(tool)).mainloop()


if __name__ == "__main__":
    main()
