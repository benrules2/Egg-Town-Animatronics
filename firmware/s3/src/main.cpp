#include <Arduino.h>
#include <esp_bt.h>
#include "animatronics.h"
#include "audio.h"
#include "config.h"
#include "link.h"

static bool wasPressed = false;

static unsigned long lastLevelPrint = 0;
static int peakLevel = 0;

static bool buttonDown() {
  return digitalRead(BUTTON_PIN) == LOW;
}

// True only on the loop where the button goes down.
static bool buttonJustPressed() {
  bool pressed = buttonDown();
  bool justPressed = pressed && !wasPressed;
  wasPressed = pressed;
  return justPressed;
}

// Status LED (dim): yellow = WiFi setup hotspot open, red = joining WiFi,
// orange = looking for the server, green = connected (purple while updating
// over WiFi is set by link.cpp, since the loop is busy then).
static void showStatus() {
  static uint32_t shown = 0xFFFFFFFF;
  uint32_t color;
  switch (linkState()) {
    case LINK_SETUP: color = 0x141400; break;
    case LINK_NO_WIFI: color = 0x140000; break;
    case LINK_NO_SERVER: color = 0x140600; break;
    // Green: listening, talk now. Purple: speaking, not listening.
    default: color = linkListening() ? 0x001400 : 0x0C0014; break;
  }
  if (color == shown) return;
  shown = color;
  neopixelWrite(LED_PIN, color >> 16, (color >> 8) & 0xFF, color & 0xFF);
}

// Prints the loudest speaker level of each half second while playing, for tuning.
static void logLevel(unsigned long now, int level) {
  if (level > peakLevel) peakLevel = level;
  if (peakLevel == 0 || now - lastLevelPrint < 500) return;
  lastLevelPrint = now;
  Serial.printf("level %d\n", peakLevel);
  peakLevel = 0;
}

void setup() {
  Serial.begin(115200);
  // GPIO0 has no external pull-up on the echo-s3.
  pinMode(BUTTON_PIN, INPUT_PULLUP);
  animatronicsBegin();

  // No Bluetooth in this firmware; hand its reserved RAM to WiFi and audio.
  esp_bt_controller_mem_release(ESP_BT_MODE_BLE);  // the S3 only has BLE
  // Holding the button for a second, any time in the first few seconds after
  // power-on, forces the WiFi setup hotspot. (Holding it *while* powering on
  // would put the S3 in USB flashing mode, since the button is GPIO0.)
  bool openSetup = false;
  unsigned long heldSince = 0;
  while (millis() < SETUP_BUTTON_WINDOW_MS || heldSince) {
    if (buttonDown()) {
      if (!heldSince) {
        heldSince = millis();
        neopixelWrite(LED_PIN, 0x14, 0x14, 0);  // yellow: keep holding
      }
      if (millis() - heldSince >= SETUP_BUTTON_HOLD_MS) { openSetup = true; break; }
    } else {
      if (heldSince) neopixelWrite(LED_PIN, 0, 0, 0);
      heldSince = 0;
    }
    delay(10);
  }
  wasPressed = openSetup;
  audioBegin();
  linkBegin(openSetup);
  Serial.println("Talk to it once the LED is green. Button: tap = extreme eyes");
}

void loop() {
  linkUpdate();

  unsigned long now = millis();
  int level = audioLevel();
  bool talking = audioTalking(now, level);

  showStatus();
  logLevel(now, level);
  jawUpdate(now, talking, level);
  eyesUpdate(now, level, buttonJustPressed());
}
