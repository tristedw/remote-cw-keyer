// Paddle keyer + decoder for remote CW over RustDesk
// Wiring (Pro Micro / Leonardo / Nano): dit D2, dah D3, common GND, piezo D9 to GND
// Serial 115200. Sends decoded chars out.
//
// Commands in (newline terminated):
//   W<wpm>    speed, 5 to 50
//   L<n>      letter gap in tenths of a dit, 12 to 40
//   G<n>      word gap in tenths of a dit, 30 to 100
//   M<n>      memory point, % of an element before the other paddle is latched
//   X<0|1>    swap paddles
//   B<0|1>    piezo on/off
//   P<hz>     piezo pitch
//   S<0|1>    key events on/off
//   Q         report settings
//   E         save settings to EEPROM
//
// Out of band (never printable, so the bridge never types them):
//   0x01 key down, 0x02 key up (only after S1)
//   0x1E ...settings... 0x1F  reply to Q / E

#include <EEPROM.h>

const int DIT_PIN = 2;
const int DAH_PIN = 3;
const int BUZ_PIN = 9;
const int DEBOUNCE_MS = 3;

const byte EV_DOWN = 0x01;
const byte EV_UP = 0x02;
const byte FRAME_START = 0x1E;
const byte FRAME_END = 0x1F;

const uint16_t MAGIC = 0xC0DE;
const uint8_t VERSION = 2;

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
};

// textbook gaps are 30 and 70 but most people run short on a paddle,
// 26 and 50 leave room for a slightly late lever without merging letters
Settings cfg = {MAGIC, VERSION, 28, 26, 50, 50, 0, 1, 600};

bool sendEvents = false;
String code = "";
unsigned long lastEl = 0;
bool spaceSent = true;
char lastPlayed = 0;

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
  if (s.magic == MAGIC && s.version == VERSION) cfg = s;
}

void saveSettings() {
  EEPROM.put(0, cfg);  // put only writes bytes that changed
}

void report() {
  Serial.write(FRAME_START);
  Serial.print("V");
  Serial.print(VERSION);
  Serial.print(" W");
  Serial.print(cfg.wpm);
  Serial.print(" L");
  Serial.print(cfg.letterGap);
  Serial.print(" G");
  Serial.print(cfg.wordGap);
  Serial.print(" M");
  Serial.print(cfg.memPoint);
  Serial.print(" X");
  Serial.print(cfg.swap);
  Serial.print(" B");
  Serial.print(cfg.piezoOn);
  Serial.print(" P");
  Serial.print(cfg.piezoHz);
  Serial.write(FRAME_END);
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
    case 'S': sendEvents = (v == 1); break;
    case 'Q': report(); break;
    case 'E': saveSettings(); report(); break;
  }
}

void readSerial() {
  static char buf[10];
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
}

void loop() {
  readSerial();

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
    Serial.write(c ? c : '?');
    code = "";
  }

  if (!spaceSent && code.length() == 0 && idle > wordIdle) {
    Serial.write(' ');
    spaceSent = true;
  }
}
