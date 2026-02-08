#include "usbd_audio_if.h"

#include "reverb_fx.h"
#include "stm32f4xx_hal.h"

#include <string.h>

#define USB_CHANNELS 2U
#define BYTES_PER_SAMPLE 2U

#define USB_PACKET_BYTES ((USBD_AUDIO_FREQ * USB_CHANNELS * BYTES_PER_SAMPLE) / 1000U)

#define I2S_HALF_MS 16U
#define I2S_HALFWORDS_PER_MS ((USBD_AUDIO_FREQ / 1000U) * 2U)
#define I2S_DMA_HALFWORDS_TOTAL (I2S_HALFWORDS_PER_MS * I2S_HALF_MS * 2U)
#define I2S_DMA_HALFWORDS_HALF (I2S_DMA_HALFWORDS_TOTAL / 2U)
#define RING_R_PUBLISH_STRIDE 16U

#define RING_MS 400U
#define RING_SAMPLES ((USBD_AUDIO_FREQ / 1000U) * RING_MS)
#define RING_TARGET_SAMPLES (RING_SAMPLES / 4U)
#define REVERB_IDLE_RESET_MS 3000U

#define RS_ERR_I_MAX 2000000
#define RS_PPM_MAX 30000

#define RS_P_GAIN_PPM 10000LL
#define RS_I_GAIN_PPM 40LL

#define UNDERRUN_FADE_NUM 32720
#define UNDERRUN_FADE_DEN 32768
#define REVERB_GATE_RAMP_MS 20U
#define REVERB_GATE_RAMP_SAMPLES ((USBD_AUDIO_FREQ * REVERB_GATE_RAMP_MS) / 1000U)
#define REVERB_GATE_MIX_STEP (1.0f / (float)REVERB_GATE_RAMP_SAMPLES)
#define REVERB_GATE_LEVEL_ENV_A 0.0015f
#define REVERB_GATE_COMP_SLEW_A 0.0010f
#define REVERB_GATE_COMP_MIN 0.78f
#define REVERB_GATE_COMP_MAX 1.22f
#define REVERB_GATE_WET_TRIM 0.92f
#ifndef AUDIO_ENABLE_BKPT
#define AUDIO_ENABLE_BKPT 0U
#endif

static I2S_HandleTypeDef hi2s2;

static int16_t i2s_dma_buf[I2S_DMA_HALFWORDS_TOTAL];
static int16_t ring_buf[RING_SAMPLES];
static volatile uint32_t ring_w = 0;
static volatile uint32_t ring_r = 0;
static int16_t last_sample = 0;
static volatile uint8_t s_i2s_started = 0;
static volatile uint8_t s_playing = 0;
static volatile uint8_t s_muted = 0;
static volatile uint8_t s_reverb_idle_reset_done = 0;

volatile uint32_t g_underruns = 0;
volatile uint32_t g_overruns = 0;
volatile int32_t g_dbg_rs_step_ppm = 0;
volatile int32_t g_dbg_rs_err = 0;
volatile int32_t g_dbg_rs_err_i = 0;
volatile uint32_t g_dbg_level_min = 0xFFFFFFFF;
volatile uint32_t g_dbg_level_max = 0;
volatile uint32_t g_dbg_fill_calls = 0;
volatile uint32_t g_dbg_usb_packets = 0;
volatile uint32_t g_dbg_event_flags = 0;
volatile uint32_t g_dbg_break_reason = 0;
volatile uint32_t g_dbg_usb_samples_in = 0;
volatile uint32_t g_dbg_i2s_samples_out = 0;
volatile uint32_t g_dbg_fill_cycles_last = 0;
volatile uint32_t g_dbg_fill_cycles_max = 0;
volatile uint16_t g_reverb_wet_target = REVERB_DEFAULT_WET;
volatile uint16_t g_reverb_decay_target = REVERB_DEFAULT_DECAY;
volatile uint16_t g_reverb_gain_target = REVERB_DEFAULT_GAIN;
volatile uint16_t g_reverb_tail_target = REVERB_DEFAULT_TAIL;
volatile uint16_t g_reverb_killdry_target = REVERB_DEFAULT_KILLDRY;
volatile uint16_t g_reverb_safety_target = REVERB_DEFAULT_SAFETY;
volatile uint32_t g_reverb_fx_mask_target = REVERB_FX_DEFAULT_MASK;
volatile uint16_t g_reverb_wet_applied = REVERB_DEFAULT_WET;
volatile uint16_t g_reverb_decay_applied = REVERB_DEFAULT_DECAY;
volatile uint16_t g_reverb_gain_applied = REVERB_DEFAULT_GAIN;
volatile uint16_t g_reverb_tail_applied = REVERB_DEFAULT_TAIL;
volatile uint16_t g_reverb_killdry_applied = REVERB_DEFAULT_KILLDRY;
volatile uint16_t g_reverb_safety_applied = REVERB_DEFAULT_SAFETY;
volatile uint32_t g_reverb_fx_mask_applied = REVERB_FX_DEFAULT_MASK;
volatile uint32_t g_reverb_ctrl_seq = 0;
volatile uint32_t g_reverb_ctrl_ack = 0;
volatile uint32_t g_reverb_sat_count = 0;
volatile uint8_t g_reverb_key_gate_target = 0U;
volatile uint8_t g_reverb_key_gate_applied = 0U;
volatile uint16_t g_reverb_diff_gain_target[REVERB_NUM_DIFF_STAGES] = {
    REVERB_DEFAULT_DIFF_GAIN0,
    REVERB_DEFAULT_DIFF_GAIN1,
    REVERB_DEFAULT_DIFF_GAIN2,
    REVERB_DEFAULT_DIFF_GAIN3,
    REVERB_DEFAULT_DIFF_GAIN4,
    REVERB_DEFAULT_DIFF_GAIN5,
    REVERB_DEFAULT_DIFF_GAIN6,
    REVERB_DEFAULT_DIFF_GAIN7,
};
volatile uint16_t g_reverb_diff_gain_applied[REVERB_NUM_DIFF_STAGES] = {
    REVERB_DEFAULT_DIFF_GAIN0,
    REVERB_DEFAULT_DIFF_GAIN1,
    REVERB_DEFAULT_DIFF_GAIN2,
    REVERB_DEFAULT_DIFF_GAIN3,
    REVERB_DEFAULT_DIFF_GAIN4,
    REVERB_DEFAULT_DIFF_GAIN5,
    REVERB_DEFAULT_DIFF_GAIN6,
    REVERB_DEFAULT_DIFF_GAIN7,
};

volatile uint32_t g_usb_audio_last_packet_ms = 0;
volatile uint32_t g_usb_audio_last_signal_ms = 0;
volatile uint32_t g_usb_audio_ring_level_hw = 0;
volatile uint32_t g_usb_audio_ring_capacity_hw = RING_SAMPLES;

static uint32_t s_fb_last_ndtr = 0;
static uint32_t s_fb_filt_10_14 = 0;
static uint32_t s_fb_acc_frames = 0;
static uint32_t s_fb_acc_count = 0;

static uint32_t s_rs_phase_q16 = 0;
static int32_t s_rs_step_q16 = 65536;
static int32_t s_rs_err_i = 0;
static float s_reverb_gate_mix = 0.0f;
static float s_reverb_dry_env = 1.0e-4f;
static float s_reverb_wet_env = 1.0e-4f;
static float s_reverb_gate_comp = 1.0f;

static uint32_t ring_level(void);
static uint32_t ring_level_from(uint32_t w, uint32_t r);
static void DebugBreakOnce(uint32_t reason);
static void ProcessReverbControl(void);
static float absf_local(float x);
static int16_t sat16_from_float_local(float x);

void USBD_AUDIOIF_GetFeedback(uint8_t out3[3]) {
  if (!out3) {
    return;
  }

  const uint32_t base = (uint32_t)(((uint64_t)USBD_AUDIO_FREQ << 14) / 1000ULL);
  uint32_t fb = base;

  if (s_fb_filt_10_14 == 0U) {
    s_fb_filt_10_14 = base;
  }

  const HAL_I2S_StateTypeDef st = HAL_I2S_GetState(&hi2s2);
  if ((st == HAL_I2S_STATE_BUSY_TX) || (st == HAL_I2S_STATE_BUSY_TX_RX)) {
    if ((hi2s2.hdmatx != NULL) && (hi2s2.hdmatx->Instance != NULL)) {
      uint32_t ndtr = hi2s2.hdmatx->Instance->NDTR;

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

        uint32_t sent_frames = sent_hw / 2U;
        s_fb_acc_frames += sent_frames;
        s_fb_acc_count++;

        if (s_fb_acc_count >= 8U) {
          uint32_t measured = (uint32_t)(((uint64_t)s_fb_acc_frames << 14) / 8ULL);
          s_fb_acc_frames = 0U;
          s_fb_acc_count = 0U;

          int32_t min = (int32_t)base - 16384;
          int32_t max = (int32_t)base + 16384;
          int32_t m = (int32_t)measured;
          if (m < min) m = min;
          if (m > max) m = max;
          measured = (uint32_t)m;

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
  if (!src || (n == 0U)) {
    return;
  }

  uint32_t w = ring_w;
  for (uint32_t i = 0; i < n; i++) {
    uint32_t next_w = w + 1U;
    if (next_w >= RING_SAMPLES) {
      next_w = 0U;
    }

    if (next_w == ring_r) {
      g_overruns++;
      g_dbg_event_flags |= (1U << 1);
      DebugBreakOnce(2U);
      /* Buffer full: drop this single sample and continue, instead of
         dropping the rest of the whole USB packet (which causes harsher
         pitch jumps and audible tearing). */
      continue;
    }

    ring_buf[w] = src[i];
    w = next_w;
  }

  __DMB();
  ring_w = w;
  g_usb_audio_ring_level_hw = ring_level();
}

static uint32_t ring_level(void) {
  uint32_t w = ring_w;
  uint32_t r = ring_r;
  return ring_level_from(w, r);
}

static uint32_t ring_level_from(uint32_t w, uint32_t r) {
  if (w >= r) {
    return w - r;
  }
  return (RING_SAMPLES - r) + w;
}

static float absf_local(float x) {
  if (x < 0.0f) {
    return -x;
  }
  return x;
}

static int16_t sat16_from_float_local(float x) {
  float y = x;
  if (y > 32767.0f) {
    y = 32767.0f;
  } else if (y < -32768.0f) {
    y = -32768.0f;
  }
  if (y >= 0.0f) {
    y += 0.5f;
  } else {
    y -= 0.5f;
  }
  return (int16_t)y;
}

static void DebugBreakOnce(uint32_t reason) {
  static volatile uint8_t s_broken = 0;
  if (s_broken) {
    return;
  }
  if ((CoreDebug->DHCSR & CoreDebug_DHCSR_C_DEBUGEN_Msk) == 0U) {
    return;
  }
  s_broken = 1;
  g_dbg_break_reason = reason;
  __DMB();
#if AUDIO_ENABLE_BKPT
  __BKPT(0);
#endif
}

static void ProcessReverbControl(void) {
  uint32_t seq = g_reverb_ctrl_seq;
  if (seq == g_reverb_ctrl_ack) {
    return;
  }

  if (g_reverb_key_gate_target > 1U) {
    g_reverb_key_gate_target = 1U;
  }

  uint16_t wet = g_reverb_wet_target;
  uint16_t decay = g_reverb_decay_target;
  uint16_t gain = g_reverb_gain_target;
  uint16_t tail = g_reverb_tail_target;
  uint16_t killdry = g_reverb_killdry_target;
  uint16_t safety = g_reverb_safety_target;
  uint32_t fx_mask = g_reverb_fx_mask_target;
  uint32_t i;
  if (wet > REVERB_MAX_WET) wet = REVERB_MAX_WET;
  if (decay > REVERB_MAX_DECAY) decay = REVERB_MAX_DECAY;
  if (gain < REVERB_MIN_GAIN) gain = REVERB_MIN_GAIN;
  if (gain > REVERB_MAX_GAIN) gain = REVERB_MAX_GAIN;
  if (tail > REVERB_MAX_TAIL) tail = REVERB_MAX_TAIL;
  if (killdry > REVERB_MAX_KILLDRY) killdry = REVERB_MAX_KILLDRY;
  if (safety > REVERB_MAX_SAFETY) safety = REVERB_MAX_SAFETY;
  fx_mask &= REVERB_FX_ALL_MASK;

  Reverb_SetParams(wet, decay, gain, tail, killdry);
  Reverb_SetSafety(safety);
  Reverb_SetFxMask(fx_mask);
  for (i = 0U; i < REVERB_NUM_DIFF_STAGES; i++) {
    uint16_t dg = g_reverb_diff_gain_target[i];
    if (dg > REVERB_MAX_DIFF_GAIN) {
      dg = REVERB_MAX_DIFF_GAIN;
    }
    Reverb_SetDiffGain((uint8_t)i, dg);
    g_reverb_diff_gain_applied[i] = dg;
  }
  g_reverb_wet_applied = wet;
  g_reverb_decay_applied = decay;
  g_reverb_gain_applied = gain;
  g_reverb_tail_applied = tail;
  g_reverb_killdry_applied = killdry;
  g_reverb_safety_applied = safety;
  g_reverb_fx_mask_applied = fx_mask;
  g_reverb_key_gate_applied = g_reverb_key_gate_target;
  __DMB();
  g_reverb_ctrl_ack = seq;
}

void USBD_AUDIOIF_Process(void) {
  ReverbStats st;
  Reverb_GetStats(&st);
  g_reverb_sat_count = st.sat_count;
  ProcessReverbControl();
}

static int16_t resampler_next(uint32_t *r, uint32_t w, uint32_t *level) {
  if (!r || !level) {
    return last_sample;
  }
  if (*level < 2U) {
    if (s_playing) {
      g_underruns++;
      g_dbg_event_flags |= (1U << 0);
      DebugBreakOnce(1U);
    }
    int16_t faded =
        (int16_t)(((int32_t)last_sample * (int32_t)UNDERRUN_FADE_NUM) / (int32_t)UNDERRUN_FADE_DEN);
    last_sample = faded;
    return faded;
  }

  uint32_t r0 = *r;
  uint32_t r1 = r0 + 1U;
  if (r1 >= RING_SAMPLES) r1 = 0U;
  if (r0 == w || r1 == w) {
    if (s_playing) {
      g_underruns++;
      g_dbg_event_flags |= (1U << 0);
      DebugBreakOnce(1U);
    }
    int16_t faded =
        (int16_t)(((int32_t)last_sample * (int32_t)UNDERRUN_FADE_NUM) / (int32_t)UNDERRUN_FADE_DEN);
    last_sample = faded;
    return faded;
  }

  __DMB();
  int16_t s0 = ring_buf[r0];
  int16_t s1 = ring_buf[r1];

  int32_t diff = (int32_t)s1 - (int32_t)s0;
  int32_t out = (int32_t)s0 + (int32_t)(((int64_t)diff * (int64_t)(uint32_t)s_rs_phase_q16) >> 16);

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
  uint32_t cyc0 = DWT->CYCCNT;
  g_dbg_fill_calls++;

  uint32_t r = ring_r;
  uint32_t w = ring_w;
  __DMB();

  uint32_t level_u = ring_level_from(w, r);
  uint32_t level_min_local = level_u;

  if (level_u < g_dbg_level_min) g_dbg_level_min = level_u;
  if (level_u > g_dbg_level_max) g_dbg_level_max = level_u;

  uint32_t now = HAL_GetTick();
  uint32_t last_pkt = g_usb_audio_last_packet_ms;
  if ((last_pkt == 0U) || ((now - last_pkt) > 50U)) {
    s_playing = 0;
    s_rs_err_i = 0;
    s_rs_step_q16 = 65536;
  }

  uint8_t reverb_idle_silence = 0U;
  uint32_t last_sig = g_usb_audio_last_signal_ms;
  if ((last_sig != 0U) && ((now - last_sig) > REVERB_IDLE_RESET_MS) &&
      (level_u < (USBD_AUDIO_FREQ / 100U))) {
    reverb_idle_silence = 1U;
  }
  if (reverb_idle_silence) {
    if (s_reverb_idle_reset_done == 0U) {
      Reverb_Reset();
      s_reverb_idle_reset_done = 1U;
    }
  } else {
    s_reverb_idle_reset_done = 0U;
  }

  const int32_t target = (int32_t)RING_TARGET_SAMPLES;
  int32_t err = (int32_t)level_u - target;
  int32_t abs_err = (err >= 0) ? err : -err;
  int32_t deadband = target / 64;
  if (deadband < 32) {
    deadband = 32;
  }

  if (abs_err <= deadband) {
    s_rs_err_i = (s_rs_err_i * 31) / 32;
  } else {
    s_rs_err_i += err;
    if (s_rs_err_i > RS_ERR_I_MAX) s_rs_err_i = RS_ERR_I_MAX;
    if (s_rs_err_i < -RS_ERR_I_MAX) s_rs_err_i = -RS_ERR_I_MAX;
  }

  int64_t p_term = ((int64_t)err * RS_P_GAIN_PPM) / (int64_t)target;
  int64_t i_term = ((int64_t)s_rs_err_i * RS_I_GAIN_PPM) / (int64_t)target;
  int64_t adj_ppm_raw64 = p_term + i_term;
  int32_t adj_ppm_raw;
  if (adj_ppm_raw64 > 2147483647LL) {
    adj_ppm_raw = 2147483647;
  } else if (adj_ppm_raw64 < -2147483648LL) {
    adj_ppm_raw = -2147483648LL;
  } else {
    adj_ppm_raw = (int32_t)adj_ppm_raw64;
  }
  int32_t adj_ppm = adj_ppm_raw;
  if (adj_ppm > RS_PPM_MAX) adj_ppm = RS_PPM_MAX;
  if (adj_ppm < -RS_PPM_MAX) adj_ppm = -RS_PPM_MAX;
  if (adj_ppm != adj_ppm_raw) {
    static uint32_t s_sat_last_ms = 0;
    if ((uint32_t)(now - s_sat_last_ms) > 1000U) {
      g_dbg_event_flags |= (1U << 2);
      s_sat_last_ms = now;
    }
  }

  int32_t step_target_q16 = 65536 + (int32_t)(((int64_t)adj_ppm * 65536) / 1000000LL);
  s_rs_step_q16 += (step_target_q16 - s_rs_step_q16) / 8;
  if (s_rs_step_q16 < 60000) s_rs_step_q16 = 60000;
  if (s_rs_step_q16 > 71000) s_rs_step_q16 = 71000;

  g_dbg_rs_step_ppm = (int32_t)(((int64_t)(s_rs_step_q16 - 65536) * 1000000LL) / 65536LL);
  g_dbg_rs_err = err;
  g_dbg_rs_err_i = s_rs_err_i;
  ProcessReverbControl();

  uint32_t frames = halfwords / 2U;
  g_dbg_i2s_samples_out += frames;
  for (uint32_t i = 0; i < frames; i++) {
    uint32_t w_now = ring_w;
    if (w_now != w) {
      w = w_now;
      __DMB();
      level_u = ring_level_from(w, r);
    }

    int16_t s = resampler_next(&r, w, &level_u);
    int16_t out;
    int16_t wet_s;
    float dry_f;
    float wet_f;
    float out_f;
    float target_mix;

    if (reverb_idle_silence) {
      s = 0;
    }

    dry_f = (float)s;
    wet_s = Reverb_ProcessSample(s);
    wet_f = (float)wet_s * REVERB_GATE_WET_TRIM;

    target_mix = (g_reverb_key_gate_applied != 0U) ? 1.0f : 0.0f;
    s_reverb_gate_mix += (target_mix - s_reverb_gate_mix) * REVERB_GATE_MIX_STEP;
    if (s_reverb_gate_mix < 0.0f) {
      s_reverb_gate_mix = 0.0f;
    } else if (s_reverb_gate_mix > 1.0f) {
      s_reverb_gate_mix = 1.0f;
    }

    s_reverb_dry_env += REVERB_GATE_LEVEL_ENV_A * (absf_local(dry_f) - s_reverb_dry_env);
    s_reverb_wet_env += REVERB_GATE_LEVEL_ENV_A * (absf_local(wet_f) - s_reverb_wet_env);
    if (s_reverb_dry_env < 1.0e-4f) {
      s_reverb_dry_env = 1.0e-4f;
    }
    if (s_reverb_wet_env < 1.0e-4f) {
      s_reverb_wet_env = 1.0e-4f;
    }

    {
      float ratio = s_reverb_dry_env / s_reverb_wet_env;
      float target_comp = ratio;
      if (target_comp < REVERB_GATE_COMP_MIN) {
        target_comp = REVERB_GATE_COMP_MIN;
      } else if (target_comp > REVERB_GATE_COMP_MAX) {
        target_comp = REVERB_GATE_COMP_MAX;
      }
      s_reverb_gate_comp += REVERB_GATE_COMP_SLEW_A * (target_comp - s_reverb_gate_comp);
    }

    out_f = ((1.0f - s_reverb_gate_mix) * dry_f) + (s_reverb_gate_mix * wet_f * s_reverb_gate_comp);
    out = sat16_from_float_local(out_f);

    if (s_muted) {
      out = 0;
    }
    if (level_u < level_min_local) level_min_local = level_u;
    dst[i * 2U + 0U] = out;
    dst[i * 2U + 1U] = out;
    last_sample = out;

    /* Publish consumer progress during long DMA fills so USB write path
       sees fresh free-space instead of waiting until callback end. */
    if ((i & (RING_R_PUBLISH_STRIDE - 1U)) == 0U) {
      __DMB();
      ring_r = r;
    }
  }

  __DMB();
  ring_r = r;

  uint32_t w_final = ring_w;
  __DMB();
  g_usb_audio_ring_level_hw = ring_level_from(w_final, r);
  if (level_min_local < g_dbg_level_min) g_dbg_level_min = level_min_local;

  uint32_t cyc1 = DWT->CYCCNT;
  uint32_t dt = cyc1 - cyc0;
  g_dbg_fill_cycles_last = dt;
  if (dt > g_dbg_fill_cycles_max) {
    g_dbg_fill_cycles_max = dt;
  }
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
  const HAL_I2S_StateTypeDef st = HAL_I2S_GetState(&hi2s2);
  if ((st == HAL_I2S_STATE_BUSY_TX) || (st == HAL_I2S_STATE_BUSY_TX_RX)) {
    s_i2s_started = 1U;
    return;
  }

  memset(i2s_dma_buf, 0, sizeof(i2s_dma_buf));
  if (HAL_I2S_Transmit_DMA(&hi2s2, (uint16_t *)i2s_dma_buf, (uint16_t)I2S_DMA_HALFWORDS_TOTAL) ==
      HAL_OK) {
    s_i2s_started = 1U;
  } else {
    s_i2s_started = 0U;
    g_dbg_event_flags |= (1U << 3);
    DebugBreakOnce(4U);
  }
}

static int8_t AUDIO_Init(uint32_t AudioFreq, uint32_t Volume, uint32_t options) {
  (void)Volume;
  (void)options;

  ring_w = 0;
  ring_r = 0;
  last_sample = 0;
  s_i2s_started = 0;
  s_playing = 0;
  g_usb_audio_last_packet_ms = 0;
  g_usb_audio_last_signal_ms = 0;
  g_usb_audio_ring_level_hw = 0;
  g_usb_audio_ring_capacity_hw = RING_SAMPLES;
  s_rs_phase_q16 = 0;
  s_rs_step_q16 = 65536;
  s_rs_err_i = 0;
  s_reverb_gate_mix = 0.0f;
  s_reverb_dry_env = 1.0e-4f;
  s_reverb_wet_env = 1.0e-4f;
  s_reverb_gate_comp = 1.0f;
  g_dbg_level_min = 0xFFFFFFFF;
  g_dbg_level_max = 0;
  g_underruns = 0;
  g_overruns = 0;
  g_dbg_fill_calls = 0;
  g_dbg_usb_packets = 0;
  g_dbg_event_flags = 0;
  g_dbg_break_reason = 0;
  g_dbg_rs_step_ppm = 0;
  g_dbg_usb_samples_in = 0;
  g_dbg_i2s_samples_out = 0;
  g_dbg_fill_cycles_last = 0;
  g_dbg_fill_cycles_max = 0;
  s_muted = 0;
  s_reverb_idle_reset_done = 0;
  g_reverb_wet_target = REVERB_DEFAULT_WET;
  g_reverb_decay_target = REVERB_DEFAULT_DECAY;
  g_reverb_gain_target = REVERB_DEFAULT_GAIN;
  g_reverb_tail_target = REVERB_DEFAULT_TAIL;
  g_reverb_killdry_target = REVERB_DEFAULT_KILLDRY;
  g_reverb_safety_target = REVERB_DEFAULT_SAFETY;
  g_reverb_fx_mask_target = REVERB_FX_DEFAULT_MASK;
  g_reverb_wet_applied = REVERB_DEFAULT_WET;
  g_reverb_decay_applied = REVERB_DEFAULT_DECAY;
  g_reverb_gain_applied = REVERB_DEFAULT_GAIN;
  g_reverb_tail_applied = REVERB_DEFAULT_TAIL;
  g_reverb_killdry_applied = REVERB_DEFAULT_KILLDRY;
  g_reverb_safety_applied = REVERB_DEFAULT_SAFETY;
  g_reverb_fx_mask_applied = REVERB_FX_DEFAULT_MASK;
  g_reverb_ctrl_seq = 0U;
  g_reverb_ctrl_ack = 0U;
  g_reverb_sat_count = 0U;
  g_reverb_key_gate_target = 0U;
  g_reverb_key_gate_applied = 0U;
  g_reverb_diff_gain_target[0] = REVERB_DEFAULT_DIFF_GAIN0;
  g_reverb_diff_gain_target[1] = REVERB_DEFAULT_DIFF_GAIN1;
  g_reverb_diff_gain_target[2] = REVERB_DEFAULT_DIFF_GAIN2;
  g_reverb_diff_gain_target[3] = REVERB_DEFAULT_DIFF_GAIN3;
  g_reverb_diff_gain_target[4] = REVERB_DEFAULT_DIFF_GAIN4;
  g_reverb_diff_gain_target[5] = REVERB_DEFAULT_DIFF_GAIN5;
  g_reverb_diff_gain_target[6] = REVERB_DEFAULT_DIFF_GAIN6;
  g_reverb_diff_gain_target[7] = REVERB_DEFAULT_DIFF_GAIN7;
  g_reverb_diff_gain_applied[0] = REVERB_DEFAULT_DIFF_GAIN0;
  g_reverb_diff_gain_applied[1] = REVERB_DEFAULT_DIFF_GAIN1;
  g_reverb_diff_gain_applied[2] = REVERB_DEFAULT_DIFF_GAIN2;
  g_reverb_diff_gain_applied[3] = REVERB_DEFAULT_DIFF_GAIN3;
  g_reverb_diff_gain_applied[4] = REVERB_DEFAULT_DIFF_GAIN4;
  g_reverb_diff_gain_applied[5] = REVERB_DEFAULT_DIFF_GAIN5;
  g_reverb_diff_gain_applied[6] = REVERB_DEFAULT_DIFF_GAIN6;
  g_reverb_diff_gain_applied[7] = REVERB_DEFAULT_DIFF_GAIN7;

  Reverb_Init(AudioFreq, g_reverb_wet_target, g_reverb_decay_target, g_reverb_gain_target,
              g_reverb_tail_target, g_reverb_killdry_target);
  Reverb_SetSafety(g_reverb_safety_target);
  Reverb_SetFxMask(g_reverb_fx_mask_target);

  CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk;
  DWT->CTRL |= DWT_CTRL_CYCCNTENA_Msk;
  DWT->CYCCNT = 0U;

  MX_I2S2_Init(AudioFreq);
  return 0;
}

static int8_t AUDIO_DeInit(uint32_t options) {
  (void)options;
  (void)HAL_I2S_DMAStop(&hi2s2);
  Reverb_Reset();
  return 0;
}

static int8_t AUDIO_AudioCmd(uint8_t *pbuf, uint32_t size, uint8_t cmd) {
  (void)pbuf;
  (void)size;
  (void)cmd;
  return 0;
}

static int8_t AUDIO_VolumeCtl(uint8_t vol) {
  (void)vol;
  return 0;
}

static int8_t AUDIO_MuteCtl(uint8_t cmd) {
  s_muted = (cmd != 0U) ? 1U : 0U;
  return 0;
}

static int8_t AUDIO_PeriodicTC(uint8_t *pbuf, uint32_t size, uint8_t cmd) {
  (void)cmd;

  if ((size == 0U) || ((size & 1U) != 0U)) {
    return 0;
  }

  const int16_t *src = (const int16_t *)(const void *)pbuf;
  uint32_t halfwords = size / 2U;
  uint32_t now = HAL_GetTick();
  g_usb_audio_last_packet_ms = now;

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
    g_dbg_usb_samples_in += out_n;
  }

  if (s_playing == 0U) {
    s_rs_err_i = 0;
    s_rs_phase_q16 = 0;
    s_rs_step_q16 = 65536;
  }
  s_playing = 1;
  g_dbg_usb_packets++;

  if (!s_i2s_started) {
    uint32_t lvl = ring_level();
    if (lvl >= RING_TARGET_SAMPLES) {
      StartI2SIfNeeded();
    }
  }

  const int32_t SIGNAL_THRESHOLD = 300;
  if (peak_abs >= SIGNAL_THRESHOLD) {
    g_usb_audio_last_signal_ms = now;
    s_reverb_idle_reset_done = 0U;
  }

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

  g_dbg_event_flags |= (1U << 3);
  DebugBreakOnce(4U);

  (void)HAL_I2S_DMAStop(hi2s);
  s_i2s_started = 0;
}
