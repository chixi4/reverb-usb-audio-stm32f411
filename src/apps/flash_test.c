#include "stm32f4xx_hal.h"

#define LED_GPIO_PORT GPIOC
#define LED_PIN GPIO_PIN_13

#define FLASH_CS_PORT GPIOA
#define FLASH_CS_PIN GPIO_PIN_4
#define FLASH_SPI SPI1

static void GPIO_Init(void);
static HAL_StatusTypeDef SystemClock_Config_HSEPLL(void);
static void SPI1_Flash_Init(void);
static HAL_StatusTypeDef Flash_ReadJedecId(uint8_t out_id[3]);
static void BlinkPattern_OK(void);
static void BlinkPattern_Fail(void);
static void BlinkJedecHex(void);
static void LedOn(void);
static void LedOff(void);

static SPI_HandleTypeDef g_hspi1;

volatile uint8_t g_flash_jedec_id[3] = {0, 0, 0};
volatile uint32_t g_flash_jedec_ok = 0;
volatile uint32_t g_flash_spi_ok = 0;
volatile uint32_t g_flash_spi_last_status = 0;
volatile uint32_t g_flash_spi_last_error = 0;
volatile uint8_t g_flash_spi_last_rx[4] = {0, 0, 0, 0};

int main(void) {
  HAL_Init();

  // Try external 25MHz HSE + PLL, but keep running on default HSI if it fails.
  (void)SystemClock_Config_HSEPLL();
  GPIO_Init();
  SPI1_Flash_Init();

  uint8_t id[3] = {0, 0, 0};
  if (Flash_ReadJedecId(id) == HAL_OK) {
    g_flash_jedec_id[0] = id[0];
    g_flash_jedec_id[1] = id[1];
    g_flash_jedec_id[2] = id[2];

    // Common 16MB flashes report capacity byte 0x18 (W25Q128/GD25Q128/MX25L128...).
    // Winbond W25Q128 is typically EF 40 18; others may differ in manufacturer/type.
    g_flash_jedec_ok = (id[2] == 0x18) ? 1U : 0U;
  } else {
    g_flash_jedec_ok = 0;
  }

  while (1) {
    if (g_flash_jedec_ok) {
      BlinkPattern_OK();
    } else {
      BlinkPattern_Fail();
      BlinkJedecHex();
    }
  }
}

static void GPIO_Init(void) {
  __HAL_RCC_GPIOC_CLK_ENABLE();
  __HAL_RCC_GPIOA_CLK_ENABLE();

  GPIO_InitTypeDef gpio = {0};
  gpio.Pin = LED_PIN;
  gpio.Mode = GPIO_MODE_OUTPUT_PP;
  gpio.Pull = GPIO_NOPULL;
  gpio.Speed = GPIO_SPEED_FREQ_LOW;
  HAL_GPIO_Init(LED_GPIO_PORT, &gpio);

  // Default to LED off (active-low).
  HAL_GPIO_WritePin(LED_GPIO_PORT, LED_PIN, GPIO_PIN_SET);

  // External SPI flash CS (PA4)
  gpio.Pin = FLASH_CS_PIN;
  gpio.Mode = GPIO_MODE_OUTPUT_PP;
  gpio.Pull = GPIO_NOPULL;
  gpio.Speed = GPIO_SPEED_FREQ_VERY_HIGH;
  HAL_GPIO_Init(FLASH_CS_PORT, &gpio);
  HAL_GPIO_WritePin(FLASH_CS_PORT, FLASH_CS_PIN, GPIO_PIN_SET);
}

static HAL_StatusTypeDef SystemClock_Config_HSEPLL(void) {
  RCC_OscInitTypeDef osc = {0};
  RCC_ClkInitTypeDef clk = {0};

  __HAL_RCC_PWR_CLK_ENABLE();
  __HAL_PWR_VOLTAGESCALING_CONFIG(PWR_REGULATOR_VOLTAGE_SCALE1);

  osc.OscillatorType = RCC_OSCILLATORTYPE_HSE;
  osc.HSEState = RCC_HSE_ON;
  osc.PLL.PLLState = RCC_PLL_ON;
  osc.PLL.PLLSource = RCC_PLLSOURCE_HSE;
  osc.PLL.PLLM = 25;
  osc.PLL.PLLN = 192;
  osc.PLL.PLLP = RCC_PLLP_DIV2; // 96MHz SYSCLK
  osc.PLL.PLLQ = 4;            // 48MHz for USB/SDIO (if used later)

  if (HAL_RCC_OscConfig(&osc) != HAL_OK) {
    return HAL_ERROR;
  }

  clk.ClockType = RCC_CLOCKTYPE_HCLK | RCC_CLOCKTYPE_SYSCLK | RCC_CLOCKTYPE_PCLK1 |
                  RCC_CLOCKTYPE_PCLK2;
  clk.SYSCLKSource = RCC_SYSCLKSOURCE_PLLCLK;
  clk.AHBCLKDivider = RCC_SYSCLK_DIV1;
  clk.APB1CLKDivider = RCC_HCLK_DIV2;
  clk.APB2CLKDivider = RCC_HCLK_DIV1;

  if (HAL_RCC_ClockConfig(&clk, FLASH_LATENCY_3) != HAL_OK) {
    return HAL_ERROR;
  }

  return HAL_OK;
}

static void SPI1_Flash_Init(void) {
  // Clock/pins are set up via HAL_SPI_MspInit() in src/stm32f4xx_hal_msp.c
  g_hspi1.Instance = FLASH_SPI;
  g_hspi1.Init.Mode = SPI_MODE_MASTER;
  g_hspi1.Init.Direction = SPI_DIRECTION_2LINES;
  g_hspi1.Init.DataSize = SPI_DATASIZE_8BIT;
  g_hspi1.Init.CLKPolarity = SPI_POLARITY_LOW;
  g_hspi1.Init.CLKPhase = SPI_PHASE_1EDGE;
  g_hspi1.Init.NSS = SPI_NSS_SOFT;
  g_hspi1.Init.BaudRatePrescaler = SPI_BAUDRATEPRESCALER_64;
  g_hspi1.Init.FirstBit = SPI_FIRSTBIT_MSB;
  g_hspi1.Init.TIMode = SPI_TIMODE_DISABLE;
  g_hspi1.Init.CRCCalculation = SPI_CRCCALCULATION_DISABLE;
  g_hspi1.Init.CRCPolynomial = 7;

  (void)HAL_SPI_DeInit(&g_hspi1);
  g_flash_spi_ok = (HAL_SPI_Init(&g_hspi1) == HAL_OK) ? 1U : 0U;
}

static HAL_StatusTypeDef Flash_ReadJedecId(uint8_t out_id[3]) {
  if (!out_id) {
    return HAL_ERROR;
  }

  if (g_flash_spi_ok == 0) {
    return HAL_ERROR;
  }

  uint8_t tx[4] = {0x9F, 0x00, 0x00, 0x00};
  uint8_t rx[4] = {0, 0, 0, 0};

  HAL_GPIO_WritePin(FLASH_CS_PORT, FLASH_CS_PIN, GPIO_PIN_RESET);
  HAL_StatusTypeDef st = HAL_SPI_TransmitReceive(&g_hspi1, tx, rx, 4, 100);
  HAL_GPIO_WritePin(FLASH_CS_PORT, FLASH_CS_PIN, GPIO_PIN_SET);

  g_flash_spi_last_status = (uint32_t)st;
  g_flash_spi_last_error = (uint32_t)HAL_SPI_GetError(&g_hspi1);
  g_flash_spi_last_rx[0] = rx[0];
  g_flash_spi_last_rx[1] = rx[1];
  g_flash_spi_last_rx[2] = rx[2];
  g_flash_spi_last_rx[3] = rx[3];

  if (st != HAL_OK) {
    return st;
  }

  out_id[0] = rx[1];
  out_id[1] = rx[2];
  out_id[2] = rx[3];
  return HAL_OK;
}

static void BlinkPattern_OK(void) {
  // 1 long blink per second
  LedOn();
  HAL_Delay(250);
  LedOff();
  HAL_Delay(750);
}

static void BlinkPattern_Fail(void) {
  // 3 short blinks then pause
  for (int i = 0; i < 3; i++) {
    LedOn();
    HAL_Delay(80);
    LedOff();
    HAL_Delay(120);
  }
  HAL_Delay(700);
}

static void BlinkNibble(uint8_t nibble) {
  nibble &= 0x0F;
  for (uint8_t i = 0; i < nibble; i++) {
    LedOn();
    HAL_Delay(60);
    LedOff();
    HAL_Delay(120);
  }
  HAL_Delay(300);
}

static void BlinkHexByte(uint8_t byte) {
  BlinkNibble((uint8_t)(byte >> 4));
  BlinkNibble((uint8_t)(byte & 0x0F));
  HAL_Delay(600);
}

static void BlinkJedecHex(void) {
  // Marker (long ON) then 3 bytes (manufacturer/type/capacity) as hex nibbles.
  // Example W25Q128: EF 40 18
  LedOn();
  HAL_Delay(400);
  LedOff();
  HAL_Delay(600);

  BlinkHexByte(g_flash_jedec_id[0]);
  BlinkHexByte(g_flash_jedec_id[1]);
  BlinkHexByte(g_flash_jedec_id[2]);

  HAL_Delay(1000);
}

static void LedOn(void) {
  // Active-low LED on PC13
  HAL_GPIO_WritePin(LED_GPIO_PORT, LED_PIN, GPIO_PIN_RESET);
}

static void LedOff(void) {
  HAL_GPIO_WritePin(LED_GPIO_PORT, LED_PIN, GPIO_PIN_SET);
}
