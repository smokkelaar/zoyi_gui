# ZOYI ZT703S / ZT706S desktop app

This fork also includes **NET scanner (1h scope / 24h PC)** under the More menu.
It receives raw scope samples and shows low-frequency amplitude modulation,
frequency modulation and residual-voltage spectra, with a highlighted 3–4 Hz
band, touch zoom, history and up to 24 hours of CSV/spectrum logging. Keep the
`net_scanner` and `plc_poc` folders beside the executable and install NumPy and
pyserial. A labelled synthetic demo works without hardware. The corresponding
ZT703S NET1 firmware provides a separate one-hour recorder on the scope.
See [NET setup, measurements and limitations](net_scanner/README.md). Real mains
measurements require a suitable isolated interface; never connect a direct BNC
cable to mains. Hardware endurance and adapter response remain unvalidated.

This fork adds experimental live PLC recording and Beacon decoding. Connect
CP to CH1, open **More > PLC / SLAC / ISO 15118 (experimental)** and press
**Start live PLC / HLC**. The receiver enables CH1 interleaving and checks the
active rate before recording. The ZT703S USB profile delivered 200 MS/s. The app
temporarily hands its USB connection to the capture backend. **Stop and restore**
restores the scope settings before reconnecting the waveform view. See
[the tested capture workflow](plc_poc/PLC-EXPERIMENT.txt) and
[decoder setup and validation](plc_poc/DECODER.txt). Complete Beacon fields
are shown only after both header CRC24 and payload CRC32 pass. Beacons alone
do not contain ISO 15118 application messages; those require recovered link
payloads and the separate SLAC/SDP/TCP/V2GTP/EXI pipeline below.
The latest 100 captures have receipt
timestamps, verification results and inspectable details; all raw files remain
in `Documents/Zoyi PLC PoC captures/live_*`, including captures waiting for an RF decoder. Up to four RF workers decode
in parallel. MAC and protocol messages follow capture order. Stop releases the
scope and drains the remaining queue before reconnecting. Live monitoring needs PLC-CAP1 firmware with the
`CAPTURE` capability; scopes already running it do not need another firmware
flash for this app update. Keep the `plc_poc` directory beside the executable
and install its Python dependencies. The separate `packaging/START-PLC-OPNAME.cmd` remains available
for the earlier batch workflow with the GUI closed.

A desktop front end for the ZOYI ZT703S and ZT706S scopemeters running
[OpenOSC](https://github.com/bve/OpenOSC) firmware. It talks to the meter over
USB using OpenOSC's SCPI commands and gives you a big, live oscilloscope view
on your computer, plus panels for the multimeter and the signal generator.

It runs on Windows, macOS and Linux.

The speed comes from the firmware: OpenOSC adds SCPI extensions made for a
desktop app. One `WAV:FRAM?` query returns both channels of the same
acquisition, each with its scaling, in a single binary block, `WAV:ENV?` sends a
min/max envelope of the full record for the overview strip, `WAV:MEAS?` has
the meter compute the measurements itself, and peak decimation
(`WAV:POIN:MODE PEAK`) keeps short glitches visible in a zoomed-out view. With
plain per-setting queries and raw sample dumps the same view would take many
round trips per frame.

![The app on a MacBook Air next to a ZT703S and a ZT706S](docs/screenshot.jpg)

## What it does

- Live waveforms from both channels, drawn with sin(x)/x interpolation or as
  plain lines, with optional persistence and an XY mode.
- An overview strip under the plot showing the whole capture buffer, with a box
  marking what is on screen. Drag or scroll to move around in the record.
- Timebase, V/div, offset and trigger controls that change the meter directly,
  plus Run/Stop, Single, Force and Auto.
- Roll mode at slow timebases.
- A measurement bar (frequency, period, Vpp, RMS and so on) and time/voltage
  cursors.
- Multimeter and signal generator pages that switch in when the meter is in
  DMM or GEN mode.
- Screenshots of the meter's own display (Ctrl+P), saved and copied to the
  clipboard.
- CSV export of the frame on screen (Ctrl+S) or of the whole record.
- A "clean view" (F11) that shows just the plot, handy for screen recording.
- A passive PLC / HLC monitor with separate RF/Beacon and SLAC / ISO 15118
  tables. Raw scope recordings feed a checksum-gated HomePlug receiver, MAC
  reassembly, SLAC/SDP/TCP/V2GTP parsing and an offline EXI codec. Includes a
  clearly labelled synthetic demo and PCAP/PCAPNG replay without a connected
  vehicle. TLS-encrypted content remains encrypted. See
  [HLC operation and limitations](plc_poc/HLC-README.txt).
- An FFT and Bode panel (**... → FFT and Bode**) on firmware that lists `SPEC` or `BODE` in
  `SYST:CAP?` (the fletto2 test builds; not in upstream OpenOSC yet). The FFT tab shows the
  meter's own spectrum while the meter shows its FFT view (Analyze → Display → FFT), in dBV
  with its Pk marker; the Bode tab follows a sweep run on the meter (gain and phase over a
  log axis, invalid points as gaps).
- A scope calibration guide (**... → Scope calibration guide**). OpenOSC runs its calibrations
  from the meter's own menu (Settings → Device → Scope calibration); the guide walks through
  them and checks each one before and after with its own captures: zero error per range and
  position, gain against a known DC voltage, CH2/CH1 amplitude on the 1 kHz output, and the
  CH1 interleave step (ZT703S). It puts the scope settings back when it closes. On firmware that
  lists `CAL` in `SYST:CAP?` (the fletto2 test builds) it can also start the zero, gain and
  interleave procedures itself.

Keyboard: Space starts or stops, A arms a single capture, C centres the
trigger point.

On a touchscreen, spread your fingers to zoom in and bring them together to
zoom out. Start with the fingers above/below each other for voltage zoom,
side by side for time zoom, or diagonally for both. Drag to move the viewed
area. Voltage zoom is local to the display and stays in place as new frames
arrive; it does not add ADC resolution or change the scope's V/div.

Each channel's V/div card has **Optimize** and **1:1**. Optimize chooses the
smallest supported hardware range and offset that fit that channel's visible
voltage area. It respects probe attenuation and offset limits, confirms the
settings, then waits for a new acquisition before removing local zoom. When
stopped, it arms one single capture; a trigger must arrive. **1:1** resets only
that channel's display zoom without changing hardware. The large V/div value
is the hardware setting; a separate label shows any display magnification.

## Requirements

- A ZOYI ZT703S or ZT706S with OpenOSC firmware, version 0.21.9 or later
  (the first release with the desktop SCPI extensions above).
- USB data needs the meter's high-speed clock profile. If the app connects but
  sees no data, check the clock setting on the meter.

## Download

Ready-made builds for Windows, macOS and Linux are on the
[Releases](../../releases) page.

- **Windows:** unzip and run `zoyi_gui.exe`. It is a single static executable,
  nothing to install. It needs Windows 10 or later.
- **Windows 7 and 8.1:** `zoyi_gui-windows7.zip`, a build against Qt 5.15.
  Unzip it and run `zoyi_gui-win7.exe` from the unzipped folder: the DLLs next
  to it are part of the app.
- **macOS:** one download for Apple Silicon and Intel Macs, macOS 12 or later.
  Unzip and move `ZoyiGUI.app` to Applications. The app is not signed with a
  paid Apple developer ID, so the first time you have to right-click it, choose
  Open, and confirm.
- **Linux:** an AppImage for x86-64 distributions from about 2022 on (Ubuntu
  22.04, Debian 12, Fedora 36 or newer). Make it executable
  (`chmod +x zoyi_gui-linux-x86_64.AppImage`) and run it. To open the meter's
  port your user needs to be in the `dialout` group (`uucp` on Arch):
  `sudo usermod -aG dialout $USER`, then log in again. If it says FUSE is
  missing, install `libfuse2` (`libfuse2t64` on Ubuntu 24.04), or run it with
  `--appimage-extract-and-run`.
- **Linux ARM64:** `zoyi_gui-linux-aarch64.AppImage` for 64-bit ARM systems,
  including Raspberry Pi 4 and 5 with a 64-bit desktop OS. This build uses
  Ubuntu 24.04's Qt and needs glibc 2.39 or later (Ubuntu 24.04, Debian 13 /
  Raspberry Pi OS Trixie, or newer). It does not run on 32-bit Raspberry Pi OS
  or Debian 12 / Bookworm. The permissions and FUSE instructions above also apply.

## Using it

On the meter, turn on **Settings → Files & USB → USB Remote** first (hold MENU
to leave it later); the app talks to the meter through it.

Plug the meter in over USB, start the app and pick the meter's serial port
from the toolbar (it shows up as a COM port on Windows, `/dev/cu.usbmodem...`
on macOS and `/dev/ttyACM...` on Linux). With Auto-reconnect on, the app finds
the meter again after a mode change or an unplug.

The port list shows only ZOYI meters. To pick another port (an unusual
adapter or a meter the app doesn't recognise), turn on **... → Show all serial
ports**. With Auto-reconnect on, the app connects by itself when exactly one
ZOYI meter is plugged in (at startup or later); with several, pick one. It
never opens another device's serial port on its own, only a port named on
the command line.

You can also pass the port on the command line to connect straight away:

    zoyi_gui COM5
    zoyi_gui -v /dev/ttyACM0      (-v also prints the SCPI traffic)

## MCP server

The app can also act as an MCP (Model Context Protocol) server, so an AI
assistant or a script on the same computer can use the meter through the app
while you watch it. Turn on **... → MCP server**, or start the app with
`--mcp` (or `--mcp=PORT`). It listens on `http://127.0.0.1:8765/mcp`
(Streamable HTTP), on this computer only, and is off by default.

Tools: `get_status`, `set_mode` (scope, dmm, generator), `dmm_read`,
`dmm_set_function`, `dmm_log` (readings over up to 45 s with min/max/mean),
`scope_measurements` (the readouts of the bottom bar), `screenshot` (PNG), and
`scpi_query` / `scpi_command` for any other OpenOSC SCPI command. Firmware
install and Recovery are refused, and so are the settings the app owns:
`SYST:MODE` (use `set_mode`), `SYST:PAR` and the waveform transfer settings
(`WAV:SOUR`, `STAR`, `STOP`, `POIN`, `MODE`, `FORM`). Commands go through the
app's own queue and show in its console after an `MCP` line.

[MCPGUIDE.md](MCPGUIDE.md) is a short guide for the model: paste it into the
assistant's instructions or project notes.

Client configuration, for clients that take a URL:

    { "mcpServers": { "zoyi": { "type": "http", "url": "http://127.0.0.1:8765/mcp" } } }

Clients that only start local programs can reach it through a bridge such as
`npx mcp-remote http://127.0.0.1:8765/mcp`.

Connect the meter in the app first. Without **Keep the link on mode changes**
(OpenOSC 0.22.10 or later), a mode change restarts the meter's USB link and
needs Auto-reconnect on.

## Other apps worth a look

zoyi_gui talks to a live meter. Nikonist has written five apps that work with
OpenOSC files instead, without the meter attached:

- [OpenOSC RAW Viewer](https://github.com/Nikonist/OpenOSC_RAW_Viewer): opens
  the `.RAW` captures the meter saves, with zoom, cursors, measurements and CSV
  or PNG export. Handy for going through captures on the PC later.
- [OpenOSC Wave Sketch](https://github.com/Nikonist/OpenOSC_Wave_Sketch): draw
  a waveform with the mouse or type a formula, and save it as a CSV for the
  generator's arbitrary waveform (AWG) mode. It also works out which sample rate
  to set for the frequency you want.
- [OpenOSC Theme Maker](https://github.com/Nikonist/OpenOSC-Theme-Maker):
  design your own colours and layout for the meter's screens, with a live
  preview of the scope, DMM and generator, and save them as the `theme.json`
  the firmware reads.
- [OpenOSC Theme Studio](https://github.com/Nikonist/OpenOSC-Theme-Studio):
  the 34 themes of the OpenOSC Theme Pack to apply with one click, fine-tuned
  with the same live preview, exported as `theme.json`.
- [OpenOSC Image Converter](https://github.com/Nikonist/OpenOSC-Image-Converter):
  turns any picture (a resistor colour code, a pinout, a formula sheet) into a
  320x240 PNG the meter's screenshot viewer opens, to keep reminders on the
  meter.

All five are free and run on Windows.

On a phone or tablet, neilthomas147's [experimental Android port](https://github.com/neilthomas147/zoyi_gui/tree/android/android)
of zoyi_gui shows the live scope over USB-C (tested on a ZT703S). Its bugs go to
[its own issues](https://github.com/neilthomas147/zoyi_gui/issues).

## Building

The app is plain C++17 and Qt 6 (Widgets and SerialPort), built with make.
It also builds with Qt 5.15.

**Windows** (MSYS2, static build): install [MSYS2](https://www.msys2.org/),
run `setup_msys2.sh` once from a UCRT64 shell, then `make`. The result is
`build/win/zoyi_gui.exe`. `build.sh` does the same when called from PowerShell.

**Windows 7 build** (Qt 5.15.2 MinGW 8.1 from the Qt installer): from Git Bash,
`QT_DIR=<Qt>/5.15.2/mingw81_64 PATH=<Qt>/Tools/mingw810_64/bin:$PATH ./build_win7.sh`.
The result is the folder `build/win7/zoyi_gui-win7/`.

**macOS** (Homebrew):

    brew install qt
    make -f Makefile.mac zip

**Linux** (Debian/Ubuntu package names):

    sudo apt install qt6-base-dev libqt6serialport6-dev
    make -f Makefile.linux

The same command builds natively on x86-64 and ARM64, including 64-bit
Raspberry Pi OS. It uses the installed distribution's Qt and does not have
the prebuilt ARM64 AppImage's glibc requirement.

To package a native build, put `linuxdeploy-<arch>.AppImage` and
`linuxdeploy-plugin-qt-<arch>.AppImage` on PATH, then run:

    make -f Makefile.linux appimage

`<arch>` is `x86_64` or `aarch64` (`uname -m`). The result is
`build/linux/zoyi_gui-<arch>.AppImage`. `LINUXDEPLOY` can name an absolute
path instead. `ARCH` overrides packaging names and tool selection; it does
not turn the native build into a cross-compiler.

## Credits

Made by a few friends who wanted a bigger screen for their scopemeter.
OpenOSC, the firmware that makes all of this possible, is by
[bve](https://github.com/bve/OpenOSC).

## License

MIT, see [LICENSE](LICENSE).
