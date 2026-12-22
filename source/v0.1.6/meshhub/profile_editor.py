"""Editable profile copies with explicit per-setting inclusion."""

from __future__ import annotations

from dataclasses import replace
import tkinter as tk
from tkinter import ttk

from .channel_editor import edit_profile_key
from .domain import Draft, MeshError, clean_text, validate_value
from .meshtastic_settings import empty_slot_settings
from .ui_parts import (
    ACCENT, ACCENT_DARK, BG, CARD, MUTED, Scroll, badge, button, check, entry, frame, hairline,
    label, textbox, window,
)

PURPOSES = ("Group network", "Device setup", "Protocol setup")


def control(parent, setting, var):
    if setting.kind == "enum":
        return ttk.Combobox(parent, values=setting.choices, textvariable=var, state="readonly", width=25)
    if setting.kind == "bool":
        return ttk.Combobox(parent, values=("On", "Off"), textvariable=var, state="readonly", width=25)
    return entry(parent, var, width=29, show="•" if setting.secret else "")


class ProfileEditor:
    def __init__(self, app, draft: Draft, mode: str, *, snapshot=None, on_stage=None, use_for_cloning=False,
                 optional_values=None):
        self.app, self.draft = app, draft
        self.adapter = app.adapters[draft.protocol]
        self.on_stage = on_stage
        self.use_for_cloning = use_for_cloning
        self.spec = dict(self.adapter.settings)
        baseline = optional_values or {}
        if snapshot is not None:
            baseline = snapshot.settings
            self.spec = self.editable_settings(snapshot)
        self.categories = self.adapter.categories
        self.has_slots = any(path.startswith("channels.0.") for path in self.spec)
        self.dialog = window(app.root, "Profile editor · Mesh Hub", 870, 720, self.cancel)
        self.slot = 0
        self.section = self.categories[0]
        bg = frame(self.dialog)
        bg.pack(fill="both", expand=True, padx=24, pady=19)
        heading = frame(bg)
        heading.pack(fill="x")
        label(heading, mode, 23, bold=True).pack(side="left")
        badge(heading, app.adapters[draft.protocol].name).pack(side="right", pady=6)

        detail = frame(bg)
        detail.pack(fill="x", pady=(13, 8))
        detail.columnconfigure(0, weight=3)
        detail.columnconfigure(1, weight=1)
        self.name = tk.StringVar(value=draft.name)
        self.purpose = tk.StringVar(value=draft.purpose)
        label(detail, "Profile name", 9, MUTED, True).grid(row=0, column=0, sticky="w")
        label(detail, "Purpose (library label)", 9, MUTED, True).grid(row=0, column=1, sticky="w")
        self.name_field = entry(detail, self.name)
        self.name_field.grid(row=1, column=0, sticky="ew", padx=(0, 10), pady=4)
        ttk.Combobox(detail, textvariable=self.purpose, values=PURPOSES, state="readonly", width=20).grid(
            row=1, column=1, sticky="ew", pady=4)
        label(bg, "Notes", 9, MUTED, True).pack(anchor="w")
        self.notes = textbox(bg, height=2, wrap="word")
        self.notes.pack(fill="x", pady=(4, 10))
        self.notes.insert("1.0", draft.notes)
        self.tabs = frame(bg)
        self.tabs.pack(fill="x")
        self.body = frame(bg, CARD, bordered=True)
        self.body.pack(fill="both", expand=True, pady=(7, 0))
        footer = frame(bg)
        footer.pack(side="bottom", fill="x", pady=(12, 0))
        self.count = label(footer, "", 9, MUTED)
        self.count.pack(side="left", fill="x", expand=True)
        button(footer, "Cancel", self.cancel, "quiet").pack(side="right")
        button(footer, "Stage settings" if on_stage else "Save as new profile", self.save, "primary").pack(side="right", padx=(0, 8))
        self.include = {}
        self.values = {}
        for path, spec in self.spec.items():
            fallback = baseline.get(path, spec.default)
            initial = draft.settings.get(path, fallback)
            included = path in draft.settings
            if spec.kind == "enum" and initial not in spec.choices:
                initial = fallback if fallback in spec.choices else spec.choices[0]
                included = False
            self.include[path] = tk.BooleanVar(value=included)
            if spec.kind == "bool":
                initial = "On" if initial else "Off"
            self.values[path] = tk.StringVar(value=str(initial))
            self.values[path].trace_add("write", lambda *_args, key=path: self.include_edit(key))
            self.include[path].trace_add("write", lambda *_args: self.status())
        self.render()
        self.name_field.focus_set()
        self.name_field.select_range(0, "end")

    def status(self):
        total = sum(flag.get() for flag in self.include.values())
        scope = "selected" if self.on_stage else "in this profile"
        self.count.configure(text=f"{total} setting{'s' if total != 1 else ''} {scope}")

    @staticmethod
    def protected_channel(path, baseline):
        if not path.startswith("channels."):
            return False
        slot = path.split(".")[1]
        return baseline.get(f"channels.{slot}.name", "").casefold() == "admin"

    def editable_settings(self, snapshot):
        editable = {}
        for path, spec in self.spec.items():
            if path not in snapshot.supported or self.protected_channel(path, snapshot.settings):
                continue
            if path in snapshot.choices:
                advertised = snapshot.choices[path]
                current = snapshot.settings.get(path)
                choices = tuple(value for value in spec.choices if value in advertised or value == current)
                if not choices:
                    continue
                spec = replace(spec, choices=choices)
            editable[path] = spec
        return editable

    def include_edit(self, path):
        self.include[path].set(True)

    def tab(self, section, slot=0):
        self.section, self.slot = section, slot
        self.render()

    def slot_marked_empty(self, slot):
        values = empty_slot_settings(slot)
        return all(self.include[path].get() and self.values[path].get() == self.field_text(value)
                   for path, value in values.items())

    @staticmethod
    def field_text(value):
        return ("On" if value else "Off") if type(value) is bool else str(value)

    def mark_slot_empty(self):
        remove = self.slot_marked_empty(self.slot)
        for path, value in empty_slot_settings(self.slot).items():
            if not remove:
                self.values[path].set(self.field_text(value))
            self.include[path].set(not remove)
        self.render()

    def render(self):
        for parent in (self.tabs, self.body):
            for widget in parent.winfo_children():
                widget.destroy()
        for category in self.categories:
            button(self.tabs, category, lambda item=category: self.tab(item),
                   "selected" if category == self.section else "quiet").pack(side="left", padx=(0, 4))
        if self.has_slots and self.section == self.categories[0]:
            slots = frame(self.body, CARD)
            slots.pack(fill="x", padx=12, pady=(9, 1))
            for index in range(8):
                button(slots, "0 · Primary" if index == 0 else str(index),
                       lambda i=index: self.tab(self.categories[0], i),
                       "selected" if index == self.slot else "quiet").pack(side="left", padx=(0, 4))
            if self.slot and all(path in self.spec for path in empty_slot_settings(self.slot)):
                text = "Remove empty-slot action" if self.slot_marked_empty(self.slot) else "Mark slot empty"
                button(slots, text, self.mark_slot_empty).pack(side="right")
        instruction = (
            "Edit a value to include it. Staged settings can be reviewed before writing to the radio."
            if self.on_stage else "Editing a value checks Include. Clear Include to omit a setting."
        )
        if self.has_slots and self.section == self.categories[0]:
            instruction = (
                "Choose a slot above. Use slot 0 for the primary or 1–7 for a secondary. "
                "Set the role and name, then use Set key to choose encryption."
            )
            if self.slot and all(path in self.spec for path in empty_slot_settings(self.slot)) and self.slot_marked_empty(self.slot):
                instruction = f"This profile will empty slot {self.slot} when it is selected and applied."
        elif self.use_for_cloning and self.section == "MQTT":
            instruction = ("Broker credentials start unchecked. Check Include beside each credential you want to copy. "
                           "Mesh Hub profiles store included credentials in readable form.")
        label(self.body, instruction, 9, MUTED,
              padx=13, pady=6, wraplength=745).pack(fill="x")
        scroll = Scroll(self.body, CARD)
        scroll.container.pack(fill="both", expand=True, padx=(12, 4), pady=(0, 6))
        scroll.inner.bind("<MouseWheel>", scroll.wheel)
        for path, spec in self.spec.items():
            if spec.category != self.section or (
                self.has_slots and self.section == self.categories[0] and not path.startswith(f"channels.{self.slot}.")
            ):
                continue
            row = frame(scroll.inner, CARD)
            row.pack(fill="x")
            row.bind("<MouseWheel>", scroll.wheel)
            title = frame(row, CARD)
            title.pack(side="left", fill="x", expand=True, padx=(0, 6), pady=6)
            lab = label(title, spec.label, 10, bold=True)
            lab.pack(anchor="w")
            lab.bind("<MouseWheel>", scroll.wheel)
            if spec.hint:
                hint = label(title, spec.hint, 8, MUTED, wraplength=320)
                hint.pack(anchor="w")
                hint.bind("<MouseWheel>", scroll.wheel)
            check(row, "Include", self.include[path]).pack(side="right", padx=(8, 4))
            item = control(row, spec, self.values[path])
            item.pack(side="right", pady=4)
            if spec.kind == "psk":
                tools = frame(row, CARD)
                tools.pack(side="right", padx=(0, 4))
                button(tools, "Set key…", lambda p=path: self.edit_key(p), "quiet").pack(side="left")
            hairline(scroll.inner)
        self.status()

    def edit_key(self, path):
        edit_profile_key(self.dialog, self.values[path].get(), path, self.values[path].set, self.app.show_error)

    def cancel(self):
        self.dialog.destroy()

    def save(self):
        try:
            self.draft.name = clean_text(self.name.get(), "Profile name", 100, True)
            self.draft.purpose = clean_text(self.purpose.get(), "Purpose", 60, True)
            self.draft.notes = clean_text(self.notes.get("1.0", "end-1c"), "Notes", 3000)
            selected = {}
            for path, flag in self.include.items():
                if not flag.get():
                    continue
                spec = self.spec[path]
                value = self.values[path].get()
                if spec.kind == "int":
                    try:
                        value = int(value.strip())
                    except ValueError as exc:
                        raise MeshError(f"Enter a whole number for {spec.label}.") from exc
                elif spec.kind == "bool":
                    value = value == "On"
                validate_value(spec, value)
                selected[path] = value
            if not selected:
                raise MeshError("Change a value or check Include for at least one setting.")
            self.draft.settings = selected
            if self.on_stage:
                self.on_stage(self.draft)
            else:
                self.app.save_profile(self.draft, use_for_cloning=self.use_for_cloning)
        except (MeshError, OSError) as exc:
            self.app.show_error(exc, self.dialog)
            return
        self.dialog.destroy()
