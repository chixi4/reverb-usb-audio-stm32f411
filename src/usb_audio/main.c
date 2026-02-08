#include "stm32f4xx_hal.h"

#include "reverb_fx.h"
#include "usb_device.h"
#include "usbd_audio_if.h"
#include "ssd1306.h"

#include <stdio.h>

static void SystemClock_Config(void);
static void GPIO_Init(void);
static void Error_Blink(void);
static void MX_I2C1_Init(void);
static uint8_t UserKey_IsPressed(void);
static void Reverb_ApplyKeyMode(uint8_t enabled);

#define USER_KEY_PORT GPIOA
#define USER_KEY_PIN GPIO_PIN_0
#define USER_KEY_DEBOUNCE_COUNT 3U

extern volatile uint8_t g_usb_bus_reset_seen;
extern volatile uint32_t g_underruns;
extern volatile uint32_t g_overruns;
extern volatile uint32_t g_dbg_fill_calls;
extern volatile uint32_t g_dbg_usb_packets;
extern volatile uint32_t g_dbg_level_min;
extern volatile uint32_t g_dbg_level_max;
extern volatile int32_t g_dbg_rs_step_ppm;
extern volatile uint32_t g_usb_audio_ring_level_hw;
extern volatile uint32_t g_usb_audio_last_packet_ms;
extern volatile uint32_t g_usb_audio_last_signal_ms;
extern volatile uint32_t g_dbg_break_reason;
extern volatile uint32_t g_dbg_event_flags;

static void Led_Set(uint8_t on) {
  HAL_GPIO_WritePin(GPIOC, GPIO_PIN_13, on ? GPIO_PIN_RESET : GPIO_PIN_SET);
}

static I2C_HandleTypeDef hi2c1;
static SSD1306_Handle s_oled;
static uint8_t s_oled_ok = 0;

int main(void) {
  HAL_Init();
  SystemClock_Config();
  GPIO_Init();
  MX_I2C1_Init();

  MX_USB_DEVICE_Init();

  static uint32_t dbg_blink_until = 0;
  static uint32_t dbg_blink_flags = 0;

  uint32_t last_oled_ms = 0;
  uint32_t last_oled_usb = 0;
  uint32_t last_oled_fill = 0;
  uint8_t key_sample = UserKey_IsPressed();
  uint8_t key_last = key_sample;
  uint8_t key_stable_count = USER_KEY_DEBOUNCE_COUNT;
  uint8_t reverb_enabled = 0U;

  s_oled_ok = SSD1306_Init(&s_oled, &hi2c1);
  Reverb_ApplyKeyMode(reverb_enabled);

  while (1) {
    uint32_t now = HAL_GetTick();
    USBD_AUDIOIF_Process();

    uint32_t flags = g_dbg_event_flags;
    if (flags != 0U) {
      dbg_blink_flags |= flags;
      g_dbg_event_flags = 0U;
      dbg_blink_until = now + 500U;
    }

    if ((dbg_blink_until != 0U) && ((int32_t)(now - dbg_blink_until) < 0)) {
      if ((dbg_blink_flags & (1U << 3)) != 0U) {
        Led_Set(((now / 500U) & 1U) != 0U);
      } else if ((dbg_blink_flags & (1U << 0)) != 0U) {
        Led_Set(((now / 50U) & 1U) != 0U);
      } else if ((dbg_blink_flags & (1U << 1)) != 0U) {
        Led_Set(((now / 125U) & 1U) != 0U);
      } else if ((dbg_blink_flags & (1U << 2)) != 0U) {
        Led_Set(((now / 250U) & 1U) != 0U);
      }
      HAL_Delay(10);
      continue;
    }
    dbg_blink_until = 0U;
    dbg_blink_flags = 0U;

    if (s_oled_ok && (uint32_t)(now - last_oled_ms) >= 500U) {
      uint32_t prev_oled_ms = last_oled_ms;
      last_oled_ms = now;

      uint32_t usb = g_dbg_usb_packets;
      uint32_t fill = g_dbg_fill_calls;

      uint32_t dt = (prev_oled_ms == 0U) ? 500U : (uint32_t)(now - prev_oled_ms);
      if (dt == 0U) dt = 1U;
      uint32_t usb_rate = (usb - last_oled_usb) * 1000U / dt;
      uint32_t fill_rate = (fill - last_oled_fill) * 1000U / dt;
      last_oled_usb = usb;
      last_oled_fill = fill;

      char line[32];
      SSD1306_Fill(&s_oled, 0U);

      (void)snprintf(line, sizeof(line), "UR%lu OV%lu",
                     (unsigned long)g_underruns, (unsigned long)g_overruns);
      SSD1306_DrawString(&s_oled, 0, 0, line);

      (void)snprintf(line, sizeof(line), "LVL%lu mn%lu mx%lu",
                     (unsigned long)g_usb_audio_ring_level_hw,
                     (unsigned long)g_dbg_level_min,
                     (unsigned long)g_dbg_level_max);
      SSD1306_DrawString(&s_oled, 0, 8, line);

      (void)snprintf(line, sizeof(line), "USB%lu/s F%lu/s",
                     (unsigned long)usb_rate, (unsigned long)fill_rate);
      SSD1306_DrawString(&s_oled, 0, 16, line);

      (void)snprintf(line, sizeof(line), "PPM%ld BRK%lu",
                     (long)g_dbg_rs_step_ppm, (unsigned long)g_dbg_break_reason);
      SSD1306_DrawString(&s_oled, 0, 24, line);

      uint32_t last_pkt = g_usb_audio_last_packet_ms;
      uint32_t now2 = HAL_GetTick();
      uint32_t age = 0U;
      if (last_pkt != 0U) {
        age = (now2 >= last_pkt) ? (now2 - last_pkt) : 0U;
      }
      (void)snprintf(line, sizeof(line), "PKT age %lums", (unsigned long)age);
      SSD1306_DrawString(&s_oled, 0, 32, line);

      uint16_t wet = 0U;
      uint16_t decay = 0U;
      uint16_t gain = 0U;
      uint16_t tail = 0U;
      uint16_t killdry = 0U;
      Reverb_GetParams(&wet, &decay, &gain, &tail, &killdry);
      ReverbStats rstats;
      Reverb_GetStats(&rstats);
      (void)snprintf(line, sizeof(line), "REV W%u D%u T%u K%u", wet, decay, tail, killdry);
      SSD1306_DrawString(&s_oled, 0, 40, line);
      (void)snprintf(line, sizeof(line), "G%u SAT %lu K%s", gain,
                     (unsigned long)(rstats.sat_count % 10000UL),
                     reverb_enabled ? "ON" : "OFF");
      SSD1306_DrawString(&s_oled, 0, 48, line);

      SSD1306_Update(&s_oled);
    }

    uint8_t has_signal = 0;
    uint32_t last = g_usb_audio_last_signal_ms;
    if ((last != 0U) && ((now - last) < 200U)) {
      has_signal = 1;
    }

    if (!g_usb_bus_reset_seen) {
      has_signal = 0;
    }

    key_sample = UserKey_IsPressed();
    if (key_sample == key_last) {
      if (key_stable_count < USER_KEY_DEBOUNCE_COUNT) {
        key_stable_count++;
      }
    } else {
      key_last = key_sample;
      key_stable_count = 0U;
    }

    if ((key_stable_count >= USER_KEY_DEBOUNCE_COUNT) && (key_sample != reverb_enabled)) {
      reverb_enabled = key_sample;
      Reverb_ApplyKeyMode(reverb_enabled);
    }

    Led_Set(has_signal);
    HAL_Delay(20);
  }
}

static void MX_I2C1_Init(void) {
  hi2c1.Instance = I2C1;
  hi2c1.Init.ClockSpeed = 400000;
  hi2c1.Init.DutyCycle = I2C_DUTYCYCLE_2;
  hi2c1.Init.OwnAddress1 = 0;
  hi2c1.Init.AddressingMode = I2C_ADDRESSINGMODE_7BIT;
  hi2c1.Init.DualAddressMode = I2C_DUALADDRESS_DISABLE;
  hi2c1.Init.OwnAddress2 = 0;
  hi2c1.Init.GeneralCallMode = I2C_GENERALCALL_DISABLE;
  hi2c1.Init.NoStretchMode = I2C_NOSTRETCH_DISABLE;
  if (HAL_I2C_Init(&hi2c1) != HAL_OK) {
    s_oled_ok = 0;
  }
}

static void GPIO_Init(void) {
  __HAL_RCC_GPIOC_CLK_ENABLE();
  __HAL_RCC_GPIOA_CLK_ENABLE();

  GPIO_InitTypeDef gpio = {0};
  gpio.Pin = GPIO_PIN_13;
  gpio.Mode = GPIO_MODE_OUTPUT_PP;
  gpio.Pull = GPIO_NOPULL;
  gpio.Speed = GPIO_SPEED_FREQ_LOW;
  HAL_GPIO_Init(GPIOC, &gpio);

  gpio.Pin = USER_KEY_PIN;
  gpio.Mode = GPIO_MODE_INPUT;
  gpio.Pull = GPIO_PULLUP;
  gpio.Speed = GPIO_SPEED_FREQ_LOW;
  HAL_GPIO_Init(USER_KEY_PORT, &gpio);

  Led_Set(0);
}

static uint8_t UserKey_IsPressed(void) {
  return (HAL_GPIO_ReadPin(USER_KEY_PORT, USER_KEY_PIN) == GPIO_PIN_RESET) ? 1U : 0U;
}

static void Reverb_ApplyKeyMode(uint8_t enabled) {
  uint32_t primask = __get_PRIMASK();

  __disable_irq();
  g_reverb_key_gate_target = (enabled != 0U) ? 1U : 0U;
  g_reverb_ctrl_seq++;

  if (primask == 0U) {
    __enable_irq();
  }
}

static void SystemClock_Config(void) {
  RCC_OscInitTypeDef osc = {0};
  RCC_ClkInitTypeDef clk = {0};
  RCC_PeriphCLKInitTypeDef periph = {0};

  __HAL_RCC_PWR_CLK_ENABLE();
  __HAL_PWR_VOLTAGESCALING_CONFIG(PWR_REGULATOR_VOLTAGE_SCALE1);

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

  periph.PeriphClockSelection = RCC_PERIPHCLK_I2S;
  periph.PLLI2S.PLLI2SM = 25;
  /* 25MHz HSE -> PLLI2S VCO 384MHz, /2 => 192MHz I2S kernel clock.
     With 16-bit stereo + MCLK off, divider can hit exact 48kHz LRCK. */
  periph.PLLI2S.PLLI2SN = 384;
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
