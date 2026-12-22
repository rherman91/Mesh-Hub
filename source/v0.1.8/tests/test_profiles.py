import json
from dataclasses import replace

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from meshhub.domain import Draft, Endpoint, MeshError, load_profile, parse_json, read_json
from meshhub.meshtastic_adapter import BLE, DEMO, MeshtasticAdapter, demo_snapshot, finish_plan, starter_profiles
from meshhub.meshtastic_settings import channel_is_empty, duplicate_channels, empty_slot_settings, same_value
from meshhub.storage import BackupProtection, Library, atomic_json, encode, open_backup, read_backup, save_backup, share_profile


def test_import_as_copy_and_atomic_library(tmp_path):
    adapter = MeshtasticAdapter()
    adapters = {adapter.protocol: adapter}
    source = Draft("Family", settings={"lora.hop_limit": 4})
    incoming = tmp_path / "shared.meshprofile"
    atomic_json(incoming, source.json())
    original = incoming.read_bytes()
    imported, _ = load_profile(read_json(incoming), adapters)
    copies = [imported.fork("My family"), imported.fork("Sister radio")]
    copies[0].settings["lora.hop_limit"] = 5
    library = Library(tmp_path, adapters)
    library.add(source)
    for profile in copies:
        library.add(profile)
    with pytest.raises(MeshError, match="new profile"):
        library.add(copies[0])
    restored = Library(tmp_path, adapters)
    assert restored.items[source.id].settings["lora.hop_limit"] == 4
    assert restored.items[copies[0].id].settings["lora.hop_limit"] == 5
    assert len(restored.items) == 3 and incoming.read_bytes() == original


def test_profile_import_drops_protected_fields_and_future_extensions():
    adapter = MeshtasticAdapter()
    src = Draft("Shared", settings={"lora.hop_limit": 3, "identity.private_key": "abc", "device.serial_enabled": False})
    src.extensions["security"] = {"private_key": "abc"}
    copy, omissions = load_profile(src.json(), {adapter.protocol: adapter})
    assert copy.settings == {"lora.hop_limit": 3}
    assert set(omissions) == {"identity.private_key", "device.serial_enabled"}
    assert not copy.extensions


@pytest.mark.parametrize("raw", [b'{"x":1,"x":2}', b'{"x":Infinity}', b'[]'])
def test_malformed_json_is_rejected(raw):
    with pytest.raises(MeshError):
        parse_json(raw)


def test_export_omits_secrets_by_default():
    adapter = MeshtasticAdapter()
    profile = Draft("A", settings={"channels.0.psk": "AQ==", "channels.0.name": "Family",
                                   "mqtt.password": "sensitive", "mqtt.username": "member"})
    exported = share_profile(profile, adapter, False, False)
    assert exported["settings"] == {"channels.0.name": "Family"}
    assert set(share_profile(profile, adapter, True, False)["settings"]) == {"channels.0.name", "channels.0.psk"}
    assert share_profile(profile, adapter, True, True)["settings"] == profile.settings


def test_longfast_cleanup_handles_effective_name():
    adapter = MeshtasticAdapter()
    snap = demo_snapshot()
    snap.settings.update({"channels.1.role": "SECONDARY", "channels.1.name": "LongFast", "channels.1.psk": "AQ=="})
    plan = adapter.preview(snap, {}, True)
    assert not plan.errors
    assert [(c.path, c.after) for c in plan.changes] == [("channels.1.role", "DISABLED")]


def test_cleanup_adds_an_empty_slot_without_overwriting_dormant_settings():
    adapter = MeshtasticAdapter()
    snap = demo_snapshot()
    snap.settings.update({"channels.0.name": "Family", "channels.1.name": "Dormant"})
    plan = adapter.preview(snap, {}, True)
    assert not plan.errors
    assert {c.path: c.after for c in plan.changes} == {
        "channels.2.role": "SECONDARY", "channels.2.name": "LongFast", "channels.2.psk": "AQ=="
    }


def test_cleanup_checks_when_all_slots_are_in_use():
    adapter = MeshtasticAdapter()
    snap = demo_snapshot()
    for idx in range(8):
        snap.settings[f"channels.{idx}.name"] = f"Group{idx}"
        if idx:
            snap.settings[f"channels.{idx}.role"] = "SECONDARY"
    assert adapter.preview(snap, {}, True).errors


def test_channel_activation_requires_explicit_key_and_protects_admin_slot():
    adapter = MeshtasticAdapter()
    snap = demo_snapshot()
    snap.settings.update({"channels.2.role": "SECONDARY", "channels.2.name": "admin"})
    new_slot = adapter.preview(snap, {"channels.1.role": "SECONDARY", "channels.1.name": "Family"}, False)
    protected = adapter.preview(snap, {"channels.2.role": "DISABLED"}, False)
    assert any("Explicitly select its key" in err for err in new_slot.errors)
    assert any("protected" in err for err in protected.errors)


def test_capabilities_and_mqtt_dependency():
    adapter = MeshtasticAdapter()
    snap = replace(demo_snapshot(), transport=BLE, native_mqtt=False)
    plan = adapter.preview(snap, {"mqtt.enabled": True, "device.role": "CLIENT_MUTE"}, False)
    assert any("USB or local TCP" in err for err in plan.errors)
    assert any("companion-app proxy" in err for err in plan.errors)
    snap.supported = snap.supported - {"power.on_battery_shutdown_after_secs"}
    missing = adapter.preview(snap, {"power.on_battery_shutdown_after_secs": 30}, False)
    assert any("unavailable" in err for err in missing.errors)


def test_demo_selective_apply_and_stale_plan_rejection():
    adapter = MeshtasticAdapter()
    endpoint = Endpoint(DEMO)
    source = Draft("Fixture", settings={"lora.hop_limit": 4, "lora.region": "EU_868"})
    before = adapter.read(endpoint)
    plan = adapter.preview(before, {"lora.hop_limit": source.settings["lora.hop_limit"]}, False)
    result = adapter.apply(endpoint, plan, lambda _: None)
    assert result.status == "Verified"
    assert result.snapshot.settings["lora.hop_limit"] == 4
    assert result.snapshot.settings["lora.region"] == before.settings["lora.region"]
    assert result.snapshot.identity == before.identity
    assert source.settings["lora.region"] == "EU_868"
    with pytest.raises(MeshError, match="changed"):
        adapter.apply(endpoint, plan, lambda _: None)


def test_readback_reports_changes_to_protected_keys():
    adapter = MeshtasticAdapter()
    before = demo_snapshot()
    after = replace(before, identity={})
    plan = adapter.preview(before, {}, False)
    assert "Protected device key pair" in finish_plan(plan, after).mismatches


def test_passphrase_encryption_and_opt_in_identity(tmp_path):
    path = tmp_path / "radio.meshbackup"
    snapshot = demo_snapshot()
    password = "my backup passphrase"
    save_backup(path, snapshot, password, False)
    assert not open_backup(path, password)["identity"]
    save_backup(path, snapshot, password, True)
    assert read_backup(path).envelope["version"] == 1
    assert read_backup(path).protection == BackupProtection.PASSPHRASE
    assert snapshot.identity["private_key"] not in path.read_text()
    assert open_backup(path, password)["identity"] == snapshot.identity
    with pytest.raises(MeshError, match="incorrect"):
        open_backup(path, "wrong passphrase")
    data = json.loads(path.read_text())
    data["nonce"] = encode(b"0" * 12)
    atomic_json(path, data)
    with pytest.raises(MeshError, match="damaged"):
        open_backup(path, password)


def test_pin_backup_keeps_leading_zero_and_rejects_wrong_pin(tmp_path):
    path = tmp_path / "radio.meshbackup"
    snapshot = demo_snapshot()
    snapshot.settings["mqtt.password"] = "mesh secret"
    with pytest.raises(MeshError, match="exactly four digits"):
        save_backup(path, snapshot, "123", False, protection=BackupProtection.PIN)
    save_backup(path, snapshot, "0123", False, protection=BackupProtection.PIN)
    backup = read_backup(path)
    assert backup.protection == BackupProtection.PIN
    assert "mesh secret" not in path.read_text()
    assert backup.unlock("0123")["settings"] == snapshot.settings
    with pytest.raises(MeshError, match="PIN is incorrect"):
        backup.unlock("0124")


def test_unencrypted_backup_opens_without_a_credential_and_validates_payload(tmp_path):
    path = tmp_path / "radio.meshbackup"
    snapshot = demo_snapshot()
    save_backup(path, snapshot, "", False, protection=BackupProtection.UNENCRYPTED)
    backup = read_backup(path)
    assert backup.protection == BackupProtection.UNENCRYPTED
    assert backup.unlock()["settings"] == snapshot.settings
    assert not backup.unlock()["identity"]
    with pytest.raises(MeshError, match="invalid format"):
        atomic_json(path, {**backup.envelope, "data": "not a configuration object"})
        open_backup(path)


def test_medium_fast_starter_changes_only_modem_settings_and_hop_limit():
    adapter = MeshtasticAdapter()
    endpoint = Endpoint(DEMO)
    before = adapter.read(endpoint)
    starter = next(profile for profile in starter_profiles() if profile.id == "starter-medium-fast")
    assert starter.settings == {"lora.use_preset": True, "lora.modem_preset": "MEDIUM_FAST", "lora.hop_limit": 5}
    plan = adapter.preview(before, starter.settings, False)
    assert not plan.errors
    result = adapter.apply(endpoint, plan, lambda _: None)
    assert result.status == "Verified"
    assert result.snapshot.settings == {**before.settings, **starter.settings}
    assert result.snapshot.identity == before.identity


def test_duplicate_detection_keeps_distinct_keys_forwarding_and_metadata():
    adapter = MeshtasticAdapter()
    snapshot = adapter.read(Endpoint(DEMO))
    for slot in range(1, 5):
        snapshot.settings.update({
            f"channels.{slot}.role": "SECONDARY",
            f"channels.{slot}.name": "LongFast",
            f"channels.{slot}.psk": "AQ==",
        })
    snapshot.settings["channels.2.psk"] = encode(b"b" * 16)
    snapshot.settings["channels.3.uplink_enabled"] = True
    snapshot.channel_metadata[4] = b"channel data"

    assert duplicate_channels(snapshot.settings, snapshot) == {1: 0}
    plan = adapter.preview(snapshot, {}, False, clear_channels=(1,))
    assert not plan.errors
    assert plan.clear_channels == (1,)
    assert not plan.changes and plan.has_operations


def test_clear_removes_disabled_slot_key_and_other_settings():
    endpoint = Endpoint(DEMO)
    adapter = MeshtasticAdapter()
    adapter.demo.settings.update({"channels.2.name": "Old", "channels.2.psk": "AA==", "channels.2.downlink_enabled": True})
    adapter.demo.channel_metadata[2] = b"channel data"
    before = adapter.read(endpoint)
    plan = adapter.preview(before, {}, False, clear_channels=(2,))
    assert not plan.errors
    assert finish_plan(plan, before).status == "Review required"
    result = adapter.apply(endpoint, plan, lambda _: None)
    assert result.status == "Verified"
    assert channel_is_empty(result.snapshot.settings, 2, result.snapshot.channel_metadata.get(2, b""))
    assert result.snapshot.identity == before.identity
    assert not adapter.preview(result.snapshot, {}, False, clear_channels=(2,)).has_operations


def test_clear_checks_primary_admin_missing_slot_and_conflicting_edits():
    adapter = MeshtasticAdapter()
    snapshot = adapter.read(Endpoint(DEMO))
    snapshot.settings["channels.1.name"] = "Admin"
    snapshot.supported -= {"channels.2.psk"}
    plan = adapter.preview(snapshot, {"channels.3.name": "Group"}, False, clear_channels=(0, 1, 2, 3))
    assert not plan.clear_channels
    assert any("reported secondary slots" in error for error in plan.errors)
    assert any("Slot 1 is reserved" in error for error in plan.errors)
    assert any("Slot 3 has both" in error for error in plan.errors)


def test_explicit_empty_slots_survive_profile_export_without_keys():
    adapter = MeshtasticAdapter()
    settings = {**empty_slot_settings(4), "channels.1.psk": encode(b"x" * 16)}
    profile = Draft("Group configuration", settings=settings)
    shared = share_profile(profile, adapter, False, False)
    assert shared["settings"] == empty_slot_settings(4)
    imported, ignored = load_profile(shared, {"meshtastic": adapter})
    assert not ignored and imported.settings == empty_slot_settings(4)


def test_final_verification_checks_empty_slots_that_matched_before_write():
    adapter = MeshtasticAdapter()
    snapshot = adapter.read(Endpoint(DEMO))
    plan = adapter.preview(snapshot, {"lora.hop_limit": 5, **empty_slot_settings(4)}, False)
    assert not plan.clear_channels
    assert plan.empty_channels == (4,)
    after = replace(snapshot, settings={**snapshot.settings, "lora.hop_limit": 5, "channels.4.name": "Old"})
    assert finish_plan(plan, after).status == "Review required"
    assert not same_value("channels.1.psk", "", "AA==")


def test_identity_restore_validates_key_pair():
    adapter = MeshtasticAdapter()
    endpoint = Endpoint(DEMO)
    snap = adapter.read(endpoint)
    key = X25519PrivateKey.generate()
    identity = {"private_key": encode(key.private_bytes_raw()), "public_key": encode(key.public_key().public_bytes_raw())}
    mixed = dict(identity, public_key=snap.identity["public_key"])
    assert adapter.preview(snap, {}, False, mixed).errors
    plan = adapter.preview(snap, {}, False, identity)
    assert not plan.errors and plan.identity == identity
    assert adapter.apply(endpoint, plan, lambda _: None).snapshot.identity == identity
