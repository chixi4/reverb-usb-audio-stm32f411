#include "stm32f4xx_hal.h"

DMA_HandleTypeDef hdma_spi2_tx;

void HAL_MspInit(void) {
  __HAL_RCC_SYSCFG_CLK_ENABLE();
  __HAL_RCC_PWR_CLK_ENABLE();
}

void HAL_PCD_MspInit(PCD_HandleTypeDef *hpcd) {
  if (!hpcd || hpcd->Instance != USB_OTG_FS) {
    return;
  }

  __HAL_RCC_GPIOA_CLK_ENABLE();
  __HAL_RCC_USB_OTG_FS_CLK_ENABLE();

  GPIO_InitTypeDef gpio = {0};
  gpio.Pin = GPIO_PIN_11 | GPIO_PIN_12; // USB DM/DP
  gpio.Mode = GPIO_MODE_AF_PP;
  gpio.Pull = GPIO_NOPULL;
  gpio.Speed = GPIO_SPEED_FREQ_VERY_HIGH;
  gpio.Alternate = GPIO_AF10_OTG_FS;
  HAL_GPIO_Init(GPIOA, &gpio);

  HAL_NVIC_SetPriority(OTG_FS_IRQn, 5, 0);
  HAL_NVIC_EnableIRQ(OTG_FS_IRQn);
}

void HAL_PCD_MspDeInit(PCD_HandleTypeDef *hpcd) {
  if (!hpcd || hpcd->Instance != USB_OTG_FS) {
    return;
  }

  HAL_NVIC_DisableIRQ(OTG_FS_IRQn);
  __HAL_RCC_USB_OTG_FS_CLK_DISABLE();
  HAL_GPIO_DeInit(GPIOA, GPIO_PIN_11 | GPIO_PIN_12);
}

void HAL_I2S_MspInit(I2S_HandleTypeDef *hi2s) {
  if (!hi2s || hi2s->Instance != SPI2) {
    return;
  }

  __HAL_RCC_GPIOB_CLK_ENABLE();
  __HAL_RCC_DMA1_CLK_ENABLE();
  __HAL_RCC_SPI2_CLK_ENABLE();

  // I2S2 pins (SPI2):
  // PB12 = WS/LRCLK, PB13 = CK/BCLK, PB15 = SD/DIN
  GPIO_InitTypeDef gpio = {0};
  gpio.Pin = GPIO_PIN_12 | GPIO_PIN_13 | GPIO_PIN_15;
  gpio.Mode = GPIO_MODE_AF_PP;
  gpio.Pull = GPIO_NOPULL;
  gpio.Speed = GPIO_SPEED_FREQ_VERY_HIGH;
  gpio.Alternate = GPIO_AF5_SPI2;
  HAL_GPIO_Init(GPIOB, &gpio);

  hdma_spi2_tx.Instance = DMA1_Stream4;
  hdma_spi2_tx.Init.Channel = DMA_CHANNEL_0;
  hdma_spi2_tx.Init.Direction = DMA_MEMORY_TO_PERIPH;
  hdma_spi2_tx.Init.PeriphInc = DMA_PINC_DISABLE;
  hdma_spi2_tx.Init.MemInc = DMA_MINC_ENABLE;
  hdma_spi2_tx.Init.PeriphDataAlignment = DMA_PDATAALIGN_HALFWORD;
  hdma_spi2_tx.Init.MemDataAlignment = DMA_MDATAALIGN_HALFWORD;
  hdma_spi2_tx.Init.Mode = DMA_CIRCULAR;
  hdma_spi2_tx.Init.Priority = DMA_PRIORITY_HIGH;
  hdma_spi2_tx.Init.FIFOMode = DMA_FIFOMODE_DISABLE;

  (void)HAL_DMA_DeInit(&hdma_spi2_tx);
  (void)HAL_DMA_Init(&hdma_spi2_tx);

  __HAL_LINKDMA(hi2s, hdmatx, hdma_spi2_tx);

  HAL_NVIC_SetPriority(DMA1_Stream4_IRQn, 6, 0);  // Keep USB IRQ ahead of I2S DMA.
  HAL_NVIC_EnableIRQ(DMA1_Stream4_IRQn);
}

void HAL_I2S_MspDeInit(I2S_HandleTypeDef *hi2s) {
  if (!hi2s || hi2s->Instance != SPI2) {
    return;
  }

  HAL_NVIC_DisableIRQ(DMA1_Stream4_IRQn);
  __HAL_RCC_SPI2_CLK_DISABLE();
  HAL_GPIO_DeInit(GPIOB, GPIO_PIN_12 | GPIO_PIN_13 | GPIO_PIN_15);
  if (hdma_spi2_tx.Instance != NULL) {
    (void)HAL_DMA_DeInit(&hdma_spi2_tx);
    hdma_spi2_tx.Instance = NULL;
  }
}

void HAL_I2C_MspInit(I2C_HandleTypeDef *hi2c) {
  if (!hi2c || hi2c->Instance != I2C1) {
    return;
  }

  __HAL_RCC_GPIOB_CLK_ENABLE();
  __HAL_RCC_I2C1_CLK_ENABLE();

  GPIO_InitTypeDef gpio = {0};
  gpio.Pin = GPIO_PIN_6 | GPIO_PIN_7; // PB6=SCL, PB7=SDA
  gpio.Mode = GPIO_MODE_AF_OD;
  gpio.Pull = GPIO_PULLUP;
  gpio.Speed = GPIO_SPEED_FREQ_VERY_HIGH;
  gpio.Alternate = GPIO_AF4_I2C1;
  HAL_GPIO_Init(GPIOB, &gpio);
}

void HAL_I2C_MspDeInit(I2C_HandleTypeDef *hi2c) {
  if (!hi2c || hi2c->Instance != I2C1) {
    return;
  }

  __HAL_RCC_I2C1_CLK_DISABLE();
  HAL_GPIO_DeInit(GPIOB, GPIO_PIN_6 | GPIO_PIN_7);
}

void HAL_SPI_MspInit(SPI_HandleTypeDef *hspi) {
  if (!hspi || hspi->Instance != SPI1) {
    return;
  }

  __HAL_RCC_GPIOA_CLK_ENABLE();
  __HAL_RCC_SPI1_CLK_ENABLE();

  GPIO_InitTypeDef gpio = {0};
  gpio.Mode = GPIO_MODE_AF_PP;
  gpio.Speed = GPIO_SPEED_FREQ_VERY_HIGH;
  gpio.Alternate = GPIO_AF5_SPI1;

  // SCK + MOSI: no pull
  gpio.Pin = GPIO_PIN_5 | GPIO_PIN_7;
  gpio.Pull = GPIO_NOPULL;
  HAL_GPIO_Init(GPIOA, &gpio);

  // MISO: enable weak pull-up to distinguish "no device" (0xFF) vs "line held low" (0x00)
  gpio.Pin = GPIO_PIN_6;
  gpio.Pull = GPIO_PULLUP;
  HAL_GPIO_Init(GPIOA, &gpio);
}

void HAL_SPI_MspDeInit(SPI_HandleTypeDef *hspi) {
  if (!hspi || hspi->Instance != SPI1) {
    return;
  }

  __HAL_RCC_SPI1_CLK_DISABLE();
  HAL_GPIO_DeInit(GPIOA, GPIO_PIN_5 | GPIO_PIN_6 | GPIO_PIN_7);
}
