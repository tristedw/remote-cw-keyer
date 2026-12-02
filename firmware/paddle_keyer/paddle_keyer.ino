// Paddle keyer + decoder for remote CW over RustDesk
// Wiring (Pro Micro / Leonardo / Nano): dit D2, dah D3, common GND, piezo D9 to GND
// Serial 115200. Sends decoded chars out. Accepts "W<wpm>\n" to set speed.

const int DIT_PIN = 2;
const int DAH_PIN = 3;
const int BUZ_PIN = 9;
const int TONE_HZ = 600;

int wpm = 20;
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

unsigned long ditMs() { return 1200UL / wpm; }
bool ditDown() { return digitalRead(DIT_PIN) == LOW; }
bool dahDown() { return digitalRead(DAH_PIN) == LOW; }

char decode(const String& s) {
  for (int i = 0; i < TABLE_LEN; i++) {
    if (s == table[i].p) return table[i].c;
  }
  return 0;
}

// watch the opposite paddle while an element or gap is playing (iambic memory)
void latch(char e, char& mem) {
  if (e == '.' && dahDown()) mem = '-';
  if (e == '-' && ditDown()) mem = '.';
}

char sendEl(char e) {
  char mem = 0;
  unsigned long len = (e == '.') ? ditMs() : ditMs() * 3;

  tone(BUZ_PIN, TONE_HZ);
  unsigned long t = millis();
  while (millis() - t < len) latch(e, mem);
  noTone(BUZ_PIN);

  t = millis();
  while (millis() - t < ditMs()) latch(e, mem);

  code += e;
  lastEl = millis();
  spaceSent = false;
  return mem;
}

void readSerial() {
  static char buf[8];
  static byte n = 0;
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      buf[n] = 0;
      if (n > 1 && (buf[0] == 'W' || buf[0] == 'w')) {
        int v = atoi(buf + 1);
        if (v >= 5 && v <= 50) wpm = v;
      }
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
  Serial.begin(115200);
}

void loop() {
  readSerial();

  char next = 0;
  if (ditDown() && dahDown()) next = (lastPlayed == '.') ? '-' : '.';
  else if (ditDown()) next = '.';
  else if (dahDown()) next = '-';

  while (next) {
    lastPlayed = next;
    next = sendEl(next);
  }

  unsigned long idle = millis() - lastEl;

  // 1 dit gap already played after the element, so 2 more = letter gap
  if (code.length() && idle > ditMs() * 2) {
    char c = decode(code);
    Serial.write(c ? c : '?');
    code = "";
  }

  // 7 dit word gap
  if (!spaceSent && code.length() == 0 && idle > ditMs() * 6) {
    Serial.write(' ');
    spaceSent = true;
  }
}
