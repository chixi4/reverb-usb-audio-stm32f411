#include "ssd1306.h"

#include <string.h>

#define OLED_W 128U
#define OLED_H 64U

static uint8_t s_cmd_buf[2];

static HAL_StatusTypeDef oled_cmd(SSD1306_Handle *dev, uint8_t cmd) {
  s_cmd_buf[0] = 0x00U;
  s_cmd_buf[1] = cmd;
  return HAL_I2C_Master_Transmit(dev->hi2c, (uint16_t)(dev->i2c_addr_7bit << 1), s_cmd_buf, 2U, 20U);
}

static HAL_StatusTypeDef oled_data(SSD1306_Handle *dev, const uint8_t *data, uint16_t len) {
  static uint8_t tx[1 + OLED_W];
  if (len > OLED_W) {
    return HAL_ERROR;
  }
  tx[0] = 0x40U;
  memcpy(&tx[1], data, len);
  return HAL_I2C_Master_Transmit(dev->hi2c, (uint16_t)(dev->i2c_addr_7bit << 1), tx, (uint16_t)(len + 1U), 30U);
}

static void put_pixel(SSD1306_Handle *dev, uint8_t x, uint8_t y, uint8_t on) {
  if (!dev || x >= OLED_W || y >= OLED_H) return;
  uint16_t idx = (uint16_t)x + (uint16_t)(y / 8U) * OLED_W;
  uint8_t mask = (uint8_t)(1U << (y & 7U));
  if (on) {
    dev->buf[idx] |= mask;
  } else {
    dev->buf[idx] &= (uint8_t)~mask;
  }
}

static void glyph5x7(char c, uint8_t out[5]) {
  out[0] = out[1] = out[2] = out[3] = out[4] = 0x00;
  if (c >= 'a' && c <= 'z') c = (char)(c - 'a' + 'A');
  switch (c) {
    case '0': out[0]=0x3E; out[1]=0x51; out[2]=0x49; out[3]=0x45; out[4]=0x3E; break;
    case '1': out[0]=0x00; out[1]=0x42; out[2]=0x7F; out[3]=0x40; out[4]=0x00; break;
    case '2': out[0]=0x42; out[1]=0x61; out[2]=0x51; out[3]=0x49; out[4]=0x46; break;
    case '3': out[0]=0x21; out[1]=0x41; out[2]=0x45; out[3]=0x4B; out[4]=0x31; break;
    case '4': out[0]=0x18; out[1]=0x14; out[2]=0x12; out[3]=0x7F; out[4]=0x10; break;
    case '5': out[0]=0x27; out[1]=0x45; out[2]=0x45; out[3]=0x45; out[4]=0x39; break;
    case '6': out[0]=0x3C; out[1]=0x4A; out[2]=0x49; out[3]=0x49; out[4]=0x30; break;
    case '7': out[0]=0x01; out[1]=0x71; out[2]=0x09; out[3]=0x05; out[4]=0x03; break;
    case '8': out[0]=0x36; out[1]=0x49; out[2]=0x49; out[3]=0x49; out[4]=0x36; break;
    case '9': out[0]=0x06; out[1]=0x49; out[2]=0x49; out[3]=0x29; out[4]=0x1E; break;
    case 'A': out[0]=0x7E; out[1]=0x11; out[2]=0x11; out[3]=0x11; out[4]=0x7E; break;
    case 'B': out[0]=0x7F; out[1]=0x49; out[2]=0x49; out[3]=0x49; out[4]=0x36; break;
    case 'C': out[0]=0x3E; out[1]=0x41; out[2]=0x41; out[3]=0x41; out[4]=0x22; break;
    case 'D': out[0]=0x7F; out[1]=0x41; out[2]=0x41; out[3]=0x22; out[4]=0x1C; break;
    case 'E': out[0]=0x7F; out[1]=0x49; out[2]=0x49; out[3]=0x49; out[4]=0x41; break;
    case 'F': out[0]=0x7F; out[1]=0x09; out[2]=0x09; out[3]=0x09; out[4]=0x01; break;
    case 'G': out[0]=0x3E; out[1]=0x41; out[2]=0x49; out[3]=0x49; out[4]=0x7A; break;
    case 'H': out[0]=0x7F; out[1]=0x08; out[2]=0x08; out[3]=0x08; out[4]=0x7F; break;
    case 'I': out[0]=0x00; out[1]=0x41; out[2]=0x7F; out[3]=0x41; out[4]=0x00; break;
    case 'J': out[0]=0x20; out[1]=0x40; out[2]=0x41; out[3]=0x3F; out[4]=0x01; break;
    case 'K': out[0]=0x7F; out[1]=0x08; out[2]=0x14; out[3]=0x22; out[4]=0x41; break;
    case 'L': out[0]=0x7F; out[1]=0x40; out[2]=0x40; out[3]=0x40; out[4]=0x40; break;
    case 'M': out[0]=0x7F; out[1]=0x02; out[2]=0x0C; out[3]=0x02; out[4]=0x7F; break;
    case 'N': out[0]=0x7F; out[1]=0x04; out[2]=0x08; out[3]=0x10; out[4]=0x7F; break;
    case 'O': out[0]=0x3E; out[1]=0x41; out[2]=0x41; out[3]=0x41; out[4]=0x3E; break;
    case 'P': out[0]=0x7F; out[1]=0x09; out[2]=0x09; out[3]=0x09; out[4]=0x06; break;
    case 'Q': out[0]=0x3E; out[1]=0x41; out[2]=0x51; out[3]=0x21; out[4]=0x5E; break;
    case 'R': out[0]=0x7F; out[1]=0x09; out[2]=0x19; out[3]=0x29; out[4]=0x46; break;
    case 'S': out[0]=0x46; out[1]=0x49; out[2]=0x49; out[3]=0x49; out[4]=0x31; break;
    case 'T': out[0]=0x01; out[1]=0x01; out[2]=0x7F; out[3]=0x01; out[4]=0x01; break;
    case 'U': out[0]=0x3F; out[1]=0x40; out[2]=0x40; out[3]=0x40; out[4]=0x3F; break;
    case 'V': out[0]=0x1F; out[1]=0x20; out[2]=0x40; out[3]=0x20; out[4]=0x1F; break;
    case 'W': out[0]=0x7F; out[1]=0x20; out[2]=0x18; out[3]=0x20; out[4]=0x7F; break;
    case 'X': out[0]=0x63; out[1]=0x14; out[2]=0x08; out[3]=0x14; out[4]=0x63; break;
    case 'Y': out[0]=0x03; out[1]=0x04; out[2]=0x78; out[3]=0x04; out[4]=0x03; break;
    case 'Z': out[0]=0x61; out[1]=0x51; out[2]=0x49; out[3]=0x45; out[4]=0x43; break;
    case '-': out[0]=0x08; out[1]=0x08; out[2]=0x08; out[3]=0x08; out[4]=0x08; break;
    case '/': out[0]=0x20; out[1]=0x10; out[2]=0x08; out[3]=0x04; out[4]=0x02; break;
    case ':': out[0]=0x00; out[1]=0x36; out[2]=0x36; out[3]=0x00; out[4]=0x00; break;
    case '%': out[0]=0x62; out[1]=0x64; out[2]=0x08; out[3]=0x13; out[4]=0x23; break;
    case '.': out[0]=0x00; out[1]=0x60; out[2]=0x60; out[3]=0x00; out[4]=0x00; break;
    case ' ': default: break;
  }
}

uint8_t SSD1306_Init(SSD1306_Handle *dev, I2C_HandleTypeDef *hi2c) {
  if (!dev || !hi2c) return 0U;
  dev->hi2c = hi2c;
  dev->i2c_addr_7bit = 0x3CU;

  if (HAL_I2C_IsDeviceReady(hi2c, (0x3CU << 1), 2U, 20U) == HAL_OK) {
    dev->i2c_addr_7bit = 0x3CU;
  } else if (HAL_I2C_IsDeviceReady(hi2c, (0x3DU << 1), 2U, 20U) == HAL_OK) {
    dev->i2c_addr_7bit = 0x3DU;
  } else {
    return 0U;
  }

  HAL_Delay(10);
  if (oled_cmd(dev, 0xAE) != HAL_OK) return 0U;
  oled_cmd(dev, 0x20); oled_cmd(dev, 0x00);
  oled_cmd(dev, 0xB0);
  oled_cmd(dev, 0xC8);
  oled_cmd(dev, 0x00);
  oled_cmd(dev, 0x10);
  oled_cmd(dev, 0x40);
  oled_cmd(dev, 0x81); oled_cmd(dev, 0x7F);
  oled_cmd(dev, 0xA1);
  oled_cmd(dev, 0xA6);
  oled_cmd(dev, 0xA8); oled_cmd(dev, 0x3F);
  oled_cmd(dev, 0xA4);
  oled_cmd(dev, 0xD3); oled_cmd(dev, 0x00);
  oled_cmd(dev, 0xD5); oled_cmd(dev, 0x80);
  oled_cmd(dev, 0xD9); oled_cmd(dev, 0xF1);
  oled_cmd(dev, 0xDA); oled_cmd(dev, 0x12);
  oled_cmd(dev, 0xDB); oled_cmd(dev, 0x40);
  oled_cmd(dev, 0x8D); oled_cmd(dev, 0x14);
  oled_cmd(dev, 0xAF);

  SSD1306_Fill(dev, 0U);
  SSD1306_Update(dev);
  return 1U;
}

void SSD1306_Fill(SSD1306_Handle *dev, uint8_t color) {
  if (!dev) return;
  memset(dev->buf, color ? 0xFF : 0x00, sizeof(dev->buf));
}

void SSD1306_DrawString(SSD1306_Handle *dev, uint8_t x, uint8_t y, const char *s) {
  if (!dev || !s) return;
  uint8_t cx = x;
  while (*s) {
    if (cx > (OLED_W - 6U) || y > (OLED_H - 8U)) break;
    uint8_t g[5];
    glyph5x7(*s++, g);
    for (uint8_t col = 0; col < 5U; col++) {
      uint8_t bits = g[col];
      for (uint8_t row = 0; row < 7U; row++) {
        put_pixel(dev, (uint8_t)(cx + col), (uint8_t)(y + row), (bits >> row) & 1U);
      }
    }
    cx = (uint8_t)(cx + 6U);
  }
}

void SSD1306_Update(SSD1306_Handle *dev) {
  if (!dev || !dev->hi2c) return;
  for (uint8_t page = 0; page < 8U; page++) {
    oled_cmd(dev, (uint8_t)(0xB0U + page));
    oled_cmd(dev, 0x00U);
    oled_cmd(dev, 0x10U);
    (void)oled_data(dev, &dev->buf[page * OLED_W], OLED_W);
  }
}
