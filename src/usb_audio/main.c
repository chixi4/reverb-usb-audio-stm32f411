#include "stm32f4xx_hal.h"

#include "usb_device.h"
#include "usbd_audio_if.h"

static void SystemClock_Config(void);
static void GPIO_Init(void);
static void Error_Blink(void);

extern volatile uint8_t g_usb_bus_reset_seen;

static void Led_Set(uint8_t on) {
  // LED is active-low on this board.
  HAL_GPIO_WritePin(GPIOC, GPIO_PIN_13, on ? GPIO_PIN_RESET : GPIO_PIN_SET);
}

int main(void) {
  HAL_Init();
  SystemClock_Config();
  GPIO_Init();

  MX_USB_DEVICE_Init();

  while (1) {
    uint32_t now = HAL_GetTick();

    // Turn LED on when we detect non-silent audio samples recently.
    // If the player pauses (silence), LED will turn off shortly.
    uint8_t has_signal = 0;
    uint32_t last = g_usb_audio_last_signal_ms;
    if ((last != 0U) && ((now - last) < 200U)) {
      has_signal = 1;
    }

    // If USB hasn't enumerated yet, keep LED off.
    if (!g_usb_bus_reset_seen) {
      has_signal = 0;
    }

    Led_Set(has_signal);
    HAL_Delay(20);
  }
}

static void GPIO_Init(void) {
  __HAL_RCC_GPIOC_CLK_ENABLE();

  GPIO_InitTypeDef gpio = {0};
  gpio.Pin = GPIO_PIN_13;
  gpio.Mode = GPIO_MODE_OUTPUT_PP;
  gpio.Pull = GPIO_NOPULL;
  gpio.Speed = GPIO_SPEED_FREQ_LOW;
  HAL_GPIO_Init(GPIOC, &gpio);

  // LED off (active-low on this board).
  Led_Set(0);
}

static void SystemClock_Config(void) {
  RCC_OscInitTypeDef osc = {0};
  RCC_ClkInitTypeDef clk = {0};
  RCC_PeriphCLKInitTypeDef periph = {0};

  __HAL_RCC_PWR_CLK_ENABLE();
  __HAL_PWR_VOLTAGESCALING_CONFIG(PWR_REGULATOR_VOLTAGE_SCALE1);

  // HSE = 25MHz, PLL -> SYSCLK = 96MHz, USB = 48MHz (PLLQ=4)
  osc.OscillatorType = RCC_OSCILLATORTYPE_HSE;
  osc.HSEState = RCC_HSE_ON;
  osc.PLL.PLLState = RCC_PLL_ON;
  osc.PLL.PLLSource = RCC_PLLSOURCE_HSE;
  osc.PLL.PLLM = 25;
  osc.PLL.PLLN = 192;
  osc.PLL.PLLP = RCC_PLLP_DIV2;
  osc.PLL.PLLQ = 4;

  if (HAL_RCC_OscConfig(&osc) != HAL_OK) {
    Error_Blink();
  }

  clk.ClockType =
      RCC_CLOCKTYPE_HCLK | RCC_CLOCKTYPE_SYSCLK | RCC_CLOCKTYPE_PCLK1 | RCC_CLOCKTYPE_PCLK2;
  clk.SYSCLKSource = RCC_SYSCLKSOURCE_PLLCLK;
  clk.AHBCLKDivider = RCC_SYSCLK_DIV1;
  clk.APB1CLKDivider = RCC_HCLK_DIV2;
  clk.APB2CLKDivider = RCC_HCLK_DIV1;

  if (HAL_RCC_ClockConfig(&clk, FLASH_LATENCY_3) != HAL_OK) {
    Error_Blink();
  }

  // I2S clock: PLLI2S = 96MHz (derived from 1MHz after PLLM=25)
  periph.PeriphClockSelection = RCC_PERIPHCLK_I2S;
  // STM32F411 requires PLLI2SM to be set so VCO input is 1..2 MHz (HSE=25MHz -> 1MHz here).
  periph.PLLI2S.PLLI2SM = 25;
  periph.PLLI2S.PLLI2SN = 192;
  periph.PLLI2S.PLLI2SR = 2;
  if (HAL_RCCEx_PeriphCLKConfig(&periph) != HAL_OK) {
    Error_Blink();
  }
}

static void Error_Blink(void) {
  __HAL_RCC_GPIOC_CLK_ENABLE();
  GPIO_InitTypeDef gpio = {0};
  gpio.Pin = GPIO_PIN_13;
  gpio.Mode = GPIO_MODE_OUTPUT_PP;
  gpio.Pull = GPIO_NOPULL;
  gpio.Speed = GPIO_SPEED_FREQ_LOW;
  HAL_GPIO_Init(GPIOC, &gpio);

  while (1) {
    HAL_GPIO_TogglePin(GPIOC, GPIO_PIN_13);
    HAL_Delay(80);
  }
}
