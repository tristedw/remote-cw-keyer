# Remote CW Keyer

Send CW with a real paddle into a remote ham station over RustDesk. Built to key a Yaesu FT-450D through a Yaesu SCU-17 and N1MM Logger+ on a Windows box at the station, from a laptop anywhere else.

Made by Tristan Edwards, VE7TXK.

## The problem

The easy idea is to turn the paddle into key presses and push them through remote desktop. That falls apart fast. RustDesk adds 20 to 80 ms of jitter to every key event, and at 20 wpm a dit is only 60 ms long. Raw paddle timing sent over a remote desktop link turns into garbage on the air.

## How it works

Do the keying at the operator's end and only send finished letters across the link.

```
paddle -> Pro Micro (iambic keyer + sidetone + decode)
       -> USB serial -> bridge.py -> key presses
       -> RustDesk -> N1MM CW keyboard (Ctrl+K)
       -> SCU-17 DTR -> FT-450D
```

- **Keyer runs on the client.** An Arduino Pro Micro reads the paddle and does iambic keying with dit/dah memory. Sidetone comes from a piezo on the board or from the computer speakers, either way with no network delay.
- **It decodes as you send.** The keyer already knows every element it played, so decoding is exact. No audio DSP needed. Letter gap is 3 dits, word gap is 7.
- **Only text crosses the network.** `bridge.py` reads letters off the serial port and types them into the RustDesk window. Jitter does not matter when the payload is a whole letter.
- **N1MM does the keying at the station.** In CW keyboard mode N1MM sends each letter as it arrives, out the SCU-17's DTR line, the same as its macros. N1MM keeps both COM ports, so nothing fights over them.

## Tradeoffs

- On air you get N1MM's clean timing, not your own fist.
- The signal on air runs about one letter behind what you key.
- Anything the keyer can't decode goes out as `?`.
- Only listen to the local sidetone while sending. The remote audio comes back late and will throw your sending off.

If you need your own timing on the air, you need a keyer at the station and a dedicated low latency link (RemoteRig and similar). This project is for contesting and logging where clean code is fine.

## Hardware

- Arduino Pro Micro (ATmega32U4) or a Nano
- 3.5 mm stereo jack for the paddle
- Piezo buzzer or small speaker (optional if you use computer sidetone)

| Paddle | Pin |
| --- | --- |
| Tip (dit) | D2 |
| Ring (dah) | D3 |
| Sleeve (common) | GND |
| Piezo + | D9 |
| Piezo - | GND |

The inputs use internal pullups, so no resistors are needed.

## Flashing

Arduino IDE: open `firmware/paddle_keyer/paddle_keyer.ino`, pick **Arduino Micro** or **Arduino Leonardo** for a Pro Micro (or **Arduino Nano**), choose the port, and upload.

arduino-cli:

```bash
arduino-cli core install arduino:avr
arduino-cli board list
arduino-cli compile -b arduino:avr:micro firmware/paddle_keyer
arduino-cli upload  -b arduino:avr:micro -p /dev/cu.usbmodemXXXX firmware/paddle_keyer
```

If a Pro Micro won't take the upload, short RST to GND twice quickly. That drops it into the bootloader for about 8 seconds, so start the upload right then.

To test, open a serial monitor at 115200 and key. Letters should show up as you send.

## Bridge

```bash
cd bridge
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python bridge.py --list                          # find the port
python bridge.py /dev/cu.usbmodem101 --wpm 22    # macOS
python bridge.py COM5 --wpm 22                   # Windows
python bridge.py /dev/cu.usbmodem101 --sidetone 600   # with sidetone on the speakers
```

| Option | What it does |
| --- | --- |
| `--wpm N` | Sets the keyer speed when it connects |
| `--window NAME` | Only types while the focused window or app contains NAME (default `RustDesk`) |
| `--any-window` | Skips the focus check |
| `--sidetone HZ` | Plays sidetone on the computer at HZ |
| `--volume V` | Sidetone volume, 0 to 1 (default 0.3) |
| `--list` | Lists serial ports |

The focus check stops stray letters from landing in other apps when you click away. It works on Windows and macOS. The bridge reconnects on its own if the USB gets pulled.

Computer sidetone works off key down and key up events the keyer sends over USB, so it follows the paddle with only a few ms of lag. It ramps in and out over 4 ms so it doesn't click.

On macOS, give your terminal permission under **System Settings > Privacy & Security > Accessibility** or it can't type.

## Station side (N1MM Logger+)

1. In the Configurer, set the SCU-17 **Enhanced** port to the FT-450 for CAT.
2. Set the SCU-17 **Standard** port to CW/Other with **DTR = CW**. Use RTS for PTT, or let the radio use break-in.
3. Set up the radio for external keying with the internal keyer off. The SCU-17 manual covers the FT-450D.
4. Click into the Entry window and press **Ctrl+K** to open CW keyboard mode.
5. Set N1MM's speed to match `--wpm`.

## Serial protocol

| Direction | Data |
| --- | --- |
| Keyer to PC | Decoded characters, a space at each word gap, `?` for anything it can't decode |
| Keyer to PC | `0x01` key down, `0x02` key up, only after `S1` |
| PC to keyer | `W<wpm>\n` sets speed, 5 to 50 (default 28) |
| PC to keyer | `S1\n` / `S0\n` turns key events on or off |

## Layout

```
firmware/paddle_keyer/paddle_keyer.ino   iambic keyer, sidetone, decoder
bridge/bridge.py                         serial to key presses, focus guard
bridge/requirements.txt
```
