# Remote CW Keyer

Key a remote station with a real paddle over RustDesk. Built for a Yaesu FT-450D on a Yaesu SCU-17 with N1MM Logger+ on the Windows PC at the station.

Plug the keyer into any computer, open RustDesk to the station and send. Nothing to install on the computer you're sitting at.

Settings page: [tristedw.ca/remote-cw-keyer](https://tristedw.ca/remote-cw-keyer/) (mirror at [tristedw.github.io/remote-cw-keyer](https://tristedw.github.io/remote-cw-keyer/))

Made by Tristan Edwards, VE7TXK.

## How it works

```
paddle -> Pro Micro (iambic keyer)
       -> USB keyboard codes, one per dit/dah with the gap before it
       -> RustDesk
       -> cw-key.ps1 on the station (catches the codes, replays the timing)
       -> SCU-17 DTR (CW) and RTS (PTT) -> FT-450D
```

RustDesk adds 20 to 80 ms of jitter per key event and a dit at 28 wpm is 43 ms, so the timing can't ride on when the keys arrive. Instead the keyer measures each element and the gap before it and sends those numbers. The station agent plays them back a fixed buffer behind (300 ms default), so what goes out on air is your own fist with the jitter taken out. Nothing gets decoded on the way.

- **Keyer:** Arduino Pro Micro reads the paddle, does iambic A/B with paddle memory and debounce, drives a piezo and keeps its settings in EEPROM.
- **Over the link:** each element is `F17` held around `a` (dit) or `b` (dah) plus the gap before it in 10 ms units as two base 36 digits. Speed changes go as `F18` around the wpm, station settings as `F16` around `key=value`.
- **Station agent:** a low level keyboard hook on the station that only acts on injected keys (what RustDesk sends), swallows the codes so no window sees them, and keys CW and PTT on the SCU-17.
- **Settings page:** a static page that talks to the keyer over Web Serial. Live LED, tape and raw dits/dahs, sidetone through the computer speakers, every keyer setting, and the station settings.

## Settings page

Chrome or Edge on a computer (Web Serial). Press **Connect** and pick the keyer's port.

- Keyer settings save to the keyer's EEPROM, so the page doesn't need to stay open for keying.
- Leave the tab open if you want sidetone through the speakers. It plays straight off the keyer's key down/up events.
- Station settings (mode, buffer, letter buffer, PTT lead, PTT hang) are queued in the keyer and go out ahead of the next element, so key once with RustDesk focused after changing them.

## Station side

Lives in `C:\cw` on the station PC. Everything starts from the Startup folder when the 450d account logs in.

| Script | What it does |
| --- | --- |
| `cw-key.ps1` | Keyboard hook for the F16/F17/F18/F19 codes, replays elements on the SCU-17 (COM4), PTT around CW, mirrors N1MM's CW/PTT port (COM11 to COM10) to the SCU-17. Log `C:\cw\cw-key.log`, settings `C:\cw\cw-key.json` |
| `cat-split.ps1` | Shares the radio CAT port (COM3, 38400 8N2, RTS high) with N1MM (COM5/COM6) and PCC-450D (COM7/COM8) through com0com pairs. 120 s TX timeout. VOX is off. Log `C:\cw\cat-split.log` |
| `rotor\rotor-server.ps1` | Rotor controller on COM9, web page on `http://localhost:8450/` |
| `open-station.vbs` | The **Station** desktop icon. Opens N1MM, PCC-450D and the rotor page, skipping anything already running |

Station modes:

| Mode | Plays |
| --- | --- |
| `r` raw (default) | Every element with your timing, buffer ms behind |
| `w` words | Waits for a word gap, then sends the word |
| `l` letters | Sends each letter after the letter buffer |

N1MM setup: radio on COM5, CW/PTT on COM11 with DTR = CW and RTS = PTT. RustDesk keyboard mode on the client: Map, or the F keys may not get through.

## Hardware

- Arduino Pro Micro (ATmega32U4)
- 3.5 mm stereo jack for the paddle
- Piezo buzzer (optional)

| Paddle | Pin |
| --- | --- |
| Tip (dit) | D2 |
| Ring (dah) | D3 |
| Sleeve (common) | GND |
| Piezo + | D9 |
| Piezo - | GND |

Inputs use internal pullups, no resistors.

## Flashing

```bash
arduino-cli core install arduino:avr
arduino-cli lib install Keyboard
arduino-cli compile -b arduino:avr:micro firmware/paddle_keyer
arduino-cli upload  -b arduino:avr:micro -p /dev/cu.usbmodemXXXX firmware/paddle_keyer
```

If it won't take the upload, short RST to GND twice quickly and upload within 8 seconds.

## Serial protocol

115200 baud, commands end with a newline.

| Command | Does |
| --- | --- |
| `W<wpm>` | Speed, 5 to 50 |
| `M<pct>` | Paddle memory point |
| `I<0/1>` | Iambic A / B |
| `D<ms>` | Debounce, 0 to 20 |
| `X<0/1>` | Swap paddles |
| `B<0/1>`, `P<hz>` | Piezo on, pitch 300 to 1200 |
| `K<0/1>` | Send over USB at all |
| `Y<0/1>` | Raw elements for the station agent (1) or type decoded letters into N1MM's Send CW window (0) |
| `J<key=value>` | Queue a station setting: `mode`, `buffer`, `delay`, `lead`, `hang`, `ptt` |
| `L`, `G` | Letter and word gap in tenths of a dit, only used for letter typing mode |
| `A`, `C`, `O`, `N`, `Z` | N1MM Send CW window handling for letter typing mode |
| `S<0/1>` | Key down/up events on serial |
| `T<text>` | Act as if text was keyed |
| `Q` | Report settings |
| `E` | Save to EEPROM |
| `R` | Reset to defaults |

Out of band from the keyer: `0x01` key down, `0x02` key up (after `S1`), and `0x1E ... 0x1F` around a settings report like `V5 W28 L30 G65 M50 X0 B1 P600 K1 ... Y1 J0`.

## Layout

```
firmware/paddle_keyer/paddle_keyer.ino   keyer firmware
docs/index.html                          settings page (GitHub Pages, also on tristedw.ca)
bridge/                                  old Mac bridge app, not needed anymore
```
