#include "usbd_audio_if.h"

#include "stm32f4xx_hal.h"

#include <string.h>

// MAX98357 is a mono I2S DAC/amp.
// We downmix USB stereo -> mono and then duplicate to L/R for I2S.
#define USB_CHANNELS 2U
#define BYTES_PER_SAMPLE 2U // 16-bit PCM

#define USB_PACKET_BYTES ((USBD_AUDIO_FREQ * USB_CHANNELS * BYTES_PER_SAMPLE) / 1000U)

// I2S DMA buffer: 8ms total (two halves of 4ms)
#define I2S_HALF_MS 4U
#define I2S_HALFWORDS_PER_MS ((USBD_AUDIO_FREQ / 1000U) * 2U)
#define I2S_DMA_HALFWORDS_TOTAL (I2S_HALFWORDS_PER_MS * I2S_HALF_MS * 2U)
#define I2S_DMA_HALFWORDS_HALF (I2S_DMA_HALFWORDS_TOTAL / 2U)

// Ring buffer (mono samples): 400ms absorbs jitter and drift while resampler tracks host rate.
#define RING_MS 400U
#define RING_SAMPLES ((USBD_AUDIO_FREQ / 1000U) * RING_MS)

static I2S_HandleTypeDef hi2s2;

static int16_t i2s_dma_buf[I2S_DMA_HALFWORDS_TOTAL];
static int16_t ring_buf[RING_SAMPLES];
static volatile uint32_t ring_w = 0;
static volatile uint32_t ring_r = 0;
static int16_t last_sample = 0;

static volatile uint32_t g_packets = 0;
static volatile uint32_t g_underruns = 0;
static volatile uint32_t g_overruns = 0;

volatile uint32_t g_usb_audio_last_packet_ms = 0;
volatile uint32_t g_usb_audio_last_signal_ms = 0;
volatile uint32_t g_usb_audio_ring_level_hw = 0;
volatile uint32_t g_usb_audio_ring_capacity_hw = RING_SAMPLES;

static uint32_t s_fb_last_ndtr = 0;
static uint32_t s_fb_filt_10_14 = 0;
static uint32_t s_fb_acc_frames = 0;
static uint32_t s_fb_acc_count = 0;

static uint32_t ring_level(void);

void USBD_AUDIOIF_GetFeedback(uint8_t out3[3]) {
  if (!out3) {
    return;
  }

  // Base feedback: samples per 1ms frame in 10.14 fixed point.
  // (USBD_AUDIO_FREQ Hz -> USBD_AUDIO_FREQ/1000 samples per frame).
  const uint32_t base = (uint32_t)(((uint64_t)USBD_AUDIO_FREQ << 14) / 1000ULL);

  // Robust explicit feedback:
  // Measure the actual I2S TX rate by sampling the DMA NDTR (remaining transfers) at each SOF.
  // This avoids drift and doesn't rely on ring-buffer PI heuristics.
  uint32_t fb = base;

  if (s_fb_filt_10_14 == 0U) {
    s_fb_filt_10_14 = base;
  }

  // This function is called from the USB SOF callback (1kHz). Use that as our timebase
  // (dt = 1ms per call) to avoid SysTick drift/jitter.
  const HAL_I2S_StateTypeDef st = HAL_I2S_GetState(&hi2s2);
  if ((st == HAL_I2S_STATE_BUSY_TX) || (st == HAL_I2S_STATE_BUSY_TX_RX)) {
    if ((hi2s2.hdmatx != NULL) && (hi2s2.hdmatx->Instance != NULL)) {
      uint32_t ndtr = hi2s2.hdmatx->Instance->NDTR;

      // First sample just seeds the state.
      if (s_fb_last_ndtr == 0U) {
        s_fb_last_ndtr = ndtr;
        s_fb_acc_frames = 0U;
        s_fb_acc_count = 0U;
      } else {
        uint32_t sent_hw;
        if (s_fb_last_ndtr >= ndtr) {
          sent_hw = s_fb_last_ndtr - ndtr;
        } else {
          sent_hw = s_fb_last_ndtr + (uint32_t)I2S_DMA_HALFWORDS_TOTAL - ndtr;
        }
        s_fb_last_ndtr = ndtr;

        // Convert halfwords to stereo frames (2 halfwords per frame).
        uint32_t sent_frames = sent_hw / 2U;

        // Accumulate over 8 SOFs to get fractional feedback even at 48kHz (48 exact frames/ms).
        s_fb_acc_frames += sent_frames;
        s_fb_acc_count++;

        if (s_fb_acc_count >= 8U) {
          uint32_t measured = (uint32_t)(((uint64_t)s_fb_acc_frames << 14) / 8ULL);
          s_fb_acc_frames = 0U;
          s_fb_acc_count = 0U;

          // Clamp measurement to sane range (~48kHz +/- ~1kHz).
          int32_t min = (int32_t)base - 16384;
          int32_t max = (int32_t)base + 16384;
          int32_t m = (int32_t)measured;
          if (m < min) m = min;
          if (m > max) m = max;
          measured = (uint32_t)m;

          // IIR smoothing (tau ~ 32ms, because measurement updates every 8ms).
          s_fb_filt_10_14 += (measured - s_fb_filt_10_14) / 4U;
        }

        fb = s_fb_filt_10_14;
      }
    }
  } else {
    s_fb_last_ndtr = 0U;
    s_fb_filt_10_14 = base;
    s_fb_acc_frames = 0U;
    s_fb_acc_count = 0U;
    fb = base;
  }

  out3[0] = (uint8_t)(fb & 0xFFU);
  out3[1] = (uint8_t)((fb >> 8) & 0xFFU);
  out3[2] = (uint8_t)((fb >> 16) & 0xFFU);
}

static void ring_write(const int16_t *src, uint32_t n) {
  // Lock-free: USB ISR is the sole producer (only writes ring_w).
  // DMA ISR is the sole consumer (only writes ring_r).
  // 32-bit aligned volatile reads are atomic on Cortex-M.
  uint32_t w = ring_w;
  const uint32_t r = ring_r;  // snapshot once

  for (uint32_t i = 0; i < n; i++) {
    uint32_t next_w = w + 1U;
    if (next_w >= RING_SAMPLES) {
      next_w = 0U;
    }

    if (next_w == r) {
      g_overruns++;
      break;  // full – drop remainder
    }

    ring_buf[w] = src[i];
    w = next_w;
  }

  // Single atomic store makes all written samples visible to consumer.
  ring_w = w;

  g_usb_audio_ring_level_hw = ring_level();
}

static uint32_t ring_level(void) {
  // Lock-free: both volatile reads are individually atomic on Cortex-M.
  uint32_t w = ring_w;
  uint32_t r = ring_r;

  if (w >= r) {
    return w - r;
  }
  return (RING_SAMPLES - r) + w;
}

static uint32_t ring_read(int16_t *dst, uint32_t n) {
  // Lock-free: sole consumer, only modifies ring_r.
  uint32_t r = ring_r;
  const uint32_t w = ring_w;  // snapshot once

  uint32_t got = 0;
  while ((got < n) && (r != w)) {
    dst[got++] = ring_buf[r];
    r++;
    if (r >= RING_SAMPLES) {
      r = 0U;
    }
  }

  ring_r = r;  // single atomic store
  g_usb_audio_ring_level_hw = ring_level();
  return got;
}

// Simple adaptive resampler:
// - USB packet timing is not phase-locked to I2S clock, so buffer will drift.
// - We adjust the read rate slightly (ppm-level) and use linear interpolation to avoid crackles.
static uint32_t s_rs_phase_q16 = 0;      // 0..65535
static int32_t s_rs_step_q16 = 65536;    // samples per output sample in Q16.16
static int32_t s_rs_err_i = 0;

static int16_t resampler_next(uint32_t *r, uint32_t w, uint32_t *level) {
  if (!r || !level) {
    return last_sample;
  }
  if (*level < 2U) {
    return last_sample;
  }

  // Lock-free: r is a local copy maintained by FillI2sBuffer (sole consumer).
  // w is a snapshot taken once at the start of FillI2sBuffer.
  // No critical section needed.
  uint32_t r0 = *r;
  uint32_t r1 = r0 + 1U;
  if (r1 >= RING_SAMPLES) r1 = 0U;
  if (r0 == w || r1 == w) {
    return last_sample;
  }

  int16_t s0 = ring_buf[r0];
  int16_t s1 = ring_buf[r1];

  int32_t diff = (int32_t)s1 - (int32_t)s0;
  int32_t out = (int32_t)s0 + (int32_t)((diff * (int32_t)s_rs_phase_q16) >> 16);

  uint32_t phase = s_rs_phase_q16 + (uint32_t)s_rs_step_q16;
  uint32_t adv = phase >> 16;
  s_rs_phase_q16 = phase & 0xFFFFU;

  if (adv > *level) {
    adv = *level;
  }

  *level -= adv;
  while (adv--) {
    r0++;
    if (r0 >= RING_SAMPLES) r0 = 0U;
  }
  *r = r0;

  if (out > 32767) out = 32767;
  if (out < -32768) out = -32768;
  return (int16_t)out;
}

static void FillI2sBuffer(int16_t *dst, uint32_t halfwords) {
  // Lock-free snapshot of write pointer (producer only advances ring_w).
  uint32_t w = ring_w;
  uint32_t r = ring_r;

  uint32_t level_u;
  if (w >= r) {
    level_u = w - r;
  } else {
    level_u = (RING_SAMPLES - r) + w;
  }

  const int32_t target = (int32_t)(RING_SAMPLES / 2U);
  int32_t err = (int32_t)level_u - target;

  // PI controller in ppm.
  s_rs_err_i += err;
  if (s_rs_err_i > 200000) s_rs_err_i = 200000;
  if (s_rs_err_i < -200000) s_rs_err_i = -200000;

  // Gains chosen to be gentle; clamp to +-5000ppm.
  int32_t adj_ppm = (err * 2000) / target + (s_rs_err_i * 50) / target;
  if (adj_ppm > 5000) adj_ppm = 5000;
  if (adj_ppm < -5000) adj_ppm = -5000;

  s_rs_step_q16 = 65536 + (int32_t)(((int64_t)adj_ppm * 65536) / 1000000LL);

  uint32_t frames = halfwords / 2U;
  for (uint32_t i = 0; i < frames; i++) {
    int16_t s = resampler_next(&r, w, &level_u);
    dst[i * 2U + 0U] = s;
    dst[i * 2U + 1U] = s;
    last_sample = s;
  }

  // Commit read pointer (single atomic store).
  ring_r = r;
  g_usb_audio_ring_level_hw = level_u;
}

static void MX_I2S2_Init(uint32_t freq) {
  hi2s2.Instance = SPI2;
  hi2s2.Init.Mode = I2S_MODE_MASTER_TX;
  hi2s2.Init.Standard = I2S_STANDARD_PHILIPS;
  hi2s2.Init.DataFormat = I2S_DATAFORMAT_16B;
  hi2s2.Init.MCLKOutput = I2S_MCLKOUTPUT_DISABLE;
  hi2s2.Init.AudioFreq = freq;
  hi2s2.Init.CPOL = I2S_CPOL_LOW;
  hi2s2.Init.ClockSource = I2S_CLOCK_PLL;
  hi2s2.Init.FullDuplexMode = I2S_FULLDUPLEXMODE_DISABLE;

  (void)HAL_I2S_DeInit(&hi2s2);
  (void)HAL_I2S_Init(&hi2s2);
}

static void StartI2SIfNeeded(void) {
  // Start (or restart) I2S DMA only if not already running.
  const HAL_I2S_StateTypeDef st = HAL_I2S_GetState(&hi2s2);
  if ((st == HAL_I2S_STATE_BUSY_TX) || (st == HAL_I2S_STATE_BUSY_TX_RX)) {
    return;
  }

  memset(i2s_dma_buf, 0, sizeof(i2s_dma_buf));
  (void)HAL_I2S_Transmit_DMA(&hi2s2, (uint16_t *)i2s_dma_buf, (uint16_t)I2S_DMA_HALFWORDS_TOTAL);
}

static int8_t AUDIO_Init(uint32_t AudioFreq, uint32_t Volume, uint32_t options) {
  (void)Volume;
  (void)options;

  ring_w = 0;
  ring_r = 0;
  last_sample = 0;
  g_usb_audio_last_packet_ms = 0;
  g_usb_audio_last_signal_ms = 0;
  g_usb_audio_ring_level_hw = 0;
  g_usb_audio_ring_capacity_hw = RING_SAMPLES;
  s_rs_phase_q16 = 0;
  s_rs_step_q16 = 65536;
  s_rs_err_i = 0;

  MX_I2S2_Init(AudioFreq);
  StartI2SIfNeeded();
  return 0;
}

static int8_t AUDIO_DeInit(uint32_t options) {
  (void)options;
  (void)HAL_I2S_DMAStop(&hi2s2);
  return 0;
}

static int8_t AUDIO_AudioCmd(uint8_t *pbuf, uint32_t size, uint8_t cmd) {
  (void)pbuf;
  (void)size;
  (void)cmd;
  // We use PeriodicTC packets + our own ring buffer to drive I2S, so no-op here.
  StartI2SIfNeeded();
  return 0;
}

static int8_t AUDIO_VolumeCtl(uint8_t vol) {
  (void)vol;
  return 0;
}

static int8_t AUDIO_MuteCtl(uint8_t cmd) {
  (void)cmd;
  return 0;
}

static int8_t AUDIO_PeriodicTC(uint8_t *pbuf, uint32_t size, uint8_t cmd) {
  (void)cmd;

  // Expect 16-bit stereo PCM from host (little-endian, interleaved L,R).
  if ((size == 0U) || ((size & 1U) != 0U)) {
    return 0;
  }

  const int16_t *src = (const int16_t *)(const void *)pbuf;
  uint32_t halfwords = size / 2U;
  uint32_t now = HAL_GetTick();
  g_usb_audio_last_packet_ms = now;

  // Downmix stereo -> mono and push mono samples into ring.
  int16_t out[(USB_PACKET_BYTES / 2U) / 2U + 4U];
  uint32_t out_n = 0U;
  int32_t peak_abs = 0;

  for (uint32_t i = 0; i + 1U < halfwords; i += 2U) {
    int32_t l = (int32_t)src[i];
    int32_t r = (int32_t)src[i + 1U];
    int32_t mono = (l + r) / 2;
    if (mono > 32767) mono = 32767;
    if (mono < -32768) mono = -32768;

    int32_t a = mono >= 0 ? mono : -mono;
    if (a > peak_abs) peak_abs = a;

    out[out_n++] = (int16_t)mono;
  }
  if ((halfwords & 1U) != 0U) {
    int32_t mono = (int32_t)src[halfwords - 1U];
    int32_t a = mono >= 0 ? mono : -mono;
    if (a > peak_abs) peak_abs = a;
    if (out_n < (uint32_t)(sizeof(out) / sizeof(out[0]))) {
      out[out_n++] = (int16_t)mono;
    }
  }

  if (out_n != 0U) {
    ring_write(out, out_n);
  }

  // Simple "has sound" detector (tunable). When host pauses, it typically sends silence,
  // so the LED will turn off after a short timeout.
  const int32_t SIGNAL_THRESHOLD = 300; // ~ -40dBFS-ish for 16-bit PCM
  if (peak_abs >= SIGNAL_THRESHOLD) {
    g_usb_audio_last_signal_ms = now;
  }

  g_packets++;
  return 0;
}

static int8_t AUDIO_GetState(void) { return 0; }

USBD_AUDIO_ItfTypeDef USBD_AUDIO_fops_FS = {
    AUDIO_Init,      AUDIO_DeInit,   AUDIO_AudioCmd,  AUDIO_VolumeCtl,
    AUDIO_MuteCtl,   AUDIO_PeriodicTC, AUDIO_GetState,
};

void HAL_I2S_TxHalfCpltCallback(I2S_HandleTypeDef *hi2s) {
  if (hi2s->Instance != SPI2) {
    return;
  }
  FillI2sBuffer(&i2s_dma_buf[0], I2S_DMA_HALFWORDS_HALF);
}

void HAL_I2S_TxCpltCallback(I2S_HandleTypeDef *hi2s) {
  if (hi2s->Instance != SPI2) {
    return;
  }
  FillI2sBuffer(&i2s_dma_buf[I2S_DMA_HALFWORDS_HALF], I2S_DMA_HALFWORDS_HALF);
}

void HAL_I2S_ErrorCallback(I2S_HandleTypeDef *hi2s) {
  if (hi2s->Instance != SPI2) {
    return;
  }

  // Best-effort recovery.
  (void)HAL_I2S_DMAStop(hi2s);
  StartI2SIfNeeded();
}
