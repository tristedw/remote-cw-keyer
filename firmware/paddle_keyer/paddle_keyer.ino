// Remote CW keyer: iambic keyer, sidetone and decoder on a Pro Micro.
//
// Plug it into any computer and it types what you send as a USB keyboard, so
// with RustDesk in front and N1MM on the far end it just works. No software
// needed. When the bridge app is running it takes over the typing (it can check
// which app is in front) and the keyer stops typing on its own.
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
const int DEBOUNCE_MS = 3;

const byte EV_DOWN = 0x01;
const byte EV_UP = 0x02;
const byte FRAME_START = 0x1E;
const byte FRAME_END = 0x1F;

const uint16_t MAGIC = 0xC0DE;
const uint8_t VERSION = 3;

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
};

// 26 and 50 leave room for a slightly late lever without merging letters
Settings cfg = {MAGIC, VERSION, 28, 26, 50, 50, 0, 1, 600, 1, 1, 15};

bool sendEvents = false;
bool bridgeTyping = false;
String code = "";
unsigned long lastEl = 0;
bool spaceSent = true;
char lastPlayed = 0;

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
  while (millis() - t < DEBOUNCE_MS) {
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
  Settings s;
  EEPROM.get(0, s);
  if (s.magic == MAGIC && s.version == VERSION) {
    cfg = s;
  } else if (s.magic == MAGIC && s.version == 2) {
    // keep what was set on the older firmware, new fields get defaults
    cfg.wpm = s.wpm;
    cfg.letterGap = s.letterGap;
    cfg.wordGap = s.wordGap;
    cfg.memPoint = s.memPoint;
    cfg.swap = s.swap;
    cfg.piezoOn = s.piezoOn;
    cfg.piezoHz = s.piezoHz;
  }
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
  Serial.write(FRAME_END);
}

bool hidActive() {
  return cfg.hidOn && !bridgeTyping;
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
      Keyboard.press(KEY_LEFT_CTRL);
      Keyboard.press('k');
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
    Keyboard.write(KEY_RETURN);
    win = WIN_CLOSED;
  }
}

void emit(char c) {
  Serial.write(c);
  if (hidActive()) queueChar(c);
}

// watch the opposite paddle while an element or gap is playing (iambic memory)
void latch(char e, char& mem) {
  if (e == '.' && dahDown()) mem = '-';
  if (e == '-' && ditDown()) mem = '.';
}

void keyDown() {
  if (cfg.piezoOn) tone(BUZ_PIN, cfg.piezoHz);
  if (sendEvents) Serial.write(EV_DOWN);
}

void keyUp() {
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
    if (millis() - t >= arm) latch(e, mem);
  }
  keyUp();

  t = millis();
  while (millis() - t < ditMs()) latch(e, mem);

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
