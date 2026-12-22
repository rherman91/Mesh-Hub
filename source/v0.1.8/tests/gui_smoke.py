"""Exercise the desktop workflows against the included demo radio."""

import tempfile
import time
import tkinter as tk
from base64 import b64encode
from dataclasses import replace
from pathlib import Path
from tkinter import ttk
from unittest.mock import patch

from meshhub.app import App
from meshhub.domain import Endpoint, UsbTiming, read_json
from meshhub.meshtastic_adapter import USB, demo_snapshot, finish_plan
from meshhub.meshtastic_settings import profile_empty_slots
from meshhub.ui_parts import theme


def walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from walk(child)


def widget(parent, klass, text=None):
    for item in walk(parent):
        if isinstance(item, klass) and (text is None or item.cget("text") == text):
            return item
    raise AssertionError(f"Control missing: {klass.__name__} {text}")


def press(parent, text):
    item = widget(parent, tk.Button, text)
    assert str(item.cget("state")) != "disabled", text
    item.invoke()
    parent.update()


def dialog(root):
    win = root.grab_current()
    assert isinstance(win, tk.Toplevel)
    return win


def fill(field, text):
    field.delete(0, "end")
    field.insert(0, text)


def wait(root, condition):
    deadline = time.monotonic() + 12
    while not condition():
        assert time.monotonic() < deadline, "Timed out in desktop workflow"
        root.update()
        time.sleep(0.03)
    root.update()


def apply_preview(root, app):
    preview = dialog(root)
    with patch("meshhub.app.messagebox.askyesno", return_value=False) as confirm:
        press(preview, "Apply and verify")
        assert confirm.call_args.kwargs["default"] == "no"
    assert not app.busy and dialog(root) is preview
    with patch("meshhub.app.messagebox.askyesno", return_value=True), patch("meshhub.app.messagebox.showinfo"):
        press(preview, "Apply and verify")
        wait(root, lambda: app.last_result is not None and not app.busy)
    assert app.last_result.status == "Verified"


def save_backup_from_ui(root, app, path, protection, secret="", *, include_identity=False):
    press(root, "Create backup")
    create = dialog(root)
    mode = widget(create, ttk.Combobox)
    mode.set(protection)
    mode.event_generate("<<ComboboxSelected>>")
    create.update()
    fields = [item for item in walk(create) if isinstance(item, tk.Entry)
              and item is not mode and item.winfo_ismapped()]
    assert len(fields) == (0 if protection == "Unencrypted" else 2)
    for field in fields:
        fill(field, secret)
    if include_identity:
        widget(create, tk.Checkbutton, "Include the protected device key pair").invoke()
    with patch("meshhub.app.filedialog.asksaveasfilename", return_value=str(path)), patch("meshhub.app.messagebox.showinfo"):
        press(create, "Save backup")
        wait(root, lambda: not app.busy)
    assert path.exists()


def open_backup_from_ui(root, app, path, credential_label=None, secret=""):
    with patch("meshhub.app.filedialog.askopenfilename", return_value=str(path)):
        press(root, "Open backup")
    if credential_label:
        unlock = dialog(root)
        widget(unlock, tk.Label, credential_label)
        fill(widget(unlock, tk.Entry), secret)
        press(unlock, "Unlock")
        wait(root, lambda: not app.busy)
    scope = dialog(root)
    widget(scope, tk.Label, "Review backup scope")
    return scope


def exercise_clone(root, app):
    credentials = {"mqtt.username": "test-user", "mqtt.password": "test-password"}
    app.snapshot.settings.update(credentials)
    app.adapter.demo.settings.update(credentials)
    press(root, "Save clone profile")
    editor = dialog(root)
    fill(widget(editor, tk.Entry), "Prepared radio")
    press(editor, "Save as new profile")
    source = app.current
    assert source.name == "Prepared radio"
    assert source.settings["lora.hop_limit"] == 5
    assert source.settings["channels.1.role"] == "DISABLED"
    assert "mqtt.password" not in source.settings
    assert app.clone_mode

    press(root, "Save clone profile")
    editor = dialog(root)
    fill(widget(editor, tk.Entry), "Prepared radio with credentials")
    press(editor, "MQTT")
    for label_text, value in zip(("Broker username", "Broker password"), credentials.values()):
        row = widget(editor, tk.Label, label_text).master.master
        field = widget(row, tk.Entry)
        assert field.get() == value and field.cget("show")
        widget(row, tk.Checkbutton, "Include").invoke()
    press(editor, "Save as new profile")
    source = app.current
    assert all(source.settings[path] == value for path, value in credentials.items())

    for index in (2, 3):
        press(root, "Next radio")
        target = demo_snapshot()
        target.target = f"!0000de0{index}"
        target.hardware_id = f"demo-target-{index}"
        target.settings["lora.region"] = "EU_868"
        app.adapter.demo = target
        press(root, "Start demo")
        wait(root, lambda: app.snapshot is not None and not app.busy)
        assert app.snapshot.target == target.target
        assert app.current.id == source.id
        assert app.selected == app.usable_selection()
        assert "mqtt.root" in app.selected
        press(root, "Preview changes  →")
        apply_preview(root, app)
        assert app.snapshot.settings["lora.region"] == source.settings["lora.region"]
        assert app.snapshot.settings["lora.hop_limit"] == 5
        assert app.snapshot.identity == target.identity
        assert all(app.snapshot.settings[path] == value for path, value in credentials.items())
    assert app.library.items[source.id].settings == source.settings


def exercise_empty_profile(root, app):
    app.visit("Profiles")
    press(root, "+ New profile")
    editor = dialog(root)
    fill(widget(editor, tk.Entry), "Empty extras")
    for slot in range(4, 8):
        press(editor, str(slot))
        press(editor, "Mark slot empty")
        widget(editor, tk.Button, "Remove empty-slot action")
    press(editor, "Save as new profile")
    saved = next(profile for profile in app.library.items.values() if profile.name == "Empty extras")
    assert profile_empty_slots(saved.settings) == {4, 5, 6, 7}


def exercise_usb_timing(root, app):
    before = replace(demo_snapshot(), transport=USB, model="T_DECK", simulated=False)
    app.endpoint, app.snapshot, app.last_result = Endpoint(USB, "COM11"), before, None
    app.visit("Radio setup")
    secret = "test-local-password"
    plan = app.adapter.preview(before, {"lora.hop_limit": 5, "mqtt.password": secret}, False)
    after = replace(before, settings={**before.settings, **plan.desired_settings})
    expected = finish_plan(plan, after, endpoint=Endpoint(USB, "COM18"))
    app.open_preview(plan)
    preview = dialog(root)
    widget(preview, tk.Label, "After USB reconnect (seconds)")
    widget(preview, tk.Label, "Between setting writes (seconds)")
    reconnect, spacing = [child for child in walk(preview) if isinstance(child, tk.Entry)]
    assert (reconnect.get(), spacing.get()) == ("12", "0")
    fill(reconnect, "61")
    with patch("meshhub.app.messagebox.showerror") as error:
        press(preview, "Apply and verify")
        assert "0 to 60" in error.call_args.args[1]
    fill(reconnect, "18")
    fill(spacing, "2")
    with patch.object(app.adapter, "apply", return_value=expected) as apply:
        apply_preview(root, app)
        assert apply.call_args.kwargs["usb_timing"] == UsbTiming(18, 2)
    assert app.endpoint.address == "COM18"
    assert app.usb_timings["T_DECK"] == UsbTiming(18, 2)
    press(root, "View verification")
    verification = dialog(root)
    table = widget(verification, ttk.Treeview)
    values = {table.item(row, "text"): tuple(table.item(row, "values")) for row in table.get_children()}
    assert values["Hop limit"] == ("5", "5", "Matches read")
    assert values["Broker password"] == ("Set (hidden)", "Set (hidden)", "Matches read")
    press(verification, "Close")
    assert "Approved checks. Hop limit, Broker password" in app.logs()
    assert "Matched in the read. Hop limit, Broker password" in app.logs()
    assert secret not in app.logs()


def exercise_channels(root, app):
    press(root, "Manage channels")
    manager = dialog(root)
    table = widget(manager, ttk.Treeview)
    table.selection_set("1")
    manager.update()
    press(manager, "Edit slot")
    editor = dialog(root)
    fill(widget(editor, tk.Entry), "Camp")
    press(editor, "Generate private key")
    press(editor, "Stage slot")
    assert table.item("1", "values")[:2] == ("Secondary", "Camp")
    assert app.snapshot.settings["channels.1.role"] == "DISABLED"
    press(manager, "Stage changes")
    press(root, "Preview changes  →")
    apply_preview(root, app)
    key = app.snapshot.settings["channels.1.psk"]
    assert app.snapshot.settings["channels.1.name"] == "Camp" and len(key) == 44
    primary = app.snapshot.settings["channels.0.psk"]

    press(root, "Manage channels")
    manager = dialog(root)
    table = widget(manager, ttk.Treeview)
    table.selection_set("1")
    manager.update()
    press(manager, "Edit slot")
    editor = dialog(root)
    key_mode = widget(editor, ttk.Combobox)
    key_mode.set("Enter Base64 key")
    key_mode.event_generate("<<ComboboxSelected>>")
    editor.update()
    key_fields = [item for item in walk(editor) if isinstance(item, tk.Entry)
                  and item is not key_mode and item.cget("show") == "•"]
    key = b64encode(b"updated test key" * 2).decode()
    fill(key_fields[0], key)
    press(editor, "Stage slot")
    press(manager, "Stage changes")
    press(root, "Preview changes  →")
    preview_table = widget(dialog(root), ttk.Treeview)
    rows = [preview_table.item(row, "values") for row in preview_table.get_children()]
    assert any(row[1] == "New key (hidden)" for row in rows if row)
    apply_preview(root, app)
    assert app.snapshot.settings["channels.1.psk"] == key

    if app.snapshot.simulated:
        app.adapter.demo.settings.update({
            f"channels.2.{part}": app.snapshot.settings[f"channels.1.{part}"]
            for part in ("role", "name", "psk", "uplink_enabled", "downlink_enabled")
        })
        app.snapshot = app.adapter.read(app.endpoint)
        app.draw()
        press(root, "Manage channels")
        manager = dialog(root)
        table = widget(manager, ttk.Treeview)
        assert table.item("2", "values")[-1] == "Matches slot 1"
        press(manager, "Clear duplicates")
        assert table.item("2", "values")[-1] == "Clear staged"
        press(manager, "Stage changes")
        assert app.clear_channels == (2,)
        press(root, "Preview changes  →")
        apply_preview(root, app)
        assert app.snapshot.settings["channels.2.psk"] == ""
        assert app.snapshot.settings["channels.1.psk"] == key

    press(root, "Manage channels")
    manager = dialog(root)
    table = widget(manager, ttk.Treeview)
    table.selection_set("1")
    manager.update()
    press(manager, "Clear selected")
    assert table.item("1", "values")[-1] == "Clear staged"
    press(manager, "Undo clear")
    assert table.item("1", "values")[1] == "Camp"
    press(manager, "Clear all extras")
    press(manager, "Stage changes")
    press(root, "Preview changes  →")
    apply_preview(root, app)
    assert app.snapshot.settings["channels.0.psk"] == primary
    assert app.snapshot.settings["channels.1.role"] == "DISABLED"
    assert app.snapshot.settings["channels.1.name"] == ""
    assert app.snapshot.settings["channels.1.psk"] == ""


def main(folder, serial_address=None):
    root = tk.Tk()
    root.geometry("1190x815")
    theme(root)
    root.update()
    app = App(root, folder)
    root.update()
    try:
        press(root, "+ New profile")
        editor = dialog(root)
        fill(widget(editor, tk.Entry), "Demo family")
        press(editor, "Radio & region")
        setting = widget(editor, tk.Label, "Hop limit").master.master
        fill(widget(setting, tk.Entry), "4")
        press(editor, "Save as new profile")
        assert len(app.library.items) == 1

        exported = folder / "shared.meshprofile"
        press(root, "Open  →")
        details = dialog(root)
        press(details, "Export")
        share = dialog(root)
        with patch("meshhub.app.filedialog.asksaveasfilename", return_value=str(exported)):
            press(share, "Save export")
        assert read_json(exported)["settings"] == {"lora.hop_limit": 4}
        details.destroy()
        original = exported.read_bytes()
        with patch("meshhub.app.filedialog.askopenfilename", return_value=str(exported)):
            press(root, "Import")
        editor = dialog(root)
        press(editor, "Save as new profile")
        assert len(app.library.items) == 2 and exported.read_bytes() == original

        press(root, "Open  →")
        press(dialog(root), "Use on a radio")
        if serial_address is None:
            press(root, "Demo radio")
            press(root, "Start demo")
        else:
            app.address.set(serial_address)
            press(root, "Read radio")
        wait(root, lambda: app.snapshot is not None and not app.busy)
        chooser = widget(root, ttk.Combobox)
        chooser.current(1)
        chooser.event_generate("<<ComboboxSelected>>")
        root.update()
        screen = app.selection_table
        assert screen.exists("lora.hop_limit")
        assert app.selected == {"lora.hop_limit"}
        x, y, width, height = screen.bbox("lora.hop_limit", "desired")
        click = {"x": x + width // 2, "y": y + height // 2}
        screen.event_generate("<ButtonPress-1>", **click)
        screen.event_generate("<ButtonRelease-1>", **click)
        assert not app.selected
        screen.event_generate("<ButtonPress-1>", **click)
        screen.event_generate("<ButtonRelease-1>", **click)
        assert app.selected == {"lora.hop_limit"}
        press(root, "Preview changes  →")
        apply_preview(root, app)
        assert app.snapshot.settings["lora.hop_limit"] == 4

        press(root, "Preview changes  →")
        preview = dialog(root)
        assert str(widget(preview, tk.Button, "Apply and verify").cget("state")) == "disabled"
        widget(preview, tk.Label, "The supported profile values already match this radio. Use Edit settings to make a change.")
        press(preview, "Edit settings")
        editor = dialog(root)
        press(editor, "Radio & region")
        setting = widget(editor, tk.Label, "Hop limit").master.master
        field = widget(setting, tk.Entry)
        assert field.get() == "4"
        fill(field, "5")
        press(editor, "Stage settings")
        assert app.selected == {"lora.hop_limit"}
        assert all(p.settings["lora.hop_limit"] == 4 for p in app.library.items.values())
        press(root, "Preview changes  →")
        apply_preview(root, app)
        assert app.snapshot.settings["lora.hop_limit"] == 5
        exercise_channels(root, app)

        app.visit("Backups")
        backup = folder / "radio.meshbackup"
        save_backup_from_ui(root, app, backup, "Passphrase", "demo backup passphrase", include_identity=True)
        pin_path = folder / "pin.meshbackup"
        save_backup_from_ui(root, app, pin_path, "Four-digit PIN", "0123")
        plain_path = folder / "plain.meshbackup"
        save_backup_from_ui(root, app, plain_path, "Unencrypted")
        open_backup_from_ui(root, app, plain_path).destroy()
        open_backup_from_ui(root, app, pin_path, "Backup PIN", "0123").destroy()

        # Model a setting change made after the backup, then restore its value
        # through the same selection and confirmation screens used for profiles.
        baseline = app.adapter.preview(app.snapshot, {"lora.hop_limit": 6}, False)
        app.snapshot = app.adapter.apply(app.endpoint, baseline, lambda _message: None).snapshot
        app.draw()

        scope = open_backup_from_ui(root, app, backup, "Backup passphrase", "demo backup passphrase")
        protected = widget(scope, tk.Checkbutton, "Restore the protected device key pair")
        assert str(protected.cget("state")) == "normal"
        press(scope, "Choose settings")
        assert app.restore and not app.restore_identity
        assert not app.selected
        app.toggle_row("lora.hop_limit")
        press(root, "Preview changes  →")
        apply_preview(root, app)
        assert app.snapshot.settings["lora.hop_limit"] == 5
        if app.snapshot.simulated:
            exercise_clone(root, app)
        exercise_empty_profile(root, app)
        exercise_usb_timing(root, app)
        app.visit("Activity")
        assert "Apply result. Verified." in app.logs()
        print("Desktop workflow passed: profiles, channels, cloning, USB timing, verification, backup and restore.")
    finally:
        root.destroy()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        main(Path(temp))
