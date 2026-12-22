# Mesh Hub 0.1.8

Mesh Hub is a portable Windows x64 app for reading local Meshtastic radios, organizing reusable profiles, and applying settings with a preview and read-back. Profiles and radio backups work offline. The **Demo radio** lets you practice the workflow before connecting hardware.

[Quick start](#install-move-or-upgrade) · [Profiles and purposes](#profiles-and-purposes) · [Radio connection](#connect-to-a-radio) · [Clone a prepared radio](#clone-a-prepared-radio) · [USB timing](#adjust-usb-write-timing) · [Edit and apply](#edit-apply-and-verify) · [Channel setup and cleanup](#set-up-and-clear-channel-slots) · [Settings tabs](#settings-tabs) · [Backup](#back-up-a-radio) · [Restore](#restore-a-backup) · [Troubleshooting](#troubleshooting-and-logs)

## Install, move, or upgrade

1. Extract the **entire Windows x64 ZIP** to a writable folder, such as a folder in Documents.
2. Double-click **Mesh Hub.exe**. Keep the `Runtime` folder beside it.
3. Mesh Hub creates a `data` folder beside the launcher for saved profiles and activity logs. Profile exports and backup files go wherever you choose in the save dialog.

To move your portable workspace, close Mesh Hub and move the extracted folder with its `data` folder. To upgrade, close the old version, extract the new ZIP to its own folder, and copy the previous `data` folder beside the new `Mesh Hub.exe`. Keep any backups or profile exports that you saved separately.

Firmware editing is available for Meshtastic 2.6 through 2.8, subject to the settings reported by the radio. Managed and licensed radios are available for read-only inspection. MeshCore is planned.

## Find your way around

| Screen | What you can do |
| --- | --- |
| **Profiles** | Create, search, copy, import, export, and choose saved profiles or built-in starters. |
| **Radio setup** | Read a radio, manage channel slots, stage settings, preview the changes, and verify what the radio saved. |
| **Backups** | Save a copy of a radio’s readable configuration and select settings to restore. |
| **Activity** | Review connection attempts, previews, and apply results. Export a troubleshooting log. |

For a first run without hardware, open **Radio setup → Demo radio → Start demo**. Select **Medium Fast starter**, open **Preview changes**, then use **Apply and verify** and confirm. Check that the verified values show Medium Fast and 5 hops. Demo changes last for the current app session. You can save profiles created during practice to your library. Demo backups reopen with the Demo radio.

## Profiles and purposes

A **profile** is a named set of settings you decide to carry between radios. Each included setting can be selected independently when applying it. An omitted setting leaves the target’s existing value in place, subject to any firmware side effects shown during preview and verification.

The **Purpose** field is an organizational label. The same settings are available under each purpose, and the label has no effect on compatibility, what gets written, or how the mesh behaves. **All purposes** is a filter option, so you can use the library without sorting your profiles into different types.

| Library option | When to use it | Example |
| --- | --- | --- |
| **All purposes** | Show every saved profile. | Find a profile when you only remember its name. |
| **Group network** | Collect settings that several people or radios should share. | Family channels and the radio settings everyone needs to communicate. |
| **Device setup** | Collect settings for a radio or a type of node. | A handheld client’s role, position interval, or power options. |
| **Protocol setup** | Collect reusable settings for how the radios communicate. | Medium Fast and a 5-hop limit for a particular mesh. |

Search matches profile names, notes, and purposes. The filter and search apply to your **Profile library**. Built-in starters are listed separately.

### Create, adapt, or capture a profile

- **Start from scratch.** Open **Profiles → New profile**, name it, and choose any purpose. Use the tabs to find a setting. Editing a value checks **Include**. Clear that check to omit it. Click **Save as new profile**.
- **Adapt a saved profile or starter.** Open it, select **Edit a copy**, make your changes, and save under a name you can recognize. The source stays available in its original form.
- **Capture settings from a radio.** Read a prepared radio and choose **Save clone profile** in Radio setup. Review the included settings and save a reusable copy. See [Clone a prepared radio](#clone-a-prepared-radio) for the settings it captures and how to use it.
- **Apply a profile.** From its details, click **Use on a radio**, or choose it from **Settings source** after reading a radio. Review the differences before writing.
- **Remove a saved profile.** Open it and select **Delete**. This removes it from the portable library. Existing export files are separate copies.

### Built-in starters

| Starter | Included settings |
| --- | --- |
| **Medium Fast starter** | Use modem preset on, **Medium Fast** (`MEDIUM_FAST`), and **Hop limit 5**. |
| **LongFast starter** | Use modem preset on, Long Fast, hop limit 3, and the public default key in the primary channel. |
| **Portable client** | Client role, power saving off, and hop limit 3. |

The Medium Fast starter leaves the region, frequency slot setting, configured channel keys, and device identity in place. Confirm the region and intended frequency slot before applying it to radios that need to talk to each other. When a primary channel has a blank name, the effective name can change with the modem preset. With automatic frequency slot selection, that can also affect the radio’s operating frequency. The hop limit sets a forwarding budget. Actual range depends on radio conditions and the available relays. [Meshtastic LoRa settings](https://meshtastic.org/docs/configuration/radio/lora/)

### Export and import

1. Open a profile and choose **Export**. This saves a readable `.meshprofile` file.
2. Channel shared keys and MQTT credentials are omitted by default. Include them only for recipients who should have those values. The export stores any included credentials as readable data.
3. To use a received file, choose **Profiles → Import**. Review the editable copy, select any changes, and **Save as new profile**. The original file stays intact.

Saved profiles that include channel keys or MQTT credentials contain those values in the portable library. Treat that `data` folder as sensitive. Device private keys are outside the shareable profile format.

## Connect to a radio

| Method | Steps |
| --- | --- |
| **USB serial** | Connect with a USB data cable. Close other radio clients, select the COM port, and click **Read radio**. Use **Refresh ports** after reconnecting. Some boards need a USB-to-serial driver. |
| **Local TCP** | Select **Local TCP**, enter the radio’s LAN address or hostname and API port, then click **Read radio**. The default port is 4403. Use a trusted private network because the Meshtastic TCP API is unencrypted. |
| **Bluetooth LE** | Turn on Bluetooth, wake the radio, and close any companion app. Select **Scan for radios**, choose the device, and click **Read radio**. Pair through Windows if prompted. Use USB or TCP for MQTT writes. |
| **Demo radio** | Select **Start demo** to practice without hardware. |

To identify a USB radio, unplug it and use **Refresh ports** to see which COM port disappears. Reconnect it, refresh the list, select that port, and click **Read radio**. Radio setup shows the model, node ID, firmware, and COM port. The Heltec V3 uses a CP2102 USB-to-serial bridge. The Heltec V4 and T-Deck use the ESP32-S3’s built-in USB, which Windows can enumerate again during a firmware restart. [Heltec V3/V4 comparison](https://docs.heltec.org/en/node/esp32/wifi_lora_32/index.html) · [LILYGO T-Deck quick start](https://wiki.lilygo.cc/products/t-deck-series/t-deck/quick-start) · [Espressif USB COM port behavior](https://docs.espressif.com/projects/esp-iot-solution/en/latest/usb/usb_overview/usb_device_const_COM.html)

**Read again** refreshes the displayed values from the same target. Use **Switch radio** when moving the cable to a different unit. The new target gets its own read and preview.

## Clone a prepared radio

1. Finish configuring your first radio. Read it in **Radio setup** and verify that the modem, region, channels, and role are the ones you want to reproduce.
2. Click **Save clone profile** and name it. Review slots **0–7** in **Channels & keys**, then open **MQTT**. The broker settings the radio reports are included when supported. **Broker username** and **Broker password** are masked and start unchecked. Check **Include** beside each credential you want to copy. If the radio cannot supply a credential, enter it in the editor.
3. Click **Save as new profile**. Mesh Hub keeps the saved profile selected and turns on **Use full profile**.
4. Click **Next radio**, move the USB data cable to the next device, select its COM port, and click **Read radio**. Check the target’s model and node ID. The saved profile stays selected across swaps.
5. Review which fields the target supports. Select only **Channels & keys** and **MQTT** if those are the settings you want to copy. With **Use full profile**, even matching values stay in scope during a restart. For example, a matching MQTT root can be restored to the profile value if the firmware changes it when setting the region.
6. Click **Preview changes**, then **Apply and verify**, and confirm the intended target. Wait for **Verified** before disconnecting it. Click **Next radio** to repeat. To reuse the profile later, select it and turn on **Use full profile**.

The clone profile captures supported radio and device settings, active channel roles, names, shared keys and MQTT flags, and empty-slot actions for secondary slots that are empty on the source. A disabled slot that still has stored settings contributes its disabled role. Each target keeps its device identity and the protected legacy admin channel. The portable library stores any included credentials in readable form. [Meshtastic security settings](https://meshtastic.org/docs/configuration/radio/security/)

### Restarts during a clone

For channel-only edits, Mesh Hub writes each changed slot individually, waits for the firmware’s response, and reads all eight slots again without requesting a restart. If the region changes, Mesh Hub writes and verifies it first. It asks the radio for two fresh configuration reports on the same connection after restart and checks the channel slots directly with the firmware. If changes remain, Mesh Hub checks the approved values against the new read and writes the differences. This handles firmware updates to defaults such as the MQTT root. The preview shows both steps when needed.

An apply that changes MQTT settings can require a restart. Mesh Hub reads the MQTT configuration directly from the firmware after the restart and compares it with the reviewed values. On firmware without a reboot counter, an acknowledged commit, a wait past the reboot countdown, and two consistent configuration reads are required before continuing.

Keep the target connected until the result appears. If Windows assigns a different COM number, Mesh Hub can follow the port when it recognizes a unique USB serial identity and the radio confirms the same hardware. If the target cannot be verified, the sequence stops. Use **Refresh ports**, read the same radio, confirm its node ID, and preview the remaining differences with the same profile.

### Adjust USB write timing

Open **Preview changes** while connected by USB serial. There are two fields, both in whole seconds. Mesh Hub remembers your last confirmed choices for that model while the app is open.

| Field | What it controls | Range |
| --- | --- | --- |
| **After USB reconnect** | After a reboot, Mesh Hub checks for the COM port and lets the radio settle. If the port stays visible, the timer starts when the restarted firmware responds. After the wait, fresh reads and direct firmware replies must confirm readiness before any remaining settings are written. | 0–60 seconds |
| **Between setting writes** | Adds time after an acknowledged setting write before sending the next one in the same stage. At 0, the next write can follow the firmware’s acknowledgment immediately. | 0–5 seconds |

The default reconnect wait is **5 seconds** for Heltec V3, V4 and V4-R8, **12 seconds** for T-Deck and T-Beam families, and **8 seconds** for other models. These are Mesh Hub starting values. Actual startup time varies with model and firmware. For a T-Deck or T-Beam that takes longer to start, try **20** seconds after reconnect. USB recovery allows about two minutes plus the chosen wait. Channel-only applies keep their direct write and read-back workflow, with the same optional spacing between setting writes.

Over USB, Mesh Hub retries an unanswered direct channel read once. If the retry times out, Mesh Hub requests a fresh, complete configuration and checks that it matches the previous report from the same radio. It also requires a direct reply for device settings. This applies to the readiness check before writing and to channel read-back afterward. A conflicting response still stops verification. The Activity log shows when the alternate check is used.

## Edit, apply, and verify

1. Read the intended radio and check its node ID.
2. **To apply a profile**, choose it under **Settings source**. Mesh Hub selects supported settings whose values differ from the radio. **Select supported** selects all compatible values from the source. Click a setting or category to adjust the selection. **Clear selection** clears the setting checkboxes.
3. **To make a one-time edit**, click **Edit settings**, change a value and then choose **Stage settings**. Staged edits are ready for preview. To reuse the resulting configuration, apply it, verify it, and use **Save clone profile**.
4. Compare the **Radio value** and **Profile value** columns. Enable **Show all device settings** to inspect the broader radio configuration. The Availability column flags unsupported fields or values.
5. Click **Preview changes**. Review the target, the before-and-after values, and the validation messages. Use **Back to selection** or **Edit settings** to make corrections.
6. Click **Apply and verify**, then confirm the model and node ID in the write prompt. The radio may restart. Leave the radio connected until read-back finishes.

| Result | Meaning and next action |
| --- | --- |
| **Verified** | The final radio read matches the approved preview across every stage. For a channel apply, the result lists the eight actual slots so you can compare them with your phone. |
| **Review required** | The app read the radio and found a difference or could not confirm the commit. Review the listed details and use **Read again** before deciding what to apply. |
| **Unverified** | The app could not verify the intended radio after the write. Reconnect it, read its settings, and check the values before issuing another write. |

Open **View verification** in Radio setup to see the reviewed and reported values side by side, including cleared slots and the check on the device’s protected key pair. Keys and MQTT credentials stay masked. The result identifies the settings that differ or that the radio did not supply. **Activity** records the approved field names and the outcomes for those same checks.

Normal profile application preserves the device key pair. The first region setup can cause the firmware to initialize a key pair and change transmit or MQTT defaults. Mesh Hub flags that case in preview. [Meshtastic security settings](https://meshtastic.org/docs/configuration/radio/security/)

## Set up and clear channel slots

After reading a radio, click **Manage channels** in **Radio setup**. The table shows slots **0–7**, their names, roles, and key status. Slot **0** is the primary channel. An enabled slot from **1–7** is a secondary channel for another group. Slot numbers stay fixed when you clear a channel.

### Add a channel or edit its name and key

1. Select the slot you want and click **Edit slot**. For a new group, choose an empty secondary slot such as **1**.
2. Enter a channel name of up to 11 UTF-8 bytes. Use the same spelling on the other radios. A blank primary name inherits the modem preset’s name. A new secondary slot needs a distinct name.
3. Choose the key. **Keep current key** keeps an existing channel’s key when you rename it. For a new private group, click **Generate private key** on the first radio. Use **Copy key** to copy the Base64 text, then choose **Enter Base64 key** on each other radio and paste that same key. **Public default** uses the stock key. **Use primary key** leaves a secondary key blank so the radio inherits the primary key. **No encryption** explicitly disables encryption, using `AA==` on a secondary slot. The stock key and no-encryption setting provide no message privacy.
4. Choose **Stage slot**, then **Stage changes**. Open **Preview changes**. Review the slot, name, and key change, then choose **Apply and verify** and confirm the radio.

For example, to set up a family channel in slot 1, name it `Family`, generate its key once, and reuse that name and key on every family radio. The radios must also share compatible modem and frequency settings. If you rotate the key, update each family radio with the new one. **Show key** is available in the editor when you need to check the full value. [Meshtastic channel settings](https://meshtastic.org/docs/configuration/radio/channels/)

### Clear unwanted channels

| Action | What it stages |
| --- | --- |
| **Clear selected** | Empties the selected secondary slots. Ctrl-click to select several. |
| **Clear duplicates** | Finds enabled channels with matching effective names, stored keys, and other channel settings. It keeps the lowest matching slot and stages the later copies for clearing. |
| **Clear all extras** | Empties the reported extra slots that contain stored settings, including disabled slots that still hold a name or key. |
| **Undo clear** | Removes the clear from the selected slots before applying. Reopen **Manage channels** to undo a clear after staging it. |

A slot marked **Name repeated** can share a name while using a different key or other settings. Review those rows individually and use **Clear selected** for any you no longer need. Slot 0 and protected legacy admin channels are excluded from clearing.

**Stage changes → Preview changes** lists each slot that will be disabled and emptied. A clear removes the stored channel name, shared key, MQTT flags, and other settings in that slot. It keeps the same slot number and leaves the device key pair intact. The radio changes only after you choose **Apply and verify** and confirm. The read-back checks that the cleared slots are empty.

### Put a channel in a reusable profile

Open a new profile or **Edit a copy**, then choose **Channels & keys**. Click the desired slot above the form. For slots 1–7, set **Role** to `SECONDARY`. Enter the name and open **Set key…** to keep, generate, or paste a key. Check **Include** beside the fields you want the profile to carry, then **Save as new profile**. Include an explicit key choice when the profile will enable an empty slot.

To make a profile with a default modem channel in slot 0, three named secondary channels in slots 1–3 and blanks in slots 4–7, leave slot 0 out of the profile if you want to preserve its current default. Fill slots 1–3 with their roles, names, and keys. Visit slots **4**, **5**, **6**, and **7** and click **Mark slot empty** for each. Save the profile, read the target radio, select the profile, and check that **Preview changes** lists all four empty-slot actions along with any changes to the named channels. **Remove empty-slot action** takes the reset out of the profile. An omitted slot leaves its existing configuration in place.

## Settings tabs

### Channels & keys

Slot **0** is primary. Slots **1–7** can be secondary or disabled. Set the slot role, name, shared key, and optional MQTT uplink and downlink. Names can use up to 11 UTF-8 bytes. Channels on the same radio share its modem and operating frequency.

Use **Manage channels** for guided setup and cleanup on a connected radio and **Set key…** in the profile editor for reusable keys. See [Channel setup and cleanup](#set-up-and-clear-channel-slots) for the full workflow.

**Keep exactly one enabled LongFast channel** is an optional cleanup in Radio setup. It checks effective names, including a blank name inherited from the Long Fast preset. It keeps the first match, preferring the primary slot, and stages the disabling of duplicate matches. If none exists and an empty supported secondary slot is available, it stages a LongFast channel with the public default key. The preview shows what will change. Adding that name to a Medium Fast radio still uses the Medium Fast radio’s modem and frequency. [Meshtastic channel settings](https://meshtastic.org/docs/configuration/radio/channels/)

### Radio & region

Review the region, modem preset, hop limit, transmit switch, frequency slot, and incoming MQTT behavior. Choose a region that matches your location and the radio’s frequency band. **Frequency slot 0** lets the firmware choose automatically. For radios that need to communicate, confirm the intended preset and operating frequency across the group. Mesh Hub supports named presets. An existing raw frequency override can block changes that would conflict with it. When region and MQTT are both selected, Mesh Hub verifies the region before applying MQTT. [Meshtastic LoRa settings](https://meshtastic.org/docs/configuration/radio/lora/)

### MQTT

Choose the MQTT enable switch, broker address, credentials, root topic, payload encryption, JSON publishing, TLS, and companion-app proxy as supported. Set the individual channel’s **MQTT uplink** to send its radio traffic to the broker, or **MQTT downlink** to receive broker traffic on the channel. For downlink, also review **Ignore incoming MQTT traffic** under **Radio & region**. The radio needs native network access or an MQTT-capable companion app for proxying. Use USB or local TCP for MQTT writes. **Verified** confirms the saved settings. Check broker connectivity and message flow from the radio or its MQTT-capable companion app. [Meshtastic MQTT settings](https://meshtastic.org/docs/configuration/module/mqtt/)

### Device options

Review the role and rebroadcast mode, node-info and position broadcast intervals, smart position updates, power saving, and battery shutdown. The radio’s reported capabilities determine which fields are editable. A role change can affect how the node relays traffic and uses power. [Meshtastic device settings](https://meshtastic.org/docs/configuration/radio/device/)

## Back up a radio

1. Read the radio in **Radio setup**.
2. Open **Backups → Create backup** and choose **Backup protection**.
3. If using a PIN or passphrase, enter it twice. Choose **Include the protected device key pair** only when you need to restore this same radio’s identity. The checkbox starts clear and requires the radio to report both keys and a stable hardware ID.
4. Click **Save backup** and choose a location. Mesh Hub re-reads the same target before saving a `.meshbackup` file.

| Protection | What to enter | What to expect |
| --- | --- | --- |
| **Passphrase** | 12–256 characters. | Default option. Keep the passphrase separately. Passphrase backups remain compatible with earlier Mesh Hub releases. |
| **Four-digit PIN** | Exactly four digits, including leading zeros such as `0123`. | The file is encrypted. A short PIN can be guessed offline, so use a passphrase for a backup you need to keep private. |
| **Unencrypted** | Nothing. | Opens without credentials. Anyone who can access the file can read included settings, channel keys, MQTT credentials, and an included device key pair. |

A backup covers the configuration this release can read. It can contain more sensitive data than a shared profile. Keep all backup files under your control. PIN and unencrypted files require Mesh Hub 0.1.2 or later.

## Restore a backup

1. Read the **target** radio.
2. Open **Backups → Open backup** and select the `.meshbackup` file. Enter the passphrase or PIN if prompted. An unencrypted file opens directly to **Review backup scope**.
3. Check the source and target details. Click **Choose settings**, then select the fields you intend to restore. A backup may contain fields that the target or connection cannot apply.
4. Click **Preview changes**, review the proposed writes, and confirm **Apply and verify**.
5. Check the read-back result. If the restore is partial or verification fails, inspect the current radio values before trying again.

Restoring the protected device key pair is a separate opt-in on the scope screen. The backup must include the pair, and the target must report the same hardware ID and model. Type the displayed node ID to authorize that selection. Replacing a key pair can affect direct messages and administration. For a replacement radio, restore supported configuration fields while leaving its own identity in place.

## Troubleshooting and logs

| Symptom | What to check |
| --- | --- |
| **The app won’t launch** | Extract the ZIP first. Confirm `Mesh Hub.exe` and `Runtime` are together and the folder is writable. Close any window already using the same workspace. |
| **No COM port** | Try a data-capable cable and a direct USB port. Reconnect the radio, refresh the port list, and check Windows Device Manager for a missing driver if the port still does not appear. |
| **Read fails or times out** | Close any Meshtastic app holding the connection. Confirm the COM port or LAN address, or wake and pair the Bluetooth device. Try USB if Bluetooth is busy. |
| **Slot 0 or direct USB check times out** | Wake the radio, close other radio clients, and use **Read again** to start a fresh preview. A timeout during the readiness check stops that stage before sending any settings. If it continues, export the Activity log and note the firmware version and exact radio model. |
| **Nothing changes or Apply and verify is disabled** | Read the radio, pick a profile or stage an edit, and check the count of different values. If the preview says the values already match, adjust what you want to change. If it lists a conflict, resolve that issue and preview again. |
| **A field is unavailable** | Check the reported firmware and connection. Use USB or TCP for MQTT edits. Some fields, such as battery shutdown, require the radio to report support. Read-only devices show a reason in Radio setup. |
| **Several channels have the same name** | Open **Manage channels**. A match to an earlier slot can be cleared with **Clear duplicates**. Review channels marked **Name repeated** individually because they may use distinct keys or settings. |
| **A channel still has a key after disabling it** | Use **Manage channels → Clear selected** to empty the slot, then stage, review, and confirm the write. |
| **Radio restarts or read-back fails** | Leave the unit attached while Mesh Hub checks its COM port. If the result needs review, open **View verification**. If Windows reassigned the COM port and Mesh Hub did not recognize it, refresh the port list and read the same radio manually. After an interrupted edit, power-cycle the radio and read it again to see what was saved. Increase **After USB reconnect** in the next preview if the firmware needs more time. |
| **The phone shows different channels** | Compare the same node ID and the eight-slot result from Mesh Hub. Disconnect and reconnect the phone to refresh its view before comparing again. If Mesh Hub shows **Review required**, use its read-back details and Activity log to identify the mismatched slots. |
| **PIN or passphrase rejected** | Check the selected file and enter the original credential. Keep leading zeroes in PINs. Encrypted files require the credential chosen when they were saved. |
| **A profile is missing** | Switch to **All purposes** and clear Search. After an upgrade, check that the old `data` folder was copied beside the new executable. |

Open **Activity → Export log** for a troubleshooting copy. The log records the timing you chose, COM detection, write and read stages, the approved field names, and whether each matches the radio read. Configuration values, keys, and credentials stay out of the log. When reporting a problem, include the app version, radio model, firmware version, connection method, and the exact preview or verification message.

## Developer notes

### Architecture and formats

- `domain.py` defines versioned profiles, device snapshots, plans, read-back results, and the adapter contract.
- `meshtastic_settings.py` defines the settings allowlist and validation. `meshtastic_adapter.py` reads reported capabilities, checks for a stale target before writing, applies selected fields, and verifies the result.
- `usb_recovery.py` checks serial port visibility and enforces the USB reconnect delay. The adapter checks Meshtastic hardware identity and configuration before it continues.
- `storage.py` handles the portable library and backups. Passphrase backups use the original v1 envelope. PIN and unencrypted variants use v2. Encrypted backups use scrypt and AES-256-GCM with a random salt and nonce.
- The profile format uses a JSON envelope with a version, protocol, ID, purpose, notes, and typed settings. It supports sparse profiles and copy lineage. Backups use a separate format with optional same-device identity data.
- MeshCore can be added as a separate adapter with its own setting paths, capability checks, and read/write verification. The profile library and the preview workflow are shared. [MeshCore project](https://github.com/meshcore-dev/MeshCore)

### Run, test, or build from source

With Python 3.12 or 3.13 and Tk installed, run from the extracted source folder.

```text
python -m pip install meshtastic==2.7.11 cryptography==50.0.2 pytest
python -m meshhub --data-dir ./data
python -m pytest -q tests
```

For the desktop test, run `python tests/gui_smoke.py` with the source folder on `PYTHONPATH` and a desktop session available. The TCP protocol fixture binds to loopback. The serial fixture uses a pseudo-terminal and exercises COM port renumbering, firmware readiness, and replacement-radio protection. The Windows bundle is exercised under Wine. The new timing defaults are starting points that still need field validation on Windows with physical Heltec, T-Deck, and T-Beam hardware. [Meshtastic native firmware](https://meshtastic.org/docs/meshtasticd/installation/)

With Go 1.25 or later and Python 3.12 or later with pip, run `python build_windows.py --output ./dist`. The build uses pinned runtime and wheel dependencies. Use `--cache` to reuse a local build cache. The portable app includes the runtime and runs without command-line tools. [Meshtastic Python SDK](https://python.meshtastic.org/)

The application source is licensed under GPL-3.0-only. Bundled dependencies carry their own license notices.
