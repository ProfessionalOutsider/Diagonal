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

## Beta updates (Flatpak repository)

The beta repository and release bundles include **x86_64** and **aarch64** builds. After the beta repository has been published, add it once:

```bash
flatpak remote-add --user diagonal-beta https://professionaloutsider.github.io/Diagonal/beta/diagonal-beta.flatpakrepo
flatpak install --user diagonal-beta io.github.ProfessionalOutsider.Diagonal
```

Afterwards, use **GNOME Software** or:

```bash
flatpak update
```

### Maintainer setup

The release workflow uses these GitHub Actions secrets:

- `FLATPAK_GPG_PRIVATE_KEY`: ASCII-armored private key for the beta signing key
- `FLATPAK_GPG_KEY_ID`: ID of that key
- `FLATPAK_GPG_PASSPHRASE`: passphrase if the key is encrypted

Do not commit the private key. GitHub Pages must be enabled for the repository (a public repository or an appropriate plan). Existing bundle installations may need a one-time switch to the beta remote; subsequent updates use the repository.
