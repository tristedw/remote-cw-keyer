# Remote CW Keyer

Send CW with a real paddle into a remote ham station over RustDesk. Built to key a Yaesu FT-450D through a Yaesu SCU-17 and N1MM Logger+ on a Windows box at the station, from a Mac anywhere else.

Made by Tristan Edwards, VE7TXK.

## The problem

The easy idea is to turn the paddle into key presses and push them through remote desktop. That falls apart fast. RustDesk adds 20 to 80 ms of jitter to every key event, and at 28 wpm a dit is only 43 ms long. Raw paddle timing sent over a remote desktop link turns into garbage on the air.

## How it works

Do the keying at the operator's end and only send finished letters across the link.

```
paddle -> Pro Micro (iambic keyer + sidetone + decode)
       -> USB serial -> bridge.py -> key presses
       -> RustDesk -> N1MM Send CW (opened and closed for you)
       -> SCU-17 DTR -> FT-450D
```

- **Plug in and go.** The Pro Micro also shows up as a USB keyboard, so on any computer it types what you send into whatever window is in front, with no software installed. When the bridge app is running it takes over the typing and adds the panel, computer sidetone and a check that RustDesk is in front.
- **Keyer runs on the client.** An Arduino Pro Micro reads the paddle and does iambic keying with paddle memory and debounce. Settings live in its EEPROM.
- **It decodes as you send.** The keyer knows every element it played, so decoding is exact. No audio DSP.
- **Only text crosses the network.** The bridge types letters into the RustDesk window. Jitter does not matter when the payload is a whole letter.
- **N1MM stays normal.** When you start keying the bridge opens N1MM's Send CW window (Ctrl+K), types into it, and presses Enter 1.5 s after you stop. Enter closes the window without cutting off what is still going out.
- **Sidetone with no network delay**, from a piezo on the keyer or from the computer speakers, keyed by events the keyer sends over USB.
- **Control panel** at `http://127.0.0.1:7373` with a live tape of your keying, the decoded text, and every setting.

## Tradeoffs

- On air you get N1MM's clean timing, not your own fist.
- The signal on air runs about one letter behind what you key.
- Anything the keyer can't decode goes out as `?`.
- Listen to the local sidetone while sending, not the remote audio.
- Mac speaker sidetone runs about 25 ms behind (CoreAudio output latency). The piezo has none.

## Hardware

- Arduino Pro Micro (ATmega32U4) or a Nano
- 3.5 mm stereo jack for the paddle
- Piezo buzzer (optional with computer sidetone)

| Paddle | Pin |
| --- | --- |
| Tip (dit) | D2 |
| Ring (dah) | D3 |
| Sleeve (common) | GND |
| Piezo + | D9 |
| Piezo - | GND |

Inputs use internal pullups, no resistors needed.

## Flashing

```bash
arduino-cli core install arduino:avr
arduino-cli compile -b arduino:avr:micro firmware/paddle_keyer
arduino-cli upload  -b arduino:avr:micro -p /dev/cu.usbmodemXXXX firmware/paddle_keyer
```

If a Pro Micro won't take the upload, short RST to GND twice quickly and upload within 8 seconds.

## Running the bridge

```bash
cd bridge
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python bridge.py           # finds the keyer, panel on :7373
```

Or double click `bridge/run-keyer.command`.

To have it run in the background all the time and pick the keyer up whenever it's plugged in:

```bash
bridge/install-agent.sh
```

Then allow Python under **System Settings > Privacy & Security > Accessibility** (macOS asks on first run). Until it's allowed the bridge leaves the typing to the keyer, so sending still works.

The first time the keyer is plugged into a Mac, Keyboard Setup Assistant opens because macOS sees a new keyboard. Quit it, it only asks once.

| Option | What it does |
| --- | --- |
| `--open-ui` | Open the panel when the keyer plugs in |
| `--wpm N`, `--letter-gap DITS`, `--word-gap DITS`, `--memory PCT` | Override keyer settings on connect |
| `--debug` | Print elements, gaps and decoded letters |
| `--list` | List serial ports |

Everything else is set in the panel: speed, letter and word gap, paddle memory, swap paddles, piezo and computer sidetone, which app letters go to, and the N1MM auto window.

## Settings worth knowing

- **Letter gap (default 2.6 dits).** The silence that ends a letter. Too low and a late lever splits W into A + T. Too high and letters run together.
- **Paddle memory (default 50%).** How far into an element the other lever starts to count. Raise it if you get extra dits or dahs.
- **Only type into RustDesk.** Letters are held back unless RustDesk is in front, so nothing lands in the wrong app.

## Mac keyboard details

Two things that broke over RustDesk's Map mode and how the bridge handles them:

- pynput can resolve digits to the numeric keypad. RustDesk passes those through as keypad keys and with NumLock off on the far end `7` becomes Home. The bridge sends main keyboard key codes for digits and punctuation.
- RustDesk tracks Control from macOS flags-changed events, so a Control held through pynput never arrives. Ctrl+K is posted with Quartz events directly.

## Station side

- N1MM: radio on the CAT port, CW on the SCU-17 Standard port with DTR = CW, CW speed matched to the keyer.
- RustDesk keyboard mode: Map.
- Sharing CAT with other software (PCC-450D etc): com0com pairs plus hub4com with `--create-filter=pinmap:--rts=on --dtr=on` on the radio port. The FT-450D ignores CAT unless RTS is high.

## Serial protocol

| Direction | Data |
| --- | --- |
| Keyer to PC | Decoded characters, a space at each word gap, `?` for anything it can't decode |
| Keyer to PC | `0x01` key down, `0x02` key up, only after `S1` |
| Keyer to PC | `0x1E` settings report `0x1F`, e.g. `V3 W28 L26 G50 M50 X0 B1 P600 K1 A1 C15` |
| PC to keyer | `W` wpm, `L` letter gap, `G` word gap (tenths of a dit), `M` memory %, `X` swap, `B` piezo on, `P` piezo Hz, `K` keyboard typing, `A` N1MM auto window, `C` close delay, `H` bridge is typing, `S` events, `T` test text, `Q` report, `E` save |

## Layout

```
firmware/paddle_keyer/paddle_keyer.ino   keyer, sidetone, decoder, settings in EEPROM
bridge/bridge.py                         serial to key presses, sidetone, N1MM auto window, panel server
bridge/panel.html                        control panel
bridge/run-keyer.command                 double click launcher
bridge/install-agent.sh                  background login agent
```
