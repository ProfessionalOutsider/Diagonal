# Installation & Adapters

## Build and install Flatpak

From the cloned repository, run:

```bash
./build.sh
```

The script builds the package using `io.github.ProfessionalOutsider.Diagonal.yml`, installs it for the current user, and exports a bundle to `./dist/diagonal.flatpak` (optionally pass a target directory as `./build.sh /target/folder`).

Start Diagonal with:

```bash
flatpak run io.github.ProfessionalOutsider.Diagonal
```

---

## Set up an adapter

### 1. Bluetooth (RFCOMM)

1. Pair the OBD adapter once through the Linux/GNOME settings (**Pairing**).
2. In Diagonal under **Connection → Bluetooth**, select the adapter.
3. Diagonal queries paired devices directly through BlueZ (`Gio` D-Bus).

### 2. USB serial (`/dev/ttyUSB*`, `/dev/ttyACM*`)

Access to serial adapters usually requires the `dialout` group for your Linux user:

```bash
sudo usermod -aG dialout "$USER"
```

Log out and back in afterward.

### 3. WiFi TCP

* Connect the device to the adapter's Wi-Fi network (commonly `192.168.0.10`, port `35000`), then enter the host and port directly in Diagonal under **Connection → WiFi**.

---

## Supported adapter chipsets

- Commonly used chipsets: **OBDLink / STN11xx / STN21xx**, **vLinker**, and original **ELM327** (`v1.4`+).
- Inexpensive clone adapters with faulty `v2.1` firmware may return incomplete responses. Diagonal shows connection quality and timing on the Connection page.
