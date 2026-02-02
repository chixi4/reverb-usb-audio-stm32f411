#ifndef SSD1306_H
#define SSD1306_H

#include "stm32f4xx_hal.h"

typedef struct {
  I2C_HandleTypeDef *hi2c;
  uint8_t i2c_addr_7bit;
  uint8_t buf[1024];
} SSD1306_Handle;

uint8_t SSD1306_Init(SSD1306_Handle *dev, I2C_HandleTypeDef *hi2c);
void SSD1306_Fill(SSD1306_Handle *dev, uint8_t color);
void SSD1306_DrawString(SSD1306_Handle *dev, uint8_t x, uint8_t y, const char *s);
void SSD1306_Update(SSD1306_Handle *dev);

#endif
