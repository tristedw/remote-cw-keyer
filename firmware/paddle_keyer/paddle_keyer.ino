// Remote CW keyer: iambic keyer, sidetone and decoder on a Pro Micro.
//
// Plug it into any computer with RustDesk in front and it just works, no
// software needed. By default (station mode) every dit and dah goes out as a
// USB keyboard code: F17 held around a/b (dit/dah) and the gap before it in
// 10 ms units as two base 36 digits, F18 held around the speed when it changes.
// The station agent (cw-key.ps1) catches those before any window sees them and
// keys the radio with the operator's exact timing, so nothing gets decoded on
// the way. With station mode off it types the decoded letters into N1MM's Send
// CW window instead. When the bridge app is running it takes over (it can check
// which app is in front) and the keyer stops sending on its own.
//
// Wiring (Pro Micro / Leonardo): dit D2, dah D3, common GND, piezo D9 to GND
// Serial 115200.
//
// Commands in (newline terminated):
//   W<wpm>    speed, 5 to 50
//   L<n>      letter gap in tenths of a dit, 12 to 40
//   G<n>      word gap in tenths of a dit, 30 to 100
//   M<n>      memory point, % of an element before the other paddle is latched
//   X<0|1>    swap paddles
//   B<0|1>    piezo on/off
//   P<hz>     piezo pitch
//   K<0|1>    type as a USB keyboard when the bridge isn't running
//   A<0|1>    open N1MM's Send CW window (Ctrl+K) before typing, close it after
//   C<n>      close the window this many tenths of a second after the last letter
//   I<0|1>    iambic mode A (0, no paddle memory) or B (1)
//   D<ms>     debounce, 0 to 20
//   O<code>   ASCII code of the key that opens N1MM's Send CW window (107 = k)
//   N<mask>   modifiers held with it: 1 ctrl, 2 shift, 4 alt, 8 gui/cmd/win
//   Z<0|1>    press Enter to close the window after the last letter
//   Y<0|1>    station mode: send raw element codes for the station agent (1) or type letters (0)
//   J<k=v>    a station setting (mode, buffer, delay, lead, hang, ptt). held here and sent to
//             the station ahead of the next element, when RustDesk is sure to be in front
//   R         reset everything to defaults
//   H<0|1>    bridge is (1) or isn't (0) doing the typing. resets when the port closes
//   S<0|1>    key events on/off
//   T<text>   act as if <text> was just keyed (for testing)
//   Q         report settings
//   E         save settings to EEPROM
//
// Out of band (never printable, so the bridge never types them):
//   0x01 key down, 0x02 key up (only after S1)
//   0x1E ...settings... 0x1F  reply to Q / E

#include <EEPROM.h>
#include <Keyboard.h>

const int DIT_PIN = 2;
const int DAH_PIN = 3;
const int BUZ_PIN = 9;

const byte EV_DOWN = 0x01;
const byte EV_UP = 0x02;
const byte FRAME_START = 0x1E;
const byte FRAME_END = 0x1F;

const uint16_t MAGIC = 0xC0DE;
const uint8_t VERSION = 5;

struct Settings {
  uint16_t magic;
  uint8_t version;
  uint8_t wpm;
  uint8_t letterGap;  // tenths of a dit of silence that ends a letter
  uint8_t wordGap;    // tenths of a dit of silence that ends a word
  uint8_t memPoint;   // % of an element before the other paddle is remembered
  uint8_t swap;
  uint8_t piezoOn;
  uint16_t piezoHz;
  uint8_t hidOn;      // type as a keyboard when the bridge isn't running
  uint8_t autoWin;    // wrap letters in N1MM's Send CW window
  uint8_t closeAfter; // tenths of a second
  uint8_t iambicB;    // 1 = mode B with paddle memory, 0 = mode A
  uint8_t debounceMs;
  uint8_t openKey;    // ascii
  uint8_t openMods;   // 1 ctrl, 2 shift, 4 alt, 8 gui
  uint8_t closeEnter;
  uint8_t stationHid; // send raw element codes for the station agent instead of letters
};

// 30 and 65 leave room for a slightly late lever without splitting letters or calls
const Settings DEFAULTS = {MAGIC, VERSION, 28, 30, 65, 50, 0, 1, 600, 1, 1, 15, 1, 3, 'k', 1, 1, 1};
Settings cfg = DEFAULTS;

bool sendEvents = false;
bool bridgeTyping = false;
String code = "";
unsigned long lastEl = 0;
bool spaceSent = true;
char lastPlayed = 0;
extern byte stLen;  // station settings waiting, defined with the station mode code

// ---- typing as a keyboard ----
// letters queue up here so opening N1MM's window never stalls the keyer
char outBuf[64];
byte outHead = 0, outTail = 0;
enum WinState { WIN_CLOSED, WIN_OPENING, WIN_OPEN };
WinState win = WIN_CLOSED;
unsigned long winAt = 0;
unsigned long lastTyped = 0;
const unsigned long OPEN_WAIT_MS = 300;

struct M { const char* p; char c; };
const M table[] = {
  {".-",'A'},{"-...",'B'},{"-.-.",'C'},{"-..",'D'},{".",'E'},{"..-.",'F'},
  {"--.",'G'},{"....",'H'},{"..",'I'},{".---",'J'},{"-.-",'K'},{".-..",'L'},
  {"--",'M'},{"-.",'N'},{"---",'O'},{".--.",'P'},{"--.-",'Q'},{".-.",'R'},
  {"...",'S'},{"-",'T'},{"..-",'U'},{"...-",'V'},{".--",'W'},{"-..-",'X'},
  {"-.--",'Y'},{"--..",'Z'},
  {"-----",'0'},{".----",'1'},{"..---",'2'},{"...--",'3'},{"....-",'4'},
  {".....",'5'},{"-....",'6'},{"--...",'7'},{"---..",'8'},{"----.",'9'},
  {"..--..",'?'},{"-..-.",'/'},{".-.-.-",'.'},{"--..--",','},{"-...-",'='}
};
const int TABLE_LEN = sizeof(table) / sizeof(table[0]);

unsigned long ditMs() { return 1200UL / cfg.wpm; }
bool ditDown() { return digitalRead(cfg.swap ? DAH_PIN : DIT_PIN) == LOW; }
bool dahDown() { return digitalRead(cfg.swap ? DIT_PIN : DAH_PIN) == LOW; }

// a lever has to read closed for DEBOUNCE_MS before it starts an element
bool stable(bool (*down)()) {
  if (!down()) return false;
  unsigned long t = millis();
  while (millis() - t < cfg.debounceMs) {
    if (!down()) return false;
  }
  return true;
}

char decode(const String& s) {
  for (int i = 0; i < TABLE_LEN; i++) {
    if (s == table[i].p) return table[i].c;
  }
  return 0;
}

void loadSettings() {
  // older layouts are a prefix of this one, so keep whatever they had and
  // let the newer fields fall back to defaults
  uint16_t magic;
  uint8_t version;
  EEPROM.get(0, magic);
  EEPROM.get(2, version);
  if (magic != MAGIC) return;
  size_t len = 0;
  if (version == 2) len = offsetof(Settings, hidOn);
  else if (version == 3) len = offsetof(Settings, iambicB);
  else if (version == 4) len = offsetof(Settings, stationHid);
  else if (version == VERSION) len = sizeof(Settings);
  if (!len) return;
  uint8_t* p = (uint8_t*)&cfg;
  for (size_t i = 0; i < len; i++) p[i] = EEPROM.read(i);
  cfg.version = VERSION;
}

void saveSettings() {
  EEPROM.put(0, cfg);  // put only writes bytes that changed
}

void report() {
  Serial.write(FRAME_START);
  Serial.print("V"); Serial.print(VERSION);
  Serial.print(" W"); Serial.print(cfg.wpm);
  Serial.print(" L"); Serial.print(cfg.letterGap);
  Serial.print(" G"); Serial.print(cfg.wordGap);
  Serial.print(" M"); Serial.print(cfg.memPoint);
  Serial.print(" X"); Serial.print(cfg.swap);
  Serial.print(" B"); Serial.print(cfg.piezoOn);
  Serial.print(" P"); Serial.print(cfg.piezoHz);
  Serial.print(" K"); Serial.print(cfg.hidOn);
  Serial.print(" A"); Serial.print(cfg.autoWin);
  Serial.print(" C"); Serial.print(cfg.closeAfter);
  Serial.print(" I"); Serial.print(cfg.iambicB);
  Serial.print(" D"); Serial.print(cfg.debounceMs);
  Serial.print(" O"); Serial.print(cfg.openKey);
  Serial.print(" N"); Serial.print(cfg.openMods);
  Serial.print(" Z"); Serial.print(cfg.closeEnter);
  Serial.print(" Y"); Serial.print(cfg.stationHid);
  Serial.print(" J"); Serial.print(stLen);
  Serial.write(FRAME_END);
}

bool hidActive() {
  return cfg.hidOn && !bridgeTyping;
}

// ---- station mode: raw elements as keyboard codes ----
unsigned long lastKeyUp = 0;
unsigned long gapBefore = 0;
uint8_t sentWpm = 0;
const char B36[] = "0123456789abcdefghijklmnopqrstuvwxyz";

// station settings waiting to go out, "k=v;k=v;"
char stPend[96];
byte stLen = 0;

void queueStation(const char* kv) {
  byte n = strlen(kv);
  if (n == 0 || stLen + n + 1 >= sizeof(stPend)) return;
  memcpy(stPend + stLen, kv, n);
  stLen += n;
  stPend[stLen++] = ';';
  stPend[stLen] = 0;
}

// F16 held around each "k=v"
void flushStation() {
  byte start = 0;
  for (byte i = 0; i < stLen; i++) {
    if (stPend[i] != ';') continue;
    Keyboard.press(KEY_F16);
    for (byte j = start; j < i; j++) Keyboard.write(stPend[j]);
    Keyboard.release(KEY_F16);
    start = i + 1;
  }
  stLen = 0;
  stPend[0] = 0;
}

bool stationActive() {
  return hidActive() && cfg.stationHid;
}

// about 10 ms of USB reports, sent inside the dit gap after the element
void sendElementCode(char e, unsigned long gapMs) {
  if (stLen) flushStation();
  if (cfg.wpm != sentWpm) {
    Keyboard.press(KEY_F18);
    if (cfg.wpm >= 10) Keyboard.write('0' + cfg.wpm / 10);
    Keyboard.write('0' + cfg.wpm % 10);
    Keyboard.release(KEY_F18);
    sentWpm = cfg.wpm;
  }
  unsigned int g = (gapMs + 5) / 10;
  if (g > 1295) g = 1295;
  Keyboard.press(KEY_F17);
  Keyboard.write(e == '-' ? 'b' : 'a');
  Keyboard.write(B36[g / 36]);
  Keyboard.write(B36[g % 36]);
  Keyboard.release(KEY_F17);
}

void queueChar(char c) {
  byte next = (outHead + 1) % sizeof(outBuf);
  if (next == outTail) return;  // full, drop rather than block the keyer
  outBuf[outHead] = c;
  outHead = next;
}

// called between elements. never blocks for long.
void serviceKeyboard() {
  if (!hidActive()) {
    outHead = outTail = 0;
    win = WIN_CLOSED;
    return;
  }

  unsigned long now = millis();

  if (outHead != outTail) {
    if (cfg.autoWin && win == WIN_CLOSED) {
      if (outBuf[outTail] == ' ') {  // nothing to send yet
        outTail = (outTail + 1) % sizeof(outBuf);
        return;
      }
      if (cfg.openMods & 1) Keyboard.press(KEY_LEFT_CTRL);
      if (cfg.openMods & 2) Keyboard.press(KEY_LEFT_SHIFT);
      if (cfg.openMods & 4) Keyboard.press(KEY_LEFT_ALT);
      if (cfg.openMods & 8) Keyboard.press(KEY_LEFT_GUI);
      Keyboard.press(cfg.openKey);
      Keyboard.releaseAll();
      win = WIN_OPENING;
      winAt = now;
      return;
    }
    if (win == WIN_OPENING && now - winAt < OPEN_WAIT_MS) return;
    if (win == WIN_OPENING) win = WIN_OPEN;

    char c = outBuf[outTail];
    outTail = (outTail + 1) % sizeof(outBuf);
    if (c >= 'A' && c <= 'Z') c = c - 'A' + 'a';
    Keyboard.write(c);
    lastTyped = now;
    return;
  }

  // Enter closes Send CW and lets whatever is queued finish going out
  if (win == WIN_OPEN && now - lastTyped > (unsigned long)cfg.closeAfter * 100) {
    if (cfg.closeEnter) Keyboard.write(KEY_RETURN);
    win = WIN_CLOSED;
  }
}

void emit(char c) {
  Serial.write(c);
  if (hidActive() && !cfg.stationHid) queueChar(c);
}

// watch the opposite paddle while an element or gap is playing (iambic memory)
void latch(char e, char& mem) {
  if (e == '.' && dahDown()) mem = '-';
  if (e == '-' && ditDown()) mem = '.';
}

void keyDown() {
  gapBefore = lastKeyUp ? millis() - lastKeyUp : 999999UL;
  if (cfg.piezoOn) tone(BUZ_PIN, cfg.piezoHz);
  if (sendEvents) Serial.write(EV_DOWN);
}

void keyUp() {
  lastKeyUp = millis();
  noTone(BUZ_PIN);
  if (sendEvents) Serial.write(EV_UP);
}

char sendEl(char e) {
  char mem = 0;
  unsigned long len = (e == '.') ? ditMs() : ditMs() * 3;
  unsigned long arm = len * cfg.memPoint / 100;

  keyDown();
  unsigned long t = millis();
  while (millis() - t < len) {
    if (cfg.iambicB && millis() - t >= arm) latch(e, mem);
  }
  keyUp();

  t = millis();
  if (stationActive()) sendElementCode(e, gapBefore);
  while (millis() - t < ditMs()) {
    if (cfg.iambicB) latch(e, mem);
  }

  code += e;
  lastEl = millis();
  spaceSent = false;
  return mem;
}

void handleCmd(char* buf) {
  char c = toupper(buf[0]);
  long v = atol(buf + 1);
  switch (c) {
    case 'W': if (v >= 5 && v <= 50) cfg.wpm = v; break;
    case 'L': if (v >= 12 && v <= 40) cfg.letterGap = v; break;
    case 'G': if (v >= 30 && v <= 100) cfg.wordGap = v; break;
    case 'M': if (v >= 0 && v <= 100) cfg.memPoint = v; break;
    case 'X': cfg.swap = (v == 1); break;
    case 'B': cfg.piezoOn = (v == 1); break;
    case 'P': if (v >= 300 && v <= 1200) cfg.piezoHz = v; break;
    case 'K': cfg.hidOn = (v == 1); break;
    case 'A': cfg.autoWin = (v == 1); break;
    case 'C': if (v >= 5 && v <= 100) cfg.closeAfter = v; break;
    case 'I': cfg.iambicB = (v == 1); break;
    case 'D': if (v >= 0 && v <= 20) cfg.debounceMs = v; break;
    case 'O': if (v >= 33 && v <= 126) cfg.openKey = v; break;
    case 'N': if (v >= 0 && v <= 15) cfg.openMods = v; break;
    case 'Z': cfg.closeEnter = (v == 1); break;
    case 'Y': cfg.stationHid = (v == 1); break;
    case 'J': queueStation(buf + 1); Serial.write(FRAME_START); Serial.print("J"); Serial.print(stLen); Serial.write(FRAME_END); break;
    case 'R': cfg = DEFAULTS; saveSettings(); report(); break;
    case 'H': bridgeTyping = (v == 1); break;
    case 'S': sendEvents = (v == 1); break;
    case 'T': for (char* p = buf + 1; *p; p++) emit(toupper(*p)); break;
    case 'Q': report(); break;
    case 'E': saveSettings(); report(); break;
  }
}

void readSerial() {
  static char buf[40];
  static byte n = 0;
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      buf[n] = 0;
      if (n > 0) handleCmd(buf);
      n = 0;
    } else if (n < sizeof(buf) - 1) {
      buf[n++] = c;
    }
  }
}

void setup() {
  pinMode(DIT_PIN, INPUT_PULLUP);
  pinMode(DAH_PIN, INPUT_PULLUP);
  pinMode(BUZ_PIN, OUTPUT);
  loadSettings();
  Serial.begin(115200);
  Keyboard.begin();
}

void loop() {
  readSerial();

  // the bridge's claim on typing ends when it closes the port
  if (bridgeTyping && !Serial) {
    bridgeTyping = false;
    sendEvents = false;
  }

  char next = 0;
  bool dit = stable(ditDown);
  bool dah = stable(dahDown);
  if (dit && dah) next = (lastPlayed == '.') ? '-' : '.';
  else if (dit) next = '.';
  else if (dah) next = '-';

  while (next) {
    lastPlayed = next;
    next = sendEl(next);
  }

  // idle is counted from the end of the 1 dit gap after the last element,
  // so take that dit off the thresholds
  unsigned long idle = millis() - lastEl;
  unsigned long letterIdle = ditMs() * (cfg.letterGap - 10) / 10;
  unsigned long wordIdle = ditMs() * (cfg.wordGap - 10) / 10;

  if (code.length() && idle > letterIdle) {
    char c = decode(code);
    emit(c ? c : '?');
    code = "";
  }

  if (!spaceSent && code.length() == 0 && idle > wordIdle) {
    emit(' ');
    spaceSent = true;
  }

  serviceKeyboard();
}
