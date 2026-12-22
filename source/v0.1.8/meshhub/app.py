"""Mesh Hub desktop navigation, profile library and operational workflows."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from collections import defaultdict
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import VERSION
from .channel_editor import ChannelEditor
from .domain import Draft, Endpoint, MeshError, UsbTiming, load_profile, read_json, validate_value
from .meshtastic_adapter import BLE, DEMO, TCP, USB, MeshtasticAdapter, starter_profiles, verification_checks
from .meshtastic_settings import (
    MQTT_CREDENTIALS, MQTT_PASSWORD_RESERVED, channel_is_empty, effective_name, empty_slot_settings,
    profile_empty_slots, slot_is_reported,
)
from .profile_editor import PURPOSES, ProfileEditor
from .storage import (
    BackupProtection, Library, atomic_json, read_backup, save_backup, share_profile, utc_now,
    validate_backup_secret,
)
from .ui_parts import (
    ACCENT, ACCENT_DARK, BG, CARD, FONT, GREEN, MUTED, RED, SIDE, YELLOW,
    Scroll, badge, button, check, entry, frame, hairline, label, textbox, treeview, window,
)
from .usb_recovery import default_usb_timing

PROFILE_FILES = (("Mesh Hub profiles", "*.meshprofile"), ("JSON files", "*.json"), ("All files", "*.*"))
BACKUP_FILES = (("Mesh Hub backups", "*.meshbackup"), ("All files", "*.*"))
BACKUP_MODES = {
    "Passphrase": BackupProtection.PASSPHRASE,
    "Four-digit PIN": BackupProtection.PIN,
    "Unencrypted": BackupProtection.UNENCRYPTED,
}
NAV = ("Profiles", "Radio setup", "Backups", "Activity")


def mesh_mark(canvas, x, y, scale=1, art=False):
    points = [(0, 17), (14, 0), (32, 8), (39, 28), (18, 32), (17, 15)]
    points = [(x + a * scale, y + b * scale) for a, b in points]
    links = [(0, 1), (1, 2), (2, 3), (3, 4), (4, 0), (0, 5), (1, 5), (2, 5), (3, 5), (4, 5)]
    for start, end in links:
        canvas.create_line(*points[start], *points[end], fill="#666ab0" if art else ACCENT, width=1.4 * scale)
    radius = 2.2 * scale
    for i, (a, b) in enumerate(points):
        canvas.create_oval(a - radius, b - radius, a + radius, b + radius,
                           fill=GREEN if i == 5 else ACCENT, outline="")


def hero_art(parent):
    art = tk.Canvas(parent, width=242, height=158, bd=0, highlightthickness=0, bg="#202440")
    for y in range(9, 158, 14):
        for x in range(7, 242, 14):
            art.create_oval(x, y, x + 2, y + 2, fill="#333853", outline="")
    for radius in (46, 62, 81, 101):
        art.create_oval(129 - radius, 78 - radius, 129 + radius, 78 + radius, outline="#383e61", dash=(2, 5))
    mesh_mark(art, 73, 30, 2.85, art=True)
    return art


class App:
    def __init__(self, root, folder: Path):
        self.root, self.folder = root, folder
        self.adapters = {"meshtastic": MeshtasticAdapter()}
        self.library = Library(folder, self.adapters)
        self.starters = starter_profiles()
        self.page = NAV[0]
        self.query = tk.StringVar()
        self.filter = tk.StringVar(value="All purposes")
        self.current = None
        self.clone_mode = False
        self.endpoint = None
        self.snapshot = None
        self.restore = None
        self.restore_identity = {}
        self.clear_channels = ()
        self.selected = set()
        self.include_hidden = tk.BooleanVar(value=False)
        self.tidy = tk.BooleanVar(value=False)
        self.method = tk.StringVar(value=USB)
        self.address = tk.StringVar()
        self.port = tk.StringVar(value="4403")
        self.locations = {}
        self.usb_timings = {}
        self.events = queue.Queue()
        self.busy = False
        self.jobs = None
        self.last_result = None
        self.logfile = folder / "activity.log"
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.shell = frame(root)
        self.shell.pack(fill="both", expand=True)
        self.sidebar = frame(self.shell, SIDE, width=204)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        self.page_frame = frame(self.shell)
        self.page_frame.pack(fill="both", expand=True)
        self.status = tk.StringVar(value="Ready")
        self.log("Workspace opened.")
        self.draw()
        root.after(70, self.poll)

    @property
    def adapter(self):
        return self.adapters[self.current.protocol if self.current else "meshtastic"]

    def log(self, text):
        try:
            if self.logfile.exists() and self.logfile.stat().st_size > 128 * 1024:
                self.logfile.replace(self.folder / "activity.previous.log")
            with self.logfile.open("a", encoding="utf-8") as handle:
                handle.write(f"{utc_now()}  {text}\n")
        except OSError:
            pass

    def logs(self):
        result = []
        for path in (self.folder / "activity.previous.log", self.logfile):
            if path.is_file():
                with path.open(encoding="utf-8", errors="replace") as handle:
                    result.append(handle.read(160 * 1024))
        return "".join(result)

    def show_error(self, exc, parent=None):
        text = str(exc) if isinstance(exc, MeshError) else "The file operation failed. Check that the chosen folder is writable and the file is accessible."
        self.status.set("Action needs attention")
        self.log(f"Action needs attention. {text}")
        messagebox.showerror("Mesh Hub", text, parent=parent or self.root)

    def start(self, status, function, callback):
        if self.busy:
            return
        self.busy = True
        self.jobs = callback
        self.status.set(status)
        self.log(status)
        if hasattr(self, "navbar"):
            self.draw_nav()
        if hasattr(self, "buttons"):
            for item in self.buttons:
                if item.winfo_exists():
                    item.configure(state="disabled")

        def worker():
            try:
                self.events.put(("done", function()))
            except (Exception, SystemExit) as exc:
                self.events.put(("error", exc))

        threading.Thread(target=worker, daemon=True).start()

    def progress(self, text):
        self.events.put(("progress", text))

    def poll(self):
        while True:
            try:
                kind, arg = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                self.status.set(arg)
                self.log(arg)
                continue
            self.busy = False
            self.status.set("Ready")
            if kind == "done":
                self.jobs(arg)
            else:
                self.draw()
                self.show_error(arg)
        self.root.after(70, self.poll)

    def visit(self, page):
        if not self.busy:
            self.page = page
            self.draw()

    def close(self):
        if self.busy:
            messagebox.showinfo("Radio operation in progress", "Wait for the current operation to finish before closing Mesh Hub.",
                                parent=self.root)
            return
        self.root.destroy()

    def draw_nav(self):
        for child in self.sidebar.winfo_children():
            child.destroy()
        brand = frame(self.sidebar, SIDE)
        brand.pack(fill="x", padx=17, pady=(24, 24))
        icon = tk.Canvas(brand, width=32, height=32, bg=SIDE, bd=0, highlightthickness=0)
        icon.pack(side="left", padx=(0, 7))
        mesh_mark(icon, 3, 5, 0.65)
        label(brand, "Mesh Hub", 15, bold=True).pack(side="left")
        label(self.sidebar, "WORKSPACE", 8, MUTED, True).pack(anchor="w", padx=23, pady=(0, 7))
        self.navbar = frame(self.sidebar, SIDE)
        self.navbar.pack(fill="x", padx=12)
        names = {"Profiles": "▤    Profiles", "Radio setup": "⌁    Radio setup",
                 "Backups": "▣    Backups", "Activity": "≡    Activity"}
        for page in NAV:
            button(self.navbar, names[page], lambda name=page: self.visit(name),
                   "selected" if page == self.page else "nav", anchor="w",
                   state="disabled" if self.busy else "normal").pack(fill="x", pady=3)
        footer = frame(self.sidebar, SIDE)
        footer.pack(side="bottom", fill="x", padx=17, pady=20)
        hairline(footer, pady=(0, 12))
        label(footer, "●  Meshtastic", 10, GREEN, True).pack(anchor="w")
        label(footer, "MeshCore planned", 9, MUTED).pack(anchor="w", pady=(5, 12))
        label(footer, f"PORTABLE  /  v{VERSION}", 8, MUTED, True).pack(anchor="w")

    def draw(self):
        self.draw_nav()
        for child in self.page_frame.winfo_children():
            child.destroy()
        self.buttons = []
        status_bar = frame(self.page_frame, SIDE)
        status_bar.pack(side="bottom", fill="x")
        label(status_bar, "●", 9, GREEN).pack(side="left", padx=(20, 7))
        tk.Label(status_bar, textvariable=self.status, fg=MUTED, bg=SIDE, font=(FONT, 9),
                 anchor="w", padx=0, pady=8).pack(side="left", fill="x", expand=True)
        label(status_bar, "Local workspace", 9, MUTED).pack(side="right", padx=20)
        self.main = frame(self.page_frame)
        self.main.pack(fill="both", expand=True, padx=27, pady=(22, 16))
        {"Profiles": self.profiles, "Radio setup": self.radio, "Backups": self.backups, "Activity": self.activity}[self.page]()

    def action(self, parent, text, fn, kind="secondary", **kw):
        item = button(parent, text, fn, kind, **kw)
        self.buttons.append(item)
        return item

    def heading(self, title, subtitle):
        header = frame(self.main)
        header.pack(fill="x", pady=(0, 17))
        text = frame(header)
        text.pack(side="left", fill="x", expand=True)
        label(text, title, 27, bold=True).pack(anchor="w")
        label(text, subtitle, 10, MUTED, wraplength=560).pack(anchor="w", pady=(4, 0))
        actions = frame(header)
        actions.pack(side="right", anchor="n", pady=8)
        return actions

    def profiles(self):
        actions = self.heading("Profiles", "Build and share reusable configurations for your mesh radios.")
        self.action(actions, "Import", self.import_profile).pack(side="left", padx=(0, 7))
        self.action(actions, "+ New profile", lambda: ProfileEditor(self, Draft(""), "New profile"),
                    "primary").pack(side="left")
        scroll = Scroll(self.main)
        scroll.container.pack(fill="both", expand=True)
        scroll.inner.bind("<MouseWheel>", scroll.wheel)
        hero = frame(scroll.inner, "#202440", bordered=True)
        hero.pack(fill="x", pady=(0, 19))
        if self.root.winfo_width() >= 1040:
            hero_art(hero).pack(side="right", padx=(8, 16), pady=8)
        copy = frame(hero, "#202440")
        copy.pack(side="left", fill="both", expand=True, padx=20, pady=16)
        badge(copy, "MESHTASTIC", ACCENT, "#30345e").pack(anchor="w")
        label(copy, "Your mesh, ready to go.", 23, bold=True).pack(anchor="w", pady=(7, 3))
        label(copy, "Start from a profile or read a radio you already use.", 10, MUTED,
              wraplength=450).pack(anchor="w")
        self.action(copy, "Set up a radio  →", lambda: self.visit("Radio setup"), "primary").pack(anchor="w", pady=(12, 0))

        heading = frame(scroll.inner)
        heading.pack(fill="x", pady=(0, 8))
        label(heading, "Profile library", 16, bold=True).pack(side="left")
        label(heading, f"{len(self.library.items)} saved", 9, MUTED).pack(side="left", padx=10)
        filter_row = frame(scroll.inner)
        filter_row.pack(fill="x", pady=(0, 8))
        label(filter_row, "Search", 9, MUTED).pack(side="left", padx=(0, 7))
        search = entry(filter_row, self.query, width=27)
        search.pack(side="left", padx=(0, 8))
        label(filter_row, "Purpose", 9, MUTED).pack(side="left", padx=(2, 7))
        combo = ttk.Combobox(filter_row, values=("All purposes", *PURPOSES),
                             state="readonly", textvariable=self.filter, width=16)
        combo.pack(side="left")
        collection = frame(scroll.inner)
        collection.pack(fill="x", pady=(1, 0))

        def refresh(_event=None):
            for child in collection.winfo_children():
                child.destroy()
            self.buttons = [item for item in self.buttons if item.winfo_exists()]
            query = self.query.get().strip().casefold()
            purpose = self.filter.get()
            matches = [p for p in self.library.items.values()
                       if (purpose == "All purposes" or p.purpose == purpose)
                       and query in f"{p.name} {p.purpose} {p.notes}".casefold()]
            if matches:
                for profile in reversed(matches):
                    self.profile_card(collection, profile)
            else:
                empty = frame(collection, CARD, bordered=True)
                empty.pack(fill="x", pady=(0, 8))
                message = "No profiles match your filters." if self.library.items else "No saved profiles yet. Open a starter, import a profile, or create your own."
                label(empty, message, 10, MUTED, padx=14, pady=16, wraplength=620).pack(fill="x")

        refresh()
        search.bind("<KeyRelease>", refresh)
        combo.bind("<<ComboboxSelected>>", refresh)
        label(scroll.inner, "Starter profiles", 16, bold=True).pack(anchor="w", pady=(10, 8))
        starter_cards = frame(scroll.inner)
        starter_cards.pack(fill="x")
        for profile in self.starters:
            self.profile_card(starter_cards, profile, starter=True)

    def profile_card(self, parent, profile, starter=False):
        card = frame(parent, CARD, bordered=True)
        card.pack(fill="x", pady=(0, 7))
        icon = badge(card, "M", ACCENT, ACCENT_DARK)
        icon.configure(padx=10, pady=10)
        icon.pack(side="left", padx=(12, 10), pady=9)
        info = frame(card, CARD)
        info.pack(side="left", fill="x", expand=True, pady=9)
        name = profile.name
        if len(name) > 60:
            name = name[:57] + "…"
        label(info, name, 12, bold=True).pack(anchor="w")
        label(info, f"{profile.purpose}  ·  {self.adapters[profile.protocol].name}  ·  {len(profile.settings)} settings", 9, MUTED).pack(anchor="w")
        self.action(card, "Open  →", lambda: self.open_profile(profile, starter)).pack(side="right", padx=12, pady=10)

    def save_profile(self, draft, *, use_for_cloning=False):
        self.library.add(draft)
        self.status.set("Saved as a new profile")
        self.log("A new profile was saved.")
        self.query.set("")
        self.filter.set("All purposes")
        if use_for_cloning:
            self.choose_profile(self.library.items[draft.id], clone=True)
            self.status.set("Clone profile saved. Connect the next radio.")
            self.visit("Radio setup")
        else:
            self.visit("Profiles")

    def import_profile(self):
        path = filedialog.askopenfilename(parent=self.root, title="Import a profile as an editable copy", filetypes=PROFILE_FILES)
        if not path:
            return
        try:
            source, ignored = load_profile(read_json(Path(path)), self.adapters)
            if ignored:
                messagebox.showinfo("Profile imported with omissions",
                                    f"{len(ignored)} unknown or protected settings were omitted from this copy.", parent=self.root)
            self.log("A profile was opened as an editable import.")
            ProfileEditor(self, source.fork(f"{source.name[:92]} copy"), "Edit imported copy")
        except (MeshError, OSError) as exc:
            self.show_error(exc)

    def open_profile(self, profile, starter):
        dialog = window(self.root, "Profile details · Mesh Hub", 755, 595)
        body = frame(dialog)
        body.pack(fill="both", expand=True, padx=23, pady=18)
        header = frame(body)
        header.pack(fill="x")
        label(header, profile.name, 23, bold=True, wraplength=620).pack(anchor="w")
        label(header, f"{self.adapters[profile.protocol].name}  ·  {profile.purpose}", 10, MUTED).pack(anchor="w", pady=(4, 8))
        if profile.notes:
            note = profile.notes if len(profile.notes) < 280 else profile.notes[:277] + "…"
            label(body, note, 10, MUTED, wraplength=675).pack(anchor="w", pady=(0, 11))
        table_box, table = treeview(body, (("value", "Profile value", 270, True),))
        table.heading("#0", text="Setting", anchor="w")
        table.column("#0", width=330, minwidth=240)
        table_box.pack(fill="both", expand=True)
        adapter = self.adapters[profile.protocol]
        for group in adapter.categories:
            children = [(path, val) for path, val in profile.settings.items() if self.adapters[profile.protocol].settings[path].category == group]
            if children:
                parent = table.insert("", "end", text=group, open=True)
                for path, val in children:
                    table.insert(parent, "end", text=self.adapters[profile.protocol].settings[path].label, values=(adapter.format_value(path, val),))
        footer = frame(body)
        footer.pack(fill="x", pady=(13, 0))

        def open_editor():
            dialog.destroy()
            ProfileEditor(self, profile.fork(f"{profile.name[:92]} copy"), "Adapt a profile")

        def choose():
            dialog.destroy()
            self.choose_profile(profile)
            self.visit("Radio setup")

        def remove():
            if messagebox.askyesno("Delete saved profile?", "Remove this profile from your library?", parent=dialog):
                try:
                    self.library.delete(profile)
                    dialog.destroy()
                    self.log("A profile was deleted from the library.")
                    self.draw()
                except OSError as exc:
                    self.show_error(exc, dialog)

        if not starter:
            button(footer, "Delete", remove, "danger").pack(side="left")
        button(footer, "Use on a radio", choose, "primary").pack(side="right")
        button(footer, "Export", lambda: self.export_profile(profile, dialog)).pack(side="right", padx=7)
        button(footer, "Edit a copy", open_editor).pack(side="right")

    def export_profile(self, profile, parent):
        dialog = window(parent, "Share a profile · Mesh Hub", 590, 325)
        body = frame(dialog)
        body.pack(fill="both", expand=True, padx=22, pady=16)
        label(body, "Export profile", 21, bold=True).pack(anchor="w")
        label(body, "The export is a readable file. Share it only with people who should receive any keys or credentials you include.",
              10, MUTED, wraplength=530).pack(anchor="w", pady=(6, 11))
        channel, mqtt = tk.BooleanVar(), tk.BooleanVar()
        check(body, "Include channel shared keys", channel).pack(anchor="w")
        check(body, "Include MQTT username and password", mqtt).pack(anchor="w")

        def save():
            path = filedialog.asksaveasfilename(parent=dialog, title="Save shared profile", defaultextension=".meshprofile",
                                                initialfile="shared.meshprofile", filetypes=PROFILE_FILES)
            if not path:
                return
            try:
                atomic_json(Path(path), share_profile(profile, self.adapters[profile.protocol], channel.get(), mqtt.get()))
                self.log("A profile was exported.")
                self.status.set("Profile exported")
                dialog.destroy()
            except (MeshError, OSError) as exc:
                self.show_error(exc, dialog)

        button(body, "Save export", save, "primary").pack(side="right", pady=12)
        button(body, "Cancel", dialog.destroy, "quiet").pack(side="right", padx=7, pady=12)

    def choose_profile(self, profile, *, select_changes=True, clone=False):
        self.current = profile
        self.clone_mode = bool(profile and clone)
        self.include_hidden.set(profile is None)
        self.restore = None
        self.restore_identity = {}
        self.clear_channels = ()
        self.selected = self.suggested_selection() if select_changes else set()
        self.tidy.set(False)
        self.last_result = None

    def radio(self):
        actions = self.heading("Radio setup", "Read and configure a Meshtastic radio.")
        if self.last_result and self.last_result.checks:
            self.action(actions, "View verification", self.open_verification, "quiet").pack(side="right", padx=(6, 0))
        if self.snapshot is None:
            self.connection_controls()
        else:
            if not self.restore:
                self.action(actions, "Manage channels", self.manage_channels).pack(side="right")
                if self.snapshot.writable:
                    self.action(actions, "Edit settings", self.edit_radio_settings, "quiet").pack(side="right", padx=(0, 5))
            self.apply_controls()

    def connection_controls(self):
        box = frame(self.main, CARD, bordered=True)
        box.pack(fill="x")
        body = frame(box, CARD)
        body.pack(fill="x", padx=17, pady=16)
        title = frame(body, CARD)
        title.pack(fill="x")
        label(title, "Read your radio", 18, bold=True).pack(side="left")
        badge(title, "MESHTASTIC").pack(side="right", pady=4)
        if self.current is not None:
            label(body, f"Selected profile  ·  {self.current.name}", 10, ACCENT, wraplength=650).pack(anchor="w", pady=(6, 0))
        label(body, "Connection method", 9, MUTED, True).pack(anchor="w", pady=(14, 4))
        methods = frame(body, CARD)
        methods.pack(fill="x")
        for method in self.adapter.methods:
            self.action(methods, method, lambda m=method: self.pick_method(m),
                        "selected" if self.method.get() == method else "secondary").pack(side="left", padx=(0, 5))
        method = self.method.get()
        instructions = {
            USB: "Connect the radio using a USB data cable. Close other radio apps, then choose its COM port.",
            TCP: "Enter the radio’s local address. The Meshtastic TCP connection is unencrypted. Use a trusted local network.",
            BLE: "Turn on Bluetooth, wake the radio and close any companion app. Pair through Windows if the radio asks.",
            DEMO: "Practice with a simulated radio. Changes stay in this session and affect no hardware.",
        }
        label(body, instructions[method], 10, MUTED, wraplength=650).pack(anchor="w", pady=(15, 7))
        if method != DEMO:
            fields = frame(body, CARD)
            fields.pack(fill="x", pady=(3, 6))
            fields.columnconfigure(0, weight=1)
            if method == TCP:
                label(fields, "Radio hostname or IP address", 9, MUTED).grid(row=0, column=0, sticky="w")
                entry(fields, self.address).grid(row=1, column=0, sticky="ew", padx=(0, 8), pady=(4, 0))
                label(fields, "Port", 9, MUTED).grid(row=0, column=1, sticky="w")
                entry(fields, self.port, width=9).grid(row=1, column=1, sticky="ew", pady=(4, 0))
            else:
                label(fields, "Serial port" if method == USB else "Bluetooth device", 9, MUTED).grid(row=0, column=0, sticky="w")
                options = list(self.locations)
                if not options and method == USB:
                    try:
                        self.locations = {name: addr for addr, name in self.adapter.discover(USB)}
                    except OSError:
                        self.locations = {}
                    options = list(self.locations)
                combo = ttk.Combobox(fields, values=options, textvariable=self.address, state="normal")
                combo.grid(row=1, column=0, sticky="ew", padx=(0, 8), pady=(4, 0))
                self.action(fields, "Refresh ports" if method == USB else "Scan for radios", self.scan).grid(row=1, column=1, sticky="ew")
        footer = frame(body, CARD)
        footer.pack(fill="x", pady=(12, 0))
        self.action(footer, "Start demo" if method == DEMO else "Read radio", self.read_radio, "primary").pack(side="right")
        lower = frame(self.main)
        lower.pack(fill="x", pady=17)
        for index, (tag, description) in enumerate((
            ("Read", "See what your radio reports"),
            ("Review", "Select and validate changes"),
            ("Verify", "Check what the radio saved"),
        )):
            lower.columnconfigure(index, weight=1, uniform="steps")
            card = frame(lower, CARD, bordered=True)
            card.grid(row=0, column=index, sticky="ew", padx=(0, 8 if index < 2 else 0))
            label(card, tag, 12, bold=True).pack(anchor="w", padx=12, pady=(11, 3))
            label(card, description, 9, MUTED, wraplength=205).pack(anchor="w", padx=12, pady=(0, 12))

    def pick_method(self, method):
        if method != self.method.get():
            self.method.set(method)
            self.address.set("")
            self.locations = {}
            self.draw()

    def scan(self):
        method = self.method.get()

        def got(items):
            self.locations = {name: addr for addr, name in items}
            self.address.set(next(iter(self.locations)) if self.locations else "")
            self.status.set(f"{len(items)} connection option{'s' if len(items) != 1 else ''} found")
            self.log(f"Discovery found {len(items)} connection options.")
            self.draw()

        self.start(f"Scanning {method}.", lambda: self.adapter.discover(method), got)

    def read_radio(self):
        method = self.method.get()
        address = self.locations.get(self.address.get(), self.address.get().strip())
        try:
            port = int(self.port.get()) if method == TCP else 4403
        except ValueError:
            self.show_error(MeshError("Enter a port number from 1 to 65535."))
            return
        endpoint = Endpoint(method, address, port)

        def got(snapshot):
            self.endpoint, self.snapshot = endpoint, snapshot
            self.selected = self.suggested_selection()
            self.status.set("Radio settings read")
            self.log(f"Read {snapshot.transport}. Reported {len(snapshot.supported)} applicable settings.")
            if not snapshot.writable:
                self.log(snapshot.restriction)
            self.draw()

        self.start(f"Reading settings over {method}.", lambda: self.adapter.read(endpoint), got)

    def switch_radio(self):
        self.snapshot = None
        self.endpoint = None
        self.selected = set()
        self.restore_identity = {}
        self.clear_channels = ()
        self.tidy.set(False)
        self.address.set("")
        self.locations = {}
        if self.restore:
            self.current = None
            self.clone_mode = False
        self.restore = None
        self.last_result = None
        self.draw()

    def apply_controls(self):
        device = self.snapshot
        box = frame(self.main, CARD, bordered=True)
        box.pack(fill="x", pady=(0, 11))
        body = frame(box, CARD)
        body.pack(fill="x", padx=13, pady=9)
        self.action(body, "Next radio" if self.clone_mode else "Switch radio", self.switch_radio).pack(side="right", padx=(6, 0))
        self.action(body, "Save clone profile", self.capture_profile).pack(side="right", padx=3)
        self.action(body, "Read again", self.refresh_radio, "quiet").pack(side="right", padx=3)
        title = frame(body, CARD)
        title.pack(side="left", fill="x", expand=True)
        label(title, device.model.replace("_", " "), 14, bold=True, wraplength=320).pack(anchor="w")
        transport = self.endpoint.address if device.transport == USB and self.endpoint else device.transport
        label(title, f"{device.target}  ·  {device.firmware}  ·  {transport}", 9, MUTED, wraplength=380).pack(anchor="w")
        if device.restriction:
            label(self.main, device.restriction, 9, YELLOW, wraplength=780).pack(anchor="w", pady=(0, 7))

        selector = frame(self.main)
        selector.pack(fill="x", pady=(0, 8))
        label(selector, "Settings source", 10, MUTED, True).pack(side="left", padx=(0, 8))
        options = [None, *self.library.items.values(), *self.starters]
        if self.current and all(item is None or item.id != self.current.id for item in options):
            options.append(self.current)
        # Combobox indexes keep equally named editable copies distinct.
        options_text = ["Choose a profile"] + [f"{p.name} · {p.purpose}"[:115] for p in options[1:]]
        dropdown = ttk.Combobox(selector, values=options_text, state="readonly", width=38)
        dropdown.pack(side="left", fill="x", expand=True)
        current_index = next((i for i, item in enumerate(options)
                              if item is not None and self.current is not None and item.id == self.current.id), 0)
        dropdown.current(current_index)

        def changed(_event):
            if self.busy:
                dropdown.current(current_index)
                return
            self.choose_profile(options[dropdown.current()])
            self.draw()

        dropdown.bind("<<ComboboxSelected>>", changed)
        check(selector, "Show all device settings", self.include_hidden, self.draw).pack(side="right", padx=(8, 0))
        if not self.current:
            self.include_hidden.set(True)
        rows = self.adapter.settings
        profile_settings = self.current.settings if self.current else {}
        paths = [path for path in rows if self.include_hidden.get() or path in profile_settings]
        actions = frame(self.main)
        actions.pack(fill="x", pady=(0, 8))
        self.selection_label = label(actions, "", 10, MUTED, bold=True)
        self.selection_label.pack(side="left")
        self.action(actions, "Clear selection", lambda: self.select_paths(set()), "quiet").pack(side="right")
        self.action(actions, "Select supported", lambda: self.select_paths(set(profile_settings) & device.supported)).pack(side="right", padx=5)
        if self.current and self.current.id in self.library.items and device.writable:
            clone = tk.BooleanVar(value=self.clone_mode)

            def change_clone_scope():
                if self.busy:
                    clone.set(self.clone_mode)
                    return
                self.clone_mode = clone.get()
                self.selected = self.suggested_selection()
                self.draw()

            check(actions, "Use full profile", clone, change_clone_scope).pack(side="right", padx=(5, 0))
        if self.restore:
            label(self.main, f"Backup from {self.restore.get('target', 'unknown')}  ·  Restore scope is checked against this radio.",
                  9, YELLOW, wraplength=700).pack(anchor="w", pady=(0, 5))
            if self.restore_identity:
                label(self.main, "Protected key pair selected for explicit restore.", 9, YELLOW).pack(anchor="w", pady=(0, 5))
        if self.clear_channels:
            slots = ", ".join(map(str, self.clear_channels))
            label(self.main, f"Channel slots staged to clear · {slots}", 10, YELLOW).pack(anchor="w", pady=(0, 5))
        controls = frame(self.main)
        controls.pack(side="bottom", fill="x", pady=(9, 0))
        if self.adapter.cleanup_label:
            check(controls, self.adapter.cleanup_label, self.tidy).pack(side="left")
        self.action(controls, "Preview changes  →", self.preview, "primary",
                    state="normal" if device.writable else "disabled").pack(side="right")
        if self.last_result:
            result = self.last_result
            label(self.main, f"{result.status} · {result.detail}", 9, GREEN if result.status == "Verified" else YELLOW,
                  wraplength=760, pady=4).pack(side="bottom", fill="x")
        box, table = treeview(self.main, (("support", "Availability", 122, False),
                                          ("before", "Radio value", 148, True),
                                          ("desired", "Profile value", 148, True)), height=8)
        box.pack(fill="both", expand=True)
        table.heading("#0", text="Use   Setting", anchor="w")
        table.column("#0", width=242, minwidth=175)
        table.tag_configure("unavailable", foreground="#8c99af")
        table.tag_configure("category", foreground=ACCENT)
        table.tag_configure("selected", foreground=GREEN)
        self.selection_table = table
        self.groups = defaultdict(list)
        eligible = self.usable_selection()
        for category in self.adapter.categories:
            children = [path for path in paths if rows[path].category == category]
            if not children:
                continue
            group_key = f"group:{category}"
            table.insert("", "end", iid=group_key, text=category, open=category != self.adapter.categories[0] or len(paths) <= 24, tags=("category",))
            for path in children:
                supported = path in device.supported
                availability = ("Supported" if device.writable else "Read-only") if supported else "Unavailable"
                if path in profile_settings and supported and path not in eligible:
                    availability = "Unsupported value"
                values = (availability, self.adapter.format_value(path, device.settings.get(path)),
                          self.adapter.format_value(path, profile_settings.get(path)))
                table.insert(group_key, "end", iid=path, text=rows[path].label, tags=("" if supported else "unavailable",),
                             values=values)
                if device.writable and path in eligible:
                    self.groups[group_key].append(path)
        self.repaint_checkboxes()

        def clicked(event):
            row = table.identify_row(event.y)
            if row and not table.identify_element(event.x, event.y).endswith("indicator"):
                self.toggle_row(row)

        table.bind("<ButtonRelease-1>", clicked)
        table.bind("<space>", lambda _e: self.toggle_row(table.focus()))

    def usable_selection(self):
        if self.current is None:
            return set()
        values = self.current.settings
        choices = self.snapshot.choices
        return {
            path for path in values.keys() & self.snapshot.supported
            if path not in choices or values[path] in choices[path] or values[path] == self.snapshot.settings.get(path)
        }

    def suggested_selection(self):
        if self.snapshot is None or not self.snapshot.writable or self.current is None:
            return set()
        usable = self.usable_selection()
        if self.clone_mode:
            return usable
        values = {path: self.current.settings[path] for path in usable}
        return self.adapter.suggested_selection(self.snapshot, values)

    def selected_settings(self):
        if self.current is None:
            return {}
        return {path: self.current.settings[path] for path in self.selected & self.usable_selection()}

    def manage_channels(self):
        if self.snapshot is None or self.restore:
            return

        def stage(settings, clears):
            source = Draft("Channel changes", self.snapshot.protocol, "Device setup", settings=settings) if settings else None
            self.choose_profile(source)
            self.clear_channels = clears
            self.status.set("Channel changes staged for preview")
            self.draw()

        ChannelEditor(self, self.snapshot, self.selected_settings(), self.clear_channels, stage)

    def edit_radio_settings(self):
        if self.snapshot is None or not self.snapshot.writable or self.restore:
            return
        draft = self.current.fork("Radio changes") if self.current else Draft(
            "Radio changes", protocol=self.snapshot.protocol, purpose="Device setup",
        )
        draft.settings = self.selected_settings()
        clears = self.clear_channels

        def stage(staged):
            self.choose_profile(staged)
            self.clear_channels = clears
            self.status.set("Settings staged for review")
            self.draw()

        ProfileEditor(self, draft, "Edit radio settings", snapshot=self.snapshot, on_stage=stage)

    def select_paths(self, paths):
        if self.snapshot.writable:
            self.selected = set(paths) & self.usable_selection()
            self.repaint_checkboxes()

    def toggle_row(self, row):
        if not self.snapshot.writable:
            return
        if row.startswith("group:"):
            group = set(self.groups[row])
            self.selected = self.selected - group if group <= self.selected else self.selected | group
        elif row in self.usable_selection():
            if row in self.selected:
                self.selected.remove(row)
            else:
                self.selected.add(row)
        self.repaint_checkboxes()

    def repaint_checkboxes(self):
        eligible = self.usable_selection() if self.snapshot.writable else set()
        table = self.selection_table
        spec = self.adapter.settings
        selected = self.selected & eligible
        if self.current is None:
            summary = "Choose a profile or edit settings"
        elif not self.current.settings:
            summary = "This profile has no settings"
        else:
            changing = sum(
                not self.adapter.same_value(path, self.snapshot.settings.get(path), self.current.settings[path])
                for path in selected
            )
            summary = f"{len(selected)} selected · {changing} with different values"
        self.selection_label.configure(text=summary)
        for row in table.get_children():
            group = set(self.groups[row])
            chosen = self.selected & group
            marker = "☑  " if group and group <= chosen else "▣  " if chosen else "☐  " if group else ""
            table.item(row, text=marker + row.split(":", 1)[1])
            for path in table.get_children(row):
                marker = "☑  " if path in self.selected else "☐  " if path in eligible else "     "
                tag = "selected" if path in self.selected else "unavailable" if path not in self.snapshot.supported else ""
                table.item(path, text=marker + spec[path].label, tags=(tag,))

    def refresh_radio(self):
        adapter, endpoint, previous = self.adapter, self.endpoint, self.snapshot

        def got(snapshot):
            from .meshtastic_adapter import same_radio
            if not same_radio(previous, snapshot):
                self.switch_radio()
                self.show_error(MeshError("The connection reached a different radio. Read it as a new target."))
                return
            self.snapshot = snapshot
            self.last_result = None
            self.selected.intersection_update(self.usable_selection())
            self.status.set("Radio settings refreshed")
            self.log("Radio settings refreshed.")
            self.draw()

        self.start("Refreshing settings from the last radio.", lambda: adapter.read(endpoint), got)

    def capture_profile(self):
        values = {}
        optional_values = {}
        for path in self.snapshot.supported:
            spec = self.adapter.settings[path]
            value = self.snapshot.settings.get(path)
            try:
                validate_value(spec, value)
            except MeshError:
                continue
            if path.startswith("channels."):
                slot = path.split(".")[1]
                current_name = self.snapshot.settings.get(f"channels.{slot}.name", "")
                if current_name.casefold() == "admin":
                    continue
                if self.snapshot.settings.get(f"channels.{slot}.role") == "DISABLED" and not path.endswith(".role"):
                    continue
            if path in MQTT_CREDENTIALS:
                if path != "mqtt.password" or value != MQTT_PASSWORD_RESERVED:
                    optional_values[path] = value
            else:
                values[path] = value
        for slot in range(1, 8):
            if slot_is_reported(self.snapshot, slot) and channel_is_empty(
                self.snapshot.settings, slot, self.snapshot.channel_metadata.get(slot, b""),
            ):
                values.update(empty_slot_settings(slot))
        draft = Draft(f"{self.snapshot.model.replace('_', ' ')[:62]} clone", purpose="Device setup",
                      notes="Reusable configuration captured from a prepared radio.", settings=values)
        ProfileEditor(self, draft, "Save a clone profile", use_for_cloning=True, optional_values=optional_values)

    def preview(self):
        plan = self.adapter.preview(self.snapshot, self.selected_settings(), self.tidy.get(), self.restore_identity,
                                    clear_channels=self.clear_channels)
        if self.current:
            unavailable = len(set(self.current.settings) - self.usable_selection())
            if unavailable:
                plan.warnings.append(f"{unavailable} profile settings or values are unavailable on this connection.")
            omitted_empties = profile_empty_slots(self.current.settings) - set(plan.empty_channels)
            if omitted_empties:
                slots = ", ".join(map(str, sorted(omitted_empties)))
                plan.warnings.append(f"Empty-slot actions for {slots} are outside this selection. Select the complete slot action to apply them.")
        count = len(plan.changes) + len(plan.clear_channels) + bool(plan.identity)
        self.log(f"Preview planned {count} changes with {len(plan.errors)} blocking issues.")
        self.open_preview(plan)

    def empty_preview_message(self):
        if self.current is None:
            return "Choose a profile or use Edit settings to change a value."
        if not self.current.settings:
            return "This profile is empty. Use Edit settings to add a value."
        if not self.usable_selection():
            return "This radio has no supported values from the selected source."
        if not self.selected:
            if not self.suggested_selection():
                return "The supported profile values already match this radio. Use Edit settings to make a change."
            return "No settings selected. Check the settings you want to apply."
        return "The selected values already match this radio."

    def open_verification(self):
        result = self.last_result
        dialog = window(self.root, "Apply verification · Mesh Hub", 875, 585)
        body = frame(dialog)
        body.pack(fill="both", expand=True, padx=21, pady=16)
        label(body, "Apply verification", 23, bold=True).pack(anchor="w")
        label(body, f"{result.status} · {result.detail}", 10, MUTED, wraplength=775).pack(anchor="w", pady=(5, 10))
        box, table = treeview(body, (("expected", "Reviewed", 178, True), ("reported", "Radio read", 178, True),
                                     ("match", "Comparison", 110, False)), height=10)
        box.pack(fill="both", expand=True)
        table.heading("#0", text="Setting", anchor="w")
        table.column("#0", width=222, minwidth=165)
        table.tag_configure("different", foreground=YELLOW)
        for item in result.checks:
            comparison = {True: "Matches read", False: "Differs", None: "Unavailable"}[item.matches]
            table.insert("", "end", text=item.label, values=(item.expected, item.reported, comparison),
                         tags=("different",) if item.matches is not True else ())
        button(body, "Close", dialog.destroy, "primary").pack(side="right", pady=(10, 0))

    def open_preview(self, plan):
        dialog = window(self.root, "Review changes · Mesh Hub", 880, 685)
        body = frame(dialog)
        body.pack(fill="both", expand=True, padx=21, pady=16)
        label(body, "Review changes", 23, bold=True).pack(anchor="w")
        label(body, f"{plan.snapshot.model.replace('_', ' ')}  ·  {plan.snapshot.target}  ·  {plan.snapshot.transport}", 10, MUTED,
              wraplength=730).pack(anchor="w", pady=(4, 9))
        box, table = treeview(body, (("from", "Radio value", 165, True), ("to", "After apply", 165, True),
                                     ("reason", "Source", 130, False)), height=6)
        table.heading("#0", text="Setting", anchor="w")
        table.column("#0", width=211, minwidth=145)
        box.pack(fill="both", expand=True)
        for change in plan.changes:
            before = self.adapter.format_value(change.path, change.before)
            after = self.adapter.format_value(change.path, change.after)
            if change.path.endswith(".psk") and before == after:
                after = "New key (hidden)"
            source = change.source
            if plan.has_region_followup:
                source = "Step 1 · Region" if change.path == "lora.region" else "Step 2 · Settings"
            table.insert("", "end", text=self.adapter.settings[change.path].label, values=(before, after, source))
        if plan.has_region_followup:
            changed = {change.path for change in plan.changes}
            for path in ("lora.tx_enabled", "lora.ignore_mqtt", "mqtt.root"):
                if path in plan.desired_settings and path not in changed:
                    formatted = self.adapter.format_value(path, plan.desired_settings[path])
                    table.insert("", "end", text=self.adapter.settings[path].label,
                                 values=(formatted, formatted, "Recheck at step 2"))
        for slot in plan.empty_channels:
            table.insert("", "end", text=f"Slot {slot} · Clear channel",
                         values=("Stored settings" if slot in plan.clear_channels else "Already empty",
                                 "Disabled and empty", "Clear slot"))
        if plan.identity:
            table.insert("", "end", text="Protected device key pair", values=("Set (hidden)", "Restore (hidden)", "Encrypted backup"))
        has_changes = plan.has_operations
        if not has_changes and not plan.errors:
            label(body, self.empty_preview_message(), 10, MUTED, wraplength=760).pack(anchor="w", pady=(9, 2))
        if plan.errors or plan.warnings:
            label(body, "Validation", 11, bold=True).pack(anchor="w", pady=(8, 4))
            warning_box = textbox(body, wrap="word", height=min(8, max(3, len(plan.errors) + len(plan.warnings) + 1)))
            warning_box.pack(fill="x")
            warning_box.tag_configure("error", foreground=RED)
            warning_box.tag_configure("warning", foreground=YELLOW)
            for err in plan.errors:
                warning_box.insert("end", f"Fix before applying · {err}\n", "error")
            for warn in plan.warnings:
                warning_box.insert("end", f"Review · {warn}\n", "warning")
            warning_box.configure(state="disabled")
        if plan.errors:
            label(body, "Apply is unavailable until the issues shown above are resolved.",
                  9, RED, wraplength=760).pack(anchor="w", pady=(7, 2))
        timing_fields = None
        if plan.snapshot.transport == USB and has_changes and not plan.errors:
            default_timing = default_usb_timing(plan.snapshot.model)
            timing = self.usb_timings.get(plan.snapshot.model, default_timing)
            fields = frame(body)
            fields.pack(fill="x", pady=(9, 3))
            label(fields, "After USB reconnect (seconds)", 9, MUTED, True).pack(side="left", padx=(0, 6))
            reconnect = tk.StringVar(value=str(timing.after_reconnect))
            entry(fields, reconnect, width=4).pack(side="left", padx=(0, 22))
            label(fields, "Between setting writes (seconds)", 9, MUTED, True).pack(side="left", padx=(0, 6))
            spacing = tk.StringVar(value=str(timing.between_writes))
            entry(fields, spacing, width=4).pack(side="left")
            label(body, f"This model defaults to {default_timing.after_reconnect} seconds after a restart. "
                        "Mesh Hub then checks that the firmware is ready.", 9, MUTED, wraplength=770).pack(anchor="w")
            timing_fields = reconnect, spacing
        footer = frame(body)
        footer.pack(fill="x", pady=(6, 0))
        can_apply = has_changes and not plan.errors

        def apply():
            if not can_apply:
                return
            usb_timing = None
            if timing_fields:
                try:
                    usb_timing = UsbTiming(*(int(field.get()) for field in timing_fields))
                except ValueError:
                    self.show_error(MeshError("Enter whole seconds for both USB waits."), dialog)
                    return
                except MeshError as exc:
                    self.show_error(exc, dialog)
                    return
            count = len(plan.changes) + len(plan.clear_channels) + bool(plan.identity)
            target = plan.snapshot
            action = f"Apply {count} reviewed change{'s' if count != 1 else ''} to {target.model.replace('_', ' ')} ({target.target})?"
            if plan.identity:
                action += "\n\nThis includes restoring the protected device key pair."
            if plan.clear_channels:
                slots = ", ".join(map(str, plan.clear_channels))
                action += f"\n\nClear channel slots {slots}, including their stored keys?"
            if not messagebox.askyesno("Confirm radio write", action, default=messagebox.NO, parent=dialog):
                return
            dialog.destroy()
            endpoint, adapter = self.endpoint, self.adapter
            if usb_timing:
                self.usb_timings[target.model] = usb_timing
                self.log(f"USB timing. {usb_timing.after_reconnect} seconds after reconnect and "
                         f"{usb_timing.between_writes} seconds between setting writes.")
            self.log("Approved checks. " + ", ".join(item.label for item in verification_checks(plan)) + ".")

            def finished(result):
                self.last_result = result
                remaining = self.selected
                self.selected = set()
                self.tidy.set(False)
                self.restore_identity = {}
                self.clear_channels = ()
                if result.snapshot is not None:
                    self.snapshot = result.snapshot
                    if result.endpoint is not None and result.endpoint != endpoint:
                        self.endpoint = result.endpoint
                        self.address.set(result.endpoint.address)
                    if result.status != "Verified":
                        self.selected = remaining & self.usable_selection()
                else:
                    self.snapshot = None
                    self.endpoint = None
                    self.restore = None
                    if self.current and self.current.purpose == "Backup restore":
                        self.current = None
                self.status.set(result.status)
                for matches, description in ((True, "Matched in the read"), (False, "Different in the read"),
                                             (None, "Unavailable in the read")):
                    names = [item.label for item in result.checks if item.matches is matches]
                    if names:
                        self.log(f"{description}. " + ", ".join(names) + ".")
                self.log(f"Apply result. {result.status}. {len(result.mismatches)} read-back notes. "
                         f"Firmware {plan.snapshot.firmware} over {plan.snapshot.transport}.")
                self.draw()
                details = result.detail
                if result.snapshot and (plan.empty_channels or any(
                    change.path.startswith("channels.") for change in plan.changes
                )):
                    lines = []
                    for slot in range(8):
                        values = result.snapshot.settings
                        if not slot_is_reported(result.snapshot, slot):
                            description = "Unavailable"
                        elif channel_is_empty(values, slot, result.snapshot.channel_metadata.get(slot, b"")):
                            description = "Empty"
                        elif values.get(f"channels.{slot}.role") == "DISABLED":
                            description = "Disabled with stored settings"
                        else:
                            description = effective_name(values, slot)
                        lines.append(f"{slot} · {description}")
                    details += "\n\nChannels read from the radio\n" + "\n".join(lines)
                if result.mismatches:
                    details += "\n\nReview these settings\n" + "\n".join(result.mismatches)
                if result.checks:
                    matched = sum(item.matches is True for item in result.checks)
                    details += f"\n\n{matched} of {len(result.checks)} approved checks matched the radio read."
                    details += " Open View verification to compare individual settings."
                messagebox.showinfo(result.status, details, parent=self.root)

            self.start("Applying the reviewed plan.",
                       lambda: adapter.apply(endpoint, plan, self.progress, usb_timing=usb_timing), finished)

        button(footer, "Back to selection", dialog.destroy, "quiet").pack(side="right", padx=(5, 0))
        button(footer, "Apply and verify", apply, "primary", state="normal" if can_apply else "disabled").pack(side="right")
        if not self.restore and self.snapshot.writable:
            def edit():
                dialog.destroy()
                self.edit_radio_settings()

            button(footer, "Edit settings", edit, "quiet").pack(side="left")
            if self.clear_channels:
                def channels():
                    dialog.destroy()
                    self.manage_channels()

                button(footer, "Manage channels", channels, "quiet").pack(side="left", padx=5)

    def backups(self):
        self.heading("Backups", "Save a copy of the radio settings Mesh Hub can read, or review a restore.")
        if self.snapshot:
            box = frame(self.main, CARD, bordered=True)
            box.pack(fill="x", pady=(0, 13))
            label(box, f"Last radio read   ·   {self.snapshot.model.replace('_', ' ')}   ·   {self.snapshot.target}",
                  11, bold=True, padx=15, pady=13, wraplength=740).pack(anchor="w")
        else:
            box = frame(self.main, CARD, bordered=True)
            box.pack(fill="x", pady=(0, 13))
            label(box, "Read a radio before backing it up or restoring settings to it.", 10, MUTED, padx=15, pady=13,
                  wraplength=720).pack(side="left")
            self.action(box, "Read a radio", lambda: self.visit("Radio setup")).pack(side="right", padx=12, pady=7)
        for title, text, action, fn in (
            ("Create a backup", "Save configuration and channel keys using a passphrase, a four-digit PIN, or an unencrypted file.",
             "Create backup", self.backup_dialog),
            ("Restore from a backup", "Open a backup and select settings to restore. Restoring a protected key pair requires a matching hardware ID and separate confirmation.",
             "Open backup", self.restore_dialog),
        ):
            card = frame(self.main, CARD, bordered=True)
            card.pack(fill="x", pady=(0, 10))
            content = frame(card, CARD)
            content.pack(side="left", fill="x", expand=True, padx=15, pady=14)
            label(content, title, 15, bold=True).pack(anchor="w")
            label(content, text, 10, MUTED, wraplength=495).pack(anchor="w", pady=(5, 0))
            self.action(card, action, fn, state="normal" if self.snapshot else "disabled").pack(side="right", padx=13)

    def backup_dialog(self):
        dialog = window(self.root, "Create backup · Mesh Hub", 605, 425)
        body = frame(dialog)
        body.pack(fill="both", expand=True, padx=22, pady=17)
        label(body, "Create backup", 21, bold=True).pack(anchor="w")
        label(body, "Backup protection", 9, MUTED).pack(anchor="w", pady=(11, 3))
        mode = tk.StringVar(value="Passphrase")
        chooser = ttk.Combobox(body, textvariable=mode, values=tuple(BACKUP_MODES), state="readonly", width=20)
        chooser.pack(anchor="w")
        hint = label(body, "", 10, MUTED, wraplength=540)
        hint.pack(anchor="w", pady=(6, 9))
        password, repeat, identity = tk.StringVar(), tk.StringVar(), tk.BooleanVar()
        credentials = frame(body)
        first_label = label(credentials, "", 9, MUTED)
        first_label.pack(anchor="w")
        entry(credentials, password, show="•").pack(fill="x", pady=(2, 7))
        second_label = label(credentials, "", 9, MUTED)
        second_label.pack(anchor="w")
        entry(credentials, repeat, show="•").pack(fill="x", pady=(2, 7))
        capable = bool(self.snapshot.identity and self.snapshot.hardware_id)
        identity_check = check(body, "Include the protected device key pair", identity,
                               state="normal" if capable else "disabled")
        identity_check.pack(anchor="w")
        if not capable:
            label(body, "The read did not include both device keys and a stable hardware ID.", 9, MUTED, wraplength=530).pack(anchor="w")
        else:
            label(body, "Select only if you need to restore this radio’s identity.", 9, MUTED).pack(anchor="w")

        def show_mode(_event=None):
            protection = BACKUP_MODES[mode.get()]
            password.set("")
            repeat.set("")
            identity.set(False)
            if protection == BackupProtection.UNENCRYPTED:
                credentials.pack_forget()
                hint.configure(text="Anyone with the file can read the included settings, keys and credentials.", fg=YELLOW)
            elif protection == BackupProtection.PIN:
                credentials.pack(fill="x", before=identity_check)
                first_label.configure(text="PIN")
                second_label.configure(text="Confirm PIN")
                hint.configure(text="A four-digit PIN can be guessed offline. Use a passphrase for sensitive backups.", fg=YELLOW)
            else:
                credentials.pack(fill="x", before=identity_check)
                first_label.configure(text="Passphrase")
                second_label.configure(text="Confirm passphrase")
                hint.configure(text="Use 12 to 256 characters. Keep the passphrase separate from the backup.", fg=MUTED)

        chooser.bind("<<ComboboxSelected>>", show_mode)
        show_mode()

        def begin():
            protection = BACKUP_MODES[mode.get()]
            secret = password.get()
            try:
                validate_backup_secret(protection, secret)
                if protection != BackupProtection.UNENCRYPTED and secret != repeat.get():
                    raise MeshError("The PINs do not match." if protection == BackupProtection.PIN else "The passphrases do not match.")
            except MeshError as exc:
                self.show_error(exc, dialog)
                return
            name = filedialog.asksaveasfilename(parent=dialog, defaultextension=".meshbackup", initialfile="radio.meshbackup",
                                                filetypes=BACKUP_FILES)
            if not name:
                return
            keys, endpoint, adapter, previous = identity.get(), self.endpoint, self.adapter, self.snapshot
            dialog.destroy()

            def work():
                from .meshtastic_adapter import same_radio
                current = adapter.read(endpoint)
                if not same_radio(previous, current):
                    raise MeshError("The backup read reached a different radio. Read the intended radio first.")
                save_backup(Path(name), current, secret, keys, protection=protection)

            def done(_value):
                self.status.set("Backup saved")
                self.log(f"Radio backup saved. Protection {protection.value}.")
                self.draw()
                messagebox.showinfo("Backup saved", "The radio backup was saved to the file you chose.", parent=self.root)

            self.start("Reading the radio and creating a backup.", work, done)

        button(body, "Save backup", begin, "primary").pack(side="right", pady=11)
        button(body, "Cancel", dialog.destroy, "quiet").pack(side="right", padx=7, pady=11)

    def restore_dialog(self):
        name = filedialog.askopenfilename(parent=self.root, title="Open a radio backup", filetypes=BACKUP_FILES)
        if not name:
            return
        try:
            backup = read_backup(Path(name))
            if backup.protection == BackupProtection.UNENCRYPTED:
                self.review_backup(backup.unlock(), backup.protection)
                return
        except (MeshError, OSError) as exc:
            self.show_error(exc)
            return
        dialog = window(self.root, "Unlock backup · Mesh Hub", 530, 245)
        body = frame(dialog)
        body.pack(fill="both", expand=True, padx=22, pady=16)
        label(body, "Unlock backup", 21, bold=True).pack(anchor="w")
        password = tk.StringVar()
        credential = "Backup PIN" if backup.protection == BackupProtection.PIN else "Backup passphrase"
        label(body, credential, 10, MUTED).pack(anchor="w", pady=(13, 4))
        field = entry(body, password, show="•")
        field.pack(fill="x")
        field.focus_set()

        def open_file():
            secret = password.get()
            dialog.destroy()
            self.start("Unlocking the backup.", lambda: backup.unlock(secret),
                       lambda data: self.review_backup(data, backup.protection))

        field.bind("<Return>", lambda _event: open_file())
        button(body, "Unlock", open_file, "primary").pack(side="right", pady=13)
        button(body, "Cancel", dialog.destroy, "quiet").pack(side="right", padx=7, pady=13)

    def review_backup(self, backup, protection):
        device = self.snapshot
        if backup.get("protocol") != device.protocol or backup.get("simulated") is not device.simulated:
            self.draw()
            self.show_error(MeshError("Choose a backup for this protocol and radio type. Demo backups open with the demo radio."))
            return
        adapter = self.adapters[device.protocol]
        chosen = {}
        omitted = 0
        for path, value in backup["settings"].items():
            if path not in adapter.settings:
                continue
            if path.startswith("channels."):
                slot = path.split(".")[1]
                if str(backup["settings"].get(f"channels.{slot}.name", "")).casefold() == "admin":
                    omitted += 1
                    continue
                if not path.endswith(".role") and backup["settings"].get(f"channels.{slot}.role") == "DISABLED":
                    continue
            try:
                validate_value(adapter.settings[path], value)
            except MeshError:
                omitted += 1
                continue
            chosen[path] = value
        dialog = window(self.root, "Review backup scope · Mesh Hub", 630, 400)
        body = frame(dialog)
        body.pack(fill="both", expand=True, padx=22, pady=17)
        label(body, "Review backup scope", 21, bold=True).pack(anchor="w")
        source_model = str(backup.get("model", "Unknown model"))[:80].replace("_", " ")
        source_target = str(backup.get("target", "Unknown radio"))[:40]
        label(body, f"Backup from {source_model} {source_target}\nTarget radio {device.model.replace('_', ' ')} {device.target}",
              10, MUTED, wraplength=565).pack(anchor="w", pady=(9, 8))
        if protection == BackupProtection.UNENCRYPTED:
            label(body, "This file was saved unencrypted. Review the source and values before restoring.",
                  9, YELLOW, wraplength=556).pack(anchor="w")
        if omitted:
            label(body, f"{omitted} settings were omitted because they are protected or outside this version’s schema.",
                  9, YELLOW, wraplength=556).pack(anchor="w")
        identity_available = bool(backup["identity"] and device.identity and device.hardware_id and
                                  device.hardware_id == backup.get("hardware_id") and device.model == backup.get("model"))
        restore_key, typed = tk.BooleanVar(), tk.StringVar()
        check(body, "Restore the protected device key pair", restore_key, state="normal" if identity_available else "disabled").pack(anchor="w", pady=(7, 2))
        if identity_available:
            label(body, f"Replacing the current key pair can affect direct messages and administration. To select this action, type {device.target}.",
                  9, YELLOW, wraplength=550).pack(anchor="w")
            entry(body, typed, width=25).pack(anchor="w", pady=4)
        else:
            label(body, "Key restore requires an included key pair, matching reported hardware ID, and keys on the target radio.",
                  9, MUTED, wraplength=550).pack(anchor="w")

        def review():
            if restore_key.get() and typed.get().strip() != device.target:
                self.show_error(MeshError("Type the target node ID to select protected key restoration."), dialog)
                return
            self.choose_profile(Draft("Backup restore", device.protocol, "Backup restore", settings=chosen), select_changes=False)
            self.restore = backup
            self.restore_identity = backup["identity"] if restore_key.get() else {}
            dialog.destroy()
            self.log("A radio backup was opened for review.")
            self.visit("Radio setup")

        button(body, "Choose settings", review, "primary").pack(side="right", pady=12)
        button(body, "Cancel", dialog.destroy, "quiet").pack(side="right", padx=7, pady=12)
        self.draw()

    def activity(self):
        actions = self.heading("Activity", "Review connection attempts, backups, and apply results.")
        self.action(actions, "Export log", self.export_log).pack(side="left")
        card = frame(self.main, CARD, bordered=True)
        card.pack(fill="both", expand=True)
        content = self.logs()
        scrollbar = ttk.Scrollbar(card)
        box = textbox(card, wrap="word", yscrollcommand=scrollbar.set)
        scrollbar.configure(command=box.yview)
        scrollbar.pack(side="right", fill="y")
        box.pack(fill="both", expand=True, padx=11, pady=11)
        box.insert("1.0", content or "No activity yet.")
        box.see("end")
        box.configure(state="disabled")

    def export_log(self):
        name = filedialog.asksaveasfilename(parent=self.root, defaultextension=".log", initialfile="mesh-hub.log",
                                            filetypes=(("Text logs", "*.log"), ("All files", "*.*")))
        if name:
            try:
                Path(name).write_text(self.logs(), encoding="utf-8")
                self.status.set("Activity log exported")
            except OSError as exc:
                self.show_error(exc)
