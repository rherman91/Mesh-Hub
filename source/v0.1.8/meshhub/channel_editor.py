"""Meshtastic channel editing and cleanup previews for a connected radio."""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import ttk

from .domain import MeshError, Settings, validate_value
from .meshtastic_settings import (
    EMPTY_CHANNEL, SCHEMA, active_slots, channel_is_empty, channel_settings, duplicate_channels,
    effective_name, format_value, protected_channel, slot_is_reported,
)
from .storage import encode
from .ui_parts import INPUT, MUTED, YELLOW, button, check, entry, frame, label, treeview, window


class ChannelKeyFields:
    """A masked key field with explicit actions for the common encryption choices."""

    KEEP = "Keep current key"
    PRIVATE = "Enter Base64 key"
    PUBLIC = "Public default"
    INHERIT = "Use primary key"
    NONE = "No encryption"

    def __init__(self, parent, current: str, *, slot: int, choose_key: bool):
        self.current = current
        self.slot = slot
        self.custom = current
        self.mode = tk.StringVar(value="" if choose_key else self.KEEP)
        self.value = tk.StringVar(value=current)
        self.previous = self.mode.get()
        label(parent, "Encryption key", 10, bold=True).pack(anchor="w")
        modes = (self.KEEP, self.PRIVATE, self.PUBLIC, self.NONE) if current or not choose_key else (
            self.PRIVATE, self.PUBLIC, self.NONE,
        )
        if slot:
            modes = (*modes[:-1], self.INHERIT, modes[-1])
        header = frame(parent)
        header.pack(fill="x", pady=(4, 5))
        selector = ttk.Combobox(header, values=modes, textvariable=self.mode, state="readonly", width=28)
        selector.pack(side="left")
        selector.bind("<<ComboboxSelected>>", lambda _event: self.update_key())
        button(header, "Generate private key", self.generate).pack(side="left", padx=6)
        row = frame(parent)
        row.pack(fill="x")
        self.key_field = entry(row, self.value, show="•", readonlybackground=INPUT)
        self.key_field.pack(side="left", fill="x", expand=True)
        self.reveal = button(row, "Show key", self.toggle_key, "quiet")
        self.reveal.pack(side="left", padx=5)
        button(row, "Copy key", self.copy_key, "quiet").pack(side="left")
        self.hint = label(parent, "", 9, MUTED, wraplength=610)
        self.hint.pack(anchor="w", pady=(4, 0))
        self.update_key()

    def update_key(self):
        if self.previous == self.PRIVATE:
            self.custom = self.value.get()
        mode = self.mode.get()
        keys = {self.PRIVATE: self.custom, self.KEEP: self.current, self.PUBLIC: "AQ==",
                self.INHERIT: "", self.NONE: "AA==" if self.slot else ""}
        self.value.set(keys.get(mode, ""))
        self.previous = mode
        self.key_field.configure(state="normal" if mode == self.PRIVATE else "readonly")
        self.key_field.configure(show="•")
        self.reveal.configure(text="Show key")
        if mode in (self.PUBLIC, self.NONE):
            self.hint.configure(text="This choice provides no message privacy.", fg=YELLOW)
        elif mode == self.PRIVATE:
            self.hint.configure(text="Paste the Base64 key from the other radios, or generate one for a new group.", fg=MUTED)
        elif mode == self.KEEP:
            self.hint.configure(text=format_value(f"channels.{self.slot}.psk", self.current), fg=MUTED)
        elif mode == self.INHERIT:
            self.hint.configure(text="This slot uses the primary channel’s encryption key.", fg=MUTED)
        else:
            self.hint.configure(text="Choose a key option to enable this slot.", fg=MUTED)

    def generate(self):
        self.mode.set(self.PRIVATE)
        self.previous = ""
        self.custom = encode(os.urandom(32))
        self.update_key()

    def toggle_key(self):
        hidden = bool(self.key_field.cget("show"))
        self.key_field.configure(show="" if hidden else "•")
        self.reveal.configure(text="Hide key" if hidden else "Show key")

    def copy_key(self):
        value = self.value.get().strip()
        if value:
            self.key_field.clipboard_clear()
            self.key_field.clipboard_append(value)
            self.hint.configure(text="Key copied to the clipboard. Share it privately.", fg=MUTED)

    def selected(self, path) -> str:
        if not self.mode.get():
            raise MeshError("Choose an encryption key option for this slot.")
        value = self.value.get().strip()
        if self.mode.get() == self.PRIVATE and not value:
            raise MeshError("Paste a Base64 key, generate a private key, or choose No encryption.")
        validate_value(SCHEMA[path], value)
        return value


def edit_profile_key(parent, current, path, on_accept, on_error):
    dialog = window(parent, "Set channel key · Mesh Hub", 660, 270)
    body = frame(dialog)
    body.pack(fill="both", expand=True, padx=18, pady=16)
    fields = ChannelKeyFields(body, current, slot=int(path.split(".")[1]), choose_key=False)

    def accept():
        try:
            on_accept(fields.selected(path))
        except MeshError as error:
            on_error(error, dialog)
            return
        dialog.destroy()

    button(body, "Use key", accept, "primary").pack(side="right", pady=(10, 0))
    button(body, "Cancel", dialog.destroy, "quiet").pack(side="right", padx=6, pady=(10, 0))


class ChannelEditor:
    def __init__(self, app, snapshot, edits: Settings, clears: tuple[int, ...], on_stage):
        self.app, self.snapshot, self.on_stage = app, snapshot, on_stage
        self.edits, self.original_edits = dict(edits), dict(edits)
        self.clears, self.original_clears = set(clears), set(clears)
        self.dialog = window(app.root, "Manage channels · Mesh Hub", 850, 595)
        body = frame(self.dialog)
        body.pack(fill="both", expand=True, padx=21, pady=17)
        label(body, "Manage channels", 23, bold=True).pack(anchor="w")
        label(body, "Select slot 0 to edit the primary channel, or a slot from 1 to 7 for an extra channel.",
              10, MUTED, wraplength=770).pack(anchor="w", pady=(5, 10))
        box, self.table = treeview(body, (
            ("role", "Role", 105, False), ("name", "Channel name", 180, True),
            ("key", "Encryption", 135, False), ("status", "Status", 160, True),
        ), height=8)
        self.table.heading("#0", text="Slot", anchor="w")
        self.table.column("#0", width=62, minwidth=50, stretch=False)
        self.table.configure(selectmode="extended")
        box.pack(fill="both", expand=True)
        for i in range(8):
            self.table.insert("", "end", iid=str(i), text=str(i))
        self.table.tag_configure("pending", foreground=YELLOW)
        self.table.bind("<<TreeviewSelect>>", lambda _event: self.update_actions())
        self.table.bind("<Double-1>", self.edit_clicked)
        actions = frame(body)
        actions.pack(fill="x", pady=(9, 0))
        self.edit_action = self.action(actions, "Edit slot", self.edit_slot)
        self.clear_action = self.action(actions, "Clear selected", self.clear_selected)
        self.duplicates_action = self.action(actions, "Clear duplicates", self.clear_duplicates)
        self.extras_action = self.action(actions, "Clear all extras", self.clear_extras)
        self.undo_action = self.action(actions, "Undo clear", self.undo_clear)
        self.note = label(body, "", 9, MUTED, wraplength=770)
        self.note.pack(fill="x", pady=(8, 3))
        footer = frame(body)
        footer.pack(fill="x")
        button(footer, "Cancel", self.dialog.destroy, "quiet").pack(side="right", padx=(5, 0))
        self.stage_button = button(footer, "Stage changes", self.stage, "primary")
        self.stage_button.pack(side="right")
        self.table.selection_set("0")
        self.refresh()

    @staticmethod
    def action(parent, text, fn):
        item = button(parent, text, fn)
        item.pack(side="left", padx=(0, 5))
        return item

    def values(self) -> Settings:
        values = {**self.snapshot.settings, **self.edits}
        for slot in self.clears:
            values.update({f"channels.{slot}.{field}": value for field, value in EMPTY_CHANNEL.items()})
        return values

    def editable(self, slot, values):
        return (self.snapshot.writable and slot not in self.clears and slot_is_reported(self.snapshot, slot)
                and not protected_channel(self.snapshot.settings, slot) and not protected_channel(values, slot))

    def can_clear(self, slot, values):
        return (slot > 0 and self.editable(slot, values)
                and (not channel_is_empty(values, slot, self.snapshot.channel_metadata.get(slot, b""))
                     or not channel_is_empty(self.snapshot.settings, slot)))

    def selection(self):
        return [int(index) for index in self.table.selection()]

    def refresh(self):
        values = self.values()
        duplicates = duplicate_channels(values, self.snapshot)
        names = {}
        for slot in active_slots(values):
            name = effective_name(values, slot).casefold()
            names[name] = names.get(name, 0) + 1
        for slot in range(8):
            if not slot_is_reported(self.snapshot, slot):
                self.table.item(str(slot), values=("—", "—", "—", "Unavailable"))
                continue
            channel = channel_settings(values, slot)
            is_active = channel["role"] in ("PRIMARY", "SECONDARY")
            name = channel["name"] or (f"{effective_name(values, slot)} (auto)" if is_active else "—")
            key = format_value(f"channels.{slot}.psk", channel["psk"]) if is_active or channel["psk"] else "—"
            status = ""
            if slot in self.clears:
                status = "Clear staged"
            elif protected_channel(self.snapshot.settings, slot) or protected_channel(values, slot):
                status = "Protected"
            elif slot in duplicates:
                status = f"Matches slot {duplicates[slot]}"
            elif is_active and names[effective_name(values, slot).casefold()] > 1:
                status = "Name repeated"
            elif channel_is_empty(values, slot, self.snapshot.channel_metadata.get(slot, b"")):
                status = "Empty"
            elif not is_active:
                status = "Stored settings"
            elif any(values.get(f"channels.{slot}.{field}") != self.snapshot.settings.get(f"channels.{slot}.{field}") for field in EMPTY_CHANNEL):
                status = "Edit staged"
            self.table.item(str(slot), values=(str(channel["role"]).title(), name, key, status),
                            tags=("pending",) if slot in self.clears or slot in duplicates else ())
        if self.clears:
            slots = ", ".join(map(str, sorted(self.clears)))
            note = f"Slots {slots} will be disabled and emptied after you confirm the write."
        else:
            note = "Clear actions are staged for preview. Ctrl-click to select more than one slot."
        self.note.configure(text=note)
        self.update_actions()

    def update_actions(self):
        values = self.values()
        selected = self.selection()
        options = (
            (self.edit_action, len(selected) == 1 and self.editable(selected[0], values)),
            (self.clear_action, any(self.can_clear(slot, values) for slot in selected)),
            (self.duplicates_action, any(self.can_clear(slot, values) for slot in duplicate_channels(values, self.snapshot))),
            (self.extras_action, any(self.can_clear(slot, values) for slot in range(1, 8))),
            (self.undo_action, bool(self.clears.intersection(selected))),
            (self.stage_button, self.edits != self.original_edits or self.clears != self.original_clears),
        )
        for widget, enabled in options:
            widget.configure(state="normal" if enabled else "disabled")

    def edit_clicked(self, event):
        row = self.table.identify_row(event.y)
        if row:
            self.table.selection_set(row)
            self.edit_slot()

    def edit_slot(self):
        selection = self.selection()
        values = self.values()
        if len(selection) != 1 or not self.editable(selection[0], values):
            return
        slot = selection[0]
        channel = channel_settings(values, slot)
        enabled = channel["role"] in ("PRIMARY", "SECONDARY")
        dialog = window(self.dialog, f"Edit slot {slot} · Mesh Hub", 680, 435)
        body = frame(dialog)
        body.pack(fill="both", expand=True, padx=20, pady=16)
        role = "Primary" if slot == 0 else "Secondary"
        label(body, f"Slot {slot} · {role}", 21, bold=True).pack(anchor="w")
        label(body, "Channel name", 10, bold=True).pack(anchor="w", pady=(11, 3))
        name = tk.StringVar(value=channel["name"])
        name_field = entry(body, name)
        name_field.pack(fill="x")
        name_field.focus_set()
        hint = "Leave blank to use the modem preset’s name." if slot == 0 else "Use a distinct name for this secondary channel."
        label(body, f"{hint} Up to 11 UTF-8 bytes.", 9, MUTED).pack(anchor="w", pady=(4, 9))
        keys = ChannelKeyFields(body, str(channel["psk"]), slot=slot, choose_key=not enabled)
        mqtt = frame(body)
        mqtt.pack(fill="x", pady=(10, 5))
        up = tk.BooleanVar(value=channel["uplink_enabled"])
        down = tk.BooleanVar(value=channel["downlink_enabled"])
        check(mqtt, "MQTT uplink", up).pack(side="left", padx=(0, 16))
        check(mqtt, "MQTT downlink", down).pack(side="left")

        def accept():
            prefix = f"channels.{slot}."
            new_name = name.get()
            if new_name == "Default":
                new_name = ""
            try:
                if slot > 0 and not enabled and not new_name.strip():
                    raise MeshError("Name the new secondary channel before staging it.")
                if new_name.casefold() == "admin":
                    raise MeshError("The name admin is reserved for legacy administration.")
                validate_value(SCHEMA[prefix + "name"], new_name)
                psk = keys.selected(prefix + "psk")
            except MeshError as error:
                self.app.show_error(error, dialog)
                return
            updated = {"role": role.upper(), "name": new_name, "psk": psk,
                       "uplink_enabled": up.get(), "downlink_enabled": down.get()}
            for field, value in updated.items():
                path = prefix + field
                baseline = self.snapshot.settings.get(path)
                if self.app.adapter.same_value(path, baseline, value):
                    if field != "psk" or slot == 0 or self.snapshot.settings.get(prefix + "role") != "DISABLED":
                        self.edits.pop(path, None)
                        continue
                self.edits[path] = value
            dialog.destroy()
            self.refresh()

        button(body, "Stage slot", accept, "primary").pack(side="right", pady=(8, 0))
        button(body, "Cancel", dialog.destroy, "quiet").pack(side="right", padx=7, pady=(8, 0))

    def clear_selected(self):
        self.mark_for_clear(self.selection())

    def clear_duplicates(self):
        self.mark_for_clear(duplicate_channels(self.values(), self.snapshot))

    def clear_extras(self):
        self.mark_for_clear(range(1, 8))

    def mark_for_clear(self, slots):
        values = self.values()
        self.clears.update(slot for slot in slots if self.can_clear(slot, values))
        self.refresh()

    def undo_clear(self):
        self.clears.difference_update(self.selection())
        self.refresh()

    def stage(self):
        clears = tuple(sorted(self.clears))
        edits = {path: value for path, value in self.edits.items()
                 if not path.startswith("channels.") or int(path.split(".")[1]) not in self.clears}
        self.dialog.destroy()
        self.on_stage(edits, clears)
