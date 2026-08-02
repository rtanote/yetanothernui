#include <Arduino.h>
#include <bluefruit.h>

// D0 and A0 are the same physical pin - used in time division
const int LUX_PIN = A0;   // analog read (light sensor)
const int IR_PIN  = 0;    // digital output (IR LED, Arduino pin number)

// NEC codes for the ceiling light
const uint8_t IR_ADDR = 0x00;
const uint8_t CMD_ON  = 0x5E;
const uint8_t CMD_OFF = 0x4A;

BLEUart bleuart;
int minVal = 1023;
int maxVal = 0;

// =====================================================================
// IR transmission via nRF52840 hardware PWM (NRF_PWM1, EasyDMA driven)
//
// Carrier: 16MHz / 421 = 38.005 kHz
// One sequence entry = one carrier period (26.3 us)
//
// Polarity: bit15 = 1 means "output HIGH for <value> ticks, then LOW"
// (matches Adafruit core HardwarePWM usage). If the "test" command
// shows inverted behavior, set IR_POL_BIT to 0x0000.
// =====================================================================

#define NEC_TOP     421
#define IR_POL_BIT  0x8000
#define DUTY_MARK   ((uint16_t)(126 | IR_POL_BIT))  // 30% high
#define DUTY_SPACE  ((uint16_t)(0   | IR_POL_BIT))  // always low

// Worst case frame + trailing pad: ~3255 + 80 entries. 3400 for margin.
static uint16_t ir_seq[3400];
static uint32_t ir_seqlen = 0;

static void irAppendUs(uint32_t us, bool mark) {
    uint32_t cycles = (us * 38 + 500) / 1000;
    while (cycles-- && ir_seqlen < (sizeof(ir_seq) / sizeof(ir_seq[0]))) {
        ir_seq[ir_seqlen++] = mark ? DUTY_MARK : DUTY_SPACE;
    }
}

static void irBuildNEC(uint8_t address, uint8_t command) {
    ir_seqlen = 0;

    // Leader: 9ms mark, 4.5ms space
    irAppendUs(9000, true);
    irAppendUs(4500, false);

    // 32-bit data, LSB first: addr, ~addr, cmd, ~cmd
    uint32_t data = (uint32_t)address |
                    ((uint32_t)(~address & 0xFF) << 8) |
                    ((uint32_t)command << 16) |
                    ((uint32_t)(~command & 0xFF) << 24);

    for (int i = 0; i < 32; i++) {
        irAppendUs(560, true);
        irAppendUs((data & (1UL << i)) ? 1690 : 560, false);
    }

    irAppendUs(560, true);   // stop bit

    // IMPORTANT: trailing space padding (~2ms).
    // 1) Guards the stop bit against SEQEND early-fire truncation.
    // 2) Ensures the value that repeats after sequence end is LOW.
    irAppendUs(2000, false);
}

// Play current ir_seq buffer once on IR_PIN
static void irPlaySequence() {
    uint32_t nrf_pin = g_ADigitalPinMap[IR_PIN];

    // Release the pin from SAADC completely
    // (analogRead leaves CH[0].PSELP/PSELN connected to AIN0)
    NRF_SAADC->ENABLE = 0;
    for (int i = 0; i < 8; i++) {
        NRF_SAADC->CH[i].PSELP = SAADC_CH_PSELP_PSELP_NC;
        NRF_SAADC->CH[i].PSELN = SAADC_CH_PSELN_PSELN_NC;
    }
    // Force the pin back to digital output mode
    // (analogRead leaves it in analog mode, which blocks PWM output)
    nrf_gpio_cfg_output(nrf_pin);
    nrf_gpio_pin_clear(nrf_pin);

    pinMode(IR_PIN, OUTPUT);
    digitalWrite(IR_PIN, LOW);

    // Configure while disabled
    NRF_PWM1->ENABLE      = PWM_ENABLE_ENABLE_Disabled;
    NRF_PWM1->PSEL.OUT[0] = nrf_pin;
    NRF_PWM1->PSEL.OUT[1] = 0xFFFFFFFF;
    NRF_PWM1->PSEL.OUT[2] = 0xFFFFFFFF;
    NRF_PWM1->PSEL.OUT[3] = 0xFFFFFFFF;
    NRF_PWM1->MODE        = PWM_MODE_UPDOWN_Up;
    NRF_PWM1->PRESCALER   = PWM_PRESCALER_PRESCALER_DIV_1;  // 16 MHz
    NRF_PWM1->COUNTERTOP  = NEC_TOP;
    NRF_PWM1->LOOP        = 0;
    NRF_PWM1->DECODER     = (PWM_DECODER_LOAD_Common << PWM_DECODER_LOAD_Pos) |
                            (PWM_DECODER_MODE_RefreshCount << PWM_DECODER_MODE_Pos);
    NRF_PWM1->SEQ[0].PTR      = (uint32_t)ir_seq;
    NRF_PWM1->SEQ[0].CNT      = ir_seqlen;
    NRF_PWM1->SEQ[0].REFRESH  = 0;
    NRF_PWM1->SEQ[0].ENDDELAY = 0;

    NRF_PWM1->ENABLE = PWM_ENABLE_ENABLE_Enabled;

    NRF_PWM1->EVENTS_SEQEND[0] = 0;
    NRF_PWM1->EVENTS_STOPPED   = 0;
    NRF_PWM1->TASKS_SEQSTART[0] = 1;

    // Wait for sequence end (frame ~70ms + pad; timeout 300ms)
    uint32_t t0 = millis();
    while (NRF_PWM1->EVENTS_SEQEND[0] == 0 && (millis() - t0) < 300) {}

    // Small grace so the trailing pad finishes playing
    delay(5);

    NRF_PWM1->TASKS_STOP = 1;
    t0 = millis();
    while (NRF_PWM1->EVENTS_STOPPED == 0 && (millis() - t0) < 50) {}

    NRF_PWM1->ENABLE = PWM_ENABLE_ENABLE_Disabled;
    NRF_PWM1->PSEL.OUT[0] = 0xFFFFFFFF;

    // Return shared pin to input for lux sensing
    pinMode(LUX_PIN, INPUT);
}

void sendIRCommand(uint8_t command) {
    digitalWrite(LED_BLUE, LOW);

    irBuildNEC(IR_ADDR, command);
    irPlaySequence();
    delay(100);
    irPlaySequence();   // send twice for reliability

    digitalWrite(LED_BLUE, HIGH);
}

// Polarity self test: 1s carrier ON (should glow on camera), 1s OFF (dark)
void irPolarityTest() {
    digitalWrite(LED_BLUE, LOW);

    // 1 second of continuous 30% carrier
    ir_seqlen = 0;
    irAppendUs(50000, true);   // 50ms mark, played 20 times below
    for (int i = 0; i < 20; i++) irPlaySequence();

    // 1 second of space (LED must be completely dark)
    ir_seqlen = 0;
    irAppendUs(50000, false);
    for (int i = 0; i < 20; i++) irPlaySequence();

    digitalWrite(LED_BLUE, HIGH);
}

// ---------- BLE command handling ----------
void handleBLECommand() {
    if (!bleuart.available()) return;

    char buf[16];
    int len = bleuart.read((uint8_t*)buf, sizeof(buf) - 1);
    if (len <= 0) return;
    buf[len] = '\0';

    while (len > 0 && (buf[len-1] == '\r' || buf[len-1] == '\n' || buf[len-1] == ' ')) {
        buf[--len] = '\0';
    }

    String cmd = String(buf);
    cmd.toLowerCase();

    Serial.print("BLE cmd: [");
    Serial.print(cmd);
    Serial.println("]");

    if (cmd == "on") {
        sendIRCommand(CMD_ON);
        bleuart.write("OK:on\r\n");
        Serial.println("IR sent: ON (0x5E)");
    } else if (cmd == "off") {
        sendIRCommand(CMD_OFF);
        bleuart.write("OK:off\r\n");
        Serial.println("IR sent: OFF (0x4A)");
    } else if (cmd == "test") {
        bleuart.write("TEST:1s glow, 1s dark\r\n");
        Serial.println("Polarity test: 1s carrier, 1s dark");
        irPolarityTest();
        bleuart.write("TEST:done\r\n");
    } else {
        bleuart.write("ERR:unknown\r\n");
        Serial.println("Unknown command");
    }
}

void setup() {
    Serial.begin(9600);

    pinMode(LED_RED, OUTPUT);
    pinMode(LED_GREEN, OUTPUT);
    pinMode(LED_BLUE, OUTPUT);
    digitalWrite(LED_RED, HIGH);
    digitalWrite(LED_GREEN, HIGH);
    digitalWrite(LED_BLUE, HIGH);

    for (int i = 0; i < 3; i++) {
        digitalWrite(LED_RED, LOW);
        delay(100);
        digitalWrite(LED_RED, HIGH);
        delay(100);
    }

    pinMode(LUX_PIN, INPUT);

    // TEST: HW-PWM version, before BLE starts
    delay(2000);
    sendIRCommand(CMD_OFF);


    Bluefruit.begin();
    Bluefruit.setTxPower(4);
    Bluefruit.setName("XIAO-Lux");

    bleuart.begin();

    Bluefruit.Advertising.addFlags(BLE_GAP_ADV_FLAGS_LE_ONLY_GENERAL_DISC_MODE);
    Bluefruit.Advertising.addTxPower();
    Bluefruit.Advertising.addService(bleuart);
    Bluefruit.Advertising.addName();
    Bluefruit.Advertising.restartOnDisconnect(true);
    Bluefruit.Advertising.setInterval(32, 244);
    Bluefruit.Advertising.setFastTimeout(30);
    Bluefruit.Advertising.start(0);

    // ---- STEP 2: BLE起動後 → 照明ONになるはず ----
    delay(5000);
    sendIRCommand(CMD_ON);

    // ---- STEP 3: analogReadを300回実行した後 → 照明OFFになるはず ----
    for (int i = 0; i < 300; i++) { analogRead(LUX_PIN); delay(10); }
    delay(2000);
    sendIRCommand(CMD_OFF);

    digitalWrite(LED_BLUE, LOW);
    delay(500);
    digitalWrite(LED_BLUE, HIGH);

    Serial.println("XIAO-Lux ready (lux + HW-PWM IR, cmds: on/off/test)");
}

void loop() {
    handleBLECommand();

    int sum = 0;
    for (int i = 0; i < 10; i++) {
        sum += analogRead(LUX_PIN);
        delay(10);
    }
    int rawValue = sum / 10;

    Serial.print("raw:");
    Serial.print(rawValue);

    const int MIN_RAW = 0;
    const int MAX_RAW = 100;

    int lux = map(rawValue, MIN_RAW, MAX_RAW, 0, 1023);
    lux = constrain(lux, 0, 1023);

    Serial.print(" lux:");
    Serial.println(lux);

    if (lux < minVal) minVal = lux;
    if (lux > maxVal) maxVal = lux;

    if (Bluefruit.connected()) {
        digitalWrite(LED_GREEN, LOW);
        digitalWrite(LED_RED, HIGH);

        char buf[16];
        sprintf(buf, "%d\r\n", lux);
        bleuart.write(buf);
    } else {
        digitalWrite(LED_GREEN, HIGH);
        digitalWrite(LED_RED, LOW);
    }

    delay(1000);
}