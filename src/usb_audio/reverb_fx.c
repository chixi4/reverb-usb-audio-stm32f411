#include "reverb_fx.h"

#include <string.h>

/* Densely-diffused mono hall:
 * input HP -> pre-delay -> early reflections -> 4 all-pass diffusers
 * -> 4-line modulated FDN with damping/DC blocking -> tone shaping -> soft limiter.
 *
 * Delay memories are int16 to keep RAM under control on STM32F411.
 * Internal math is float to avoid fixed-point overflow and reduce harsh distortion.
 */

#define Q15_TO_F (1.0f / 32768.0f)
#define F_TO_Q15 32767.0f

#define RVB_PRE_MAX   2048U
#define RVB_EARLY_MAX 1536U

#define RVB_NUM_DIFF 4U
#define RVB_NUM_TANK 4U

#define RVB_DIFF0_LEN 149U
#define RVB_DIFF1_LEN 211U
#define RVB_DIFF2_LEN 307U
#define RVB_DIFF3_LEN 421U

#define RVB_TANK0_LEN 1783U
#define RVB_TANK1_LEN 1999U
#define RVB_TANK2_LEN 2239U
#define RVB_TANK3_LEN 2477U

/* Gentle state smoothing prevents zipper noise when GUI updates values quickly. */
#define RVB_SLEW_WET  0.0012f
#define RVB_SLEW_FB   0.00025f
#define RVB_SLEW_DAMP 0.00025f
#define RVB_SLEW_GAIN 0.0010f

/* Fixed voicing knobs tuned for a smoother long-tail character. */
#define RVB_INPUT_DRIVE 0.58f
#define RVB_WET_MAX     0.95f
#define RVB_GAIN_MIN_PCT 40U
#define RVB_GAIN_MAX_PCT 200U
#define RVB_DCBLOCK_A   0.9955f
#define RVB_TONE_LP_A   0.18f
#define RVB_DENORM_EPS  1.0e-12f

/* Early reflection taps (in samples @48k base) and gains. */
static const uint16_t s_early_taps[6] = {31U, 79U, 149U, 211U, 331U, 421U};
/* Keep total energy <= 1.0 to avoid overdriving the diffuser. */
static const float s_early_gains[6] = {0.21f, 0.17f, 0.13f, 0.10f, 0.07f, 0.05f};

static const float s_diff_gains[RVB_NUM_DIFF] = {0.70f, 0.66f, 0.62f, 0.58f};
static const uint16_t s_diff_lens[RVB_NUM_DIFF] = {
    RVB_DIFF0_LEN,
    RVB_DIFF1_LEN,
    RVB_DIFF2_LEN,
    RVB_DIFF3_LEN,
};

static const uint16_t s_tank_lens[RVB_NUM_TANK] = {
    RVB_TANK0_LEN,
    RVB_TANK1_LEN,
    RVB_TANK2_LEN,
    RVB_TANK3_LEN,
};

static const uint8_t s_mod_depth[RVB_NUM_TANK] = {2U, 3U, 4U, 5U};

static int16_t s_predelay[RVB_PRE_MAX];
static int16_t s_early[RVB_EARLY_MAX];

static int16_t s_diff0[RVB_DIFF0_LEN];
static int16_t s_diff1[RVB_DIFF1_LEN];
static int16_t s_diff2[RVB_DIFF2_LEN];
static int16_t s_diff3[RVB_DIFF3_LEN];
static int16_t *const s_diff_bufs[RVB_NUM_DIFF] = {s_diff0, s_diff1, s_diff2, s_diff3};

static int16_t s_tank0[RVB_TANK0_LEN];
static int16_t s_tank1[RVB_TANK1_LEN];
static int16_t s_tank2[RVB_TANK2_LEN];
static int16_t s_tank3[RVB_TANK3_LEN];
static int16_t *const s_tank_bufs[RVB_NUM_TANK] = {s_tank0, s_tank1, s_tank2, s_tank3};

static uint16_t s_predelay_len = RVB_PRE_MAX;
static uint16_t s_predelay_idx = 0U;
static uint16_t s_early_idx = 0U;
static uint16_t s_diff_idx[RVB_NUM_DIFF];
static uint16_t s_tank_idx[RVB_NUM_TANK];

static float s_tank_lp[RVB_NUM_TANK];
static float s_tank_hp_x[RVB_NUM_TANK];
static float s_tank_hp_y[RVB_NUM_TANK];

static uint32_t s_lfo_phase[RVB_NUM_TANK];
static uint32_t s_lfo_inc[RVB_NUM_TANK];

static float s_in_hp_x = 0.0f;
static float s_in_hp_y = 0.0f;
static float s_out_hp_x = 0.0f;
static float s_out_hp_y = 0.0f;
static float s_tone_lp = 0.0f;

static uint8_t s_wet_pct = REVERB_DEFAULT_WET;
static uint8_t s_decay_pct = REVERB_DEFAULT_DECAY;
static uint8_t s_gain_pct = REVERB_DEFAULT_GAIN;
static float s_wet_cur = 0.0f;
static float s_wet_tgt = 0.0f;
static float s_fb_cur = 0.45f;
static float s_fb_tgt = 0.45f;
static float s_damp_cur = 0.30f;
static float s_damp_tgt = 0.30f;
static float s_gain_cur = 1.0f;
static float s_gain_tgt = 1.0f;

static ReverbStats s_stats;
static uint8_t s_inited = 0U;

static float absf(float x) { return (x >= 0.0f) ? x : -x; }

static float zap_denorm(float x) {
  if ((x > -RVB_DENORM_EPS) && (x < RVB_DENORM_EPS)) {
    return 0.0f;
  }
  return x;
}

static float soft_sat(float x) {
  float a = absf(x);
  return x / (1.0f + 0.5f * a);
}

static uint8_t clamp_pct(int32_t v) {
  if (v < 0) {
    return 0U;
  }
  if (v > 100) {
    return 100U;
  }
  return (uint8_t)v;
}

static uint8_t clamp_gain_pct(int32_t v) {
  if (v < (int32_t)RVB_GAIN_MIN_PCT) {
    return (uint8_t)RVB_GAIN_MIN_PCT;
  }
  if (v > (int32_t)RVB_GAIN_MAX_PCT) {
    return (uint8_t)RVB_GAIN_MAX_PCT;
  }
  return (uint8_t)v;
}

static int16_t sat16_from_float(float x) {
  float y = x * F_TO_Q15;
  if (y > 32767.0f) {
    s_stats.sat_count++;
    return 32767;
  }
  if (y < -32768.0f) {
    s_stats.sat_count++;
    return -32768;
  }
  if (y >= 0.0f) {
    y += 0.5f;
  } else {
    y -= 0.5f;
  }
  return (int16_t)y;
}

static float q15_to_float(int16_t x) { return (float)x * Q15_TO_F; }

static float dc_block(float x, float *x1, float *y1) {
  float y = x - *x1 + (RVB_DCBLOCK_A * *y1);
  y = zap_denorm(y);
  *x1 = x;
  *y1 = y;
  return y;
}

static float map_wet(uint8_t pct) {
  float x = (float)pct * 0.01f;
  float smooth = x * x * (3.0f - 2.0f * x); /* smoothstep */
  return RVB_WET_MAX * smooth;
}

static float map_feedback(uint8_t pct) {
  float x = (float)pct * 0.01f;
  float x2 = x * x;
  float x3 = x2 * x;
  return 0.42f + (0.50f * (0.45f * x2 + 0.55f * x3));
}

static float map_damp(uint8_t pct) {
  float x = (float)pct * 0.01f;
  /* Higher decay gets darker feedback to avoid metallic ringing. */
  return 0.40f - (0.18f * x);
}

static float map_gain(uint8_t gain_pct) { return (float)gain_pct * 0.01f; }

static void slew(float *cur, float tgt, float amount) {
  if (!cur) {
    return;
  }
  *cur += (tgt - *cur) * amount;
}

static float allpass_process(int16_t *buf, uint16_t len, uint16_t *idx, float x, float g) {
  uint16_t i = *idx;
  float d = q15_to_float(buf[i]);
  float v = x + (g * d);
  float y = d - (g * v);
  buf[i] = sat16_from_float(soft_sat(v));

  i++;
  if (i >= len) {
    i = 0U;
  }
  *idx = i;
  return y;
}

static float tank_read_modulated(uint32_t line) {
  uint16_t len = s_tank_lens[line];
  uint16_t w = s_tank_idx[line];
  int16_t *buf = s_tank_bufs[line];

  s_lfo_phase[line] += s_lfo_inc[line];
  uint16_t p = (uint16_t)(s_lfo_phase[line] >> 16);
  int32_t tri = (p < 32768U) ? ((int32_t)p * 2 - 32768) : (98303 - (int32_t)p * 2);
  int32_t mod = (tri * (int32_t)s_mod_depth[line]) >> 15;

  int32_t ridx = (int32_t)w + mod;
  while (ridx < 0) {
    ridx += (int32_t)len;
  }
  while (ridx >= (int32_t)len) {
    ridx -= (int32_t)len;
  }

  return q15_to_float(buf[(uint16_t)ridx]);
}

static void tank_write(uint32_t line, float x) {
  uint16_t w = s_tank_idx[line];
  uint16_t len = s_tank_lens[line];
  s_tank_bufs[line][w] = sat16_from_float(soft_sat(x));
  w++;
  if (w >= len) {
    w = 0U;
  }
  s_tank_idx[line] = w;
}

void Reverb_Reset(void) {
  (void)memset(s_predelay, 0, sizeof(s_predelay));
  (void)memset(s_early, 0, sizeof(s_early));
  (void)memset(s_diff0, 0, sizeof(s_diff0));
  (void)memset(s_diff1, 0, sizeof(s_diff1));
  (void)memset(s_diff2, 0, sizeof(s_diff2));
  (void)memset(s_diff3, 0, sizeof(s_diff3));
  (void)memset(s_tank0, 0, sizeof(s_tank0));
  (void)memset(s_tank1, 0, sizeof(s_tank1));
  (void)memset(s_tank2, 0, sizeof(s_tank2));
  (void)memset(s_tank3, 0, sizeof(s_tank3));
  (void)memset(s_diff_idx, 0, sizeof(s_diff_idx));
  (void)memset(s_tank_idx, 0, sizeof(s_tank_idx));
  (void)memset(s_tank_lp, 0, sizeof(s_tank_lp));
  (void)memset(s_tank_hp_x, 0, sizeof(s_tank_hp_x));
  (void)memset(s_tank_hp_y, 0, sizeof(s_tank_hp_y));

  s_predelay_idx = 0U;
  s_early_idx = 0U;
  s_in_hp_x = 0.0f;
  s_in_hp_y = 0.0f;
  s_out_hp_x = 0.0f;
  s_out_hp_y = 0.0f;
  s_tone_lp = 0.0f;
  s_stats.sat_count = 0U;

  s_lfo_phase[0] = 0x12345678U;
  s_lfo_phase[1] = 0x34567812U;
  s_lfo_phase[2] = 0x56781234U;
  s_lfo_phase[3] = 0x78123456U;
}

void Reverb_Init(uint32_t sample_rate_hz, uint8_t wet_pct, uint8_t decay_pct, uint8_t gain_pct) {
  uint32_t pre = (sample_rate_hz * 22U) / 1000U; /* ~22 ms at 48 kHz */
  if (pre < 96U) {
    pre = 96U;
  }
  if (pre > RVB_PRE_MAX) {
    pre = RVB_PRE_MAX;
  }
  s_predelay_len = (uint16_t)pre;

  s_wet_pct = clamp_pct((int32_t)wet_pct);
  s_decay_pct = clamp_pct((int32_t)decay_pct);
  s_gain_pct = clamp_gain_pct((int32_t)gain_pct);
  s_stats.wet_pct = s_wet_pct;
  s_stats.decay_pct = s_decay_pct;
  s_stats.gain_pct = s_gain_pct;

  s_wet_tgt = map_wet(s_wet_pct);
  s_fb_tgt = map_feedback(s_decay_pct);
  s_damp_tgt = map_damp(s_decay_pct);
  s_gain_tgt = map_gain(s_gain_pct);
  s_wet_cur = s_wet_tgt;
  s_fb_cur = s_fb_tgt;
  s_damp_cur = s_damp_tgt;
  s_gain_cur = s_gain_tgt;

  static const float lfo_rates[RVB_NUM_TANK] = {0.11f, 0.14f, 0.18f, 0.23f};
  if (sample_rate_hz == 0U) {
    sample_rate_hz = 48000U;
  }
  for (uint32_t i = 0U; i < RVB_NUM_TANK; i++) {
    double inc = ((double)lfo_rates[i] * 4294967296.0) / (double)sample_rate_hz;
    if (inc < 1.0) {
      inc = 1.0;
    }
    s_lfo_inc[i] = (uint32_t)inc;
  }

  Reverb_Reset();
  s_inited = 1U;
}

void Reverb_SetParams(uint8_t wet_pct, uint8_t decay_pct, uint8_t gain_pct) {
  s_wet_pct = clamp_pct((int32_t)wet_pct);
  s_decay_pct = clamp_pct((int32_t)decay_pct);
  s_gain_pct = clamp_gain_pct((int32_t)gain_pct);
  s_stats.wet_pct = s_wet_pct;
  s_stats.decay_pct = s_decay_pct;
  s_stats.gain_pct = s_gain_pct;

  s_wet_tgt = map_wet(s_wet_pct);
  s_fb_tgt = map_feedback(s_decay_pct);
  s_damp_tgt = map_damp(s_decay_pct);
  s_gain_tgt = map_gain(s_gain_pct);
}

void Reverb_GetParams(uint8_t *wet_pct, uint8_t *decay_pct, uint8_t *gain_pct) {
  if (wet_pct) {
    *wet_pct = s_wet_pct;
  }
  if (decay_pct) {
    *decay_pct = s_decay_pct;
  }
  if (gain_pct) {
    *gain_pct = s_gain_pct;
  }
}

void Reverb_GetStats(ReverbStats *stats) {
  if (!stats) {
    return;
  }
  *stats = s_stats;
}

int16_t Reverb_ProcessSample(int16_t in_sample) {
  if (s_inited == 0U) {
    return in_sample;
  }

  slew(&s_wet_cur, s_wet_tgt, RVB_SLEW_WET);
  slew(&s_fb_cur, s_fb_tgt, RVB_SLEW_FB);
  slew(&s_damp_cur, s_damp_tgt, RVB_SLEW_DAMP);
  slew(&s_gain_cur, s_gain_tgt, RVB_SLEW_GAIN);

  float dry = q15_to_float(in_sample);
  float x = dc_block(dry, &s_in_hp_x, &s_in_hp_y) * RVB_INPUT_DRIVE;

  float pre = q15_to_float(s_predelay[s_predelay_idx]);
  s_predelay[s_predelay_idx] = sat16_from_float(x);
  s_predelay_idx++;
  if (s_predelay_idx >= s_predelay_len) {
    s_predelay_idx = 0U;
  }

  s_early[s_early_idx] = sat16_from_float(pre);
  float early = 0.0f;
  for (uint32_t i = 0U; i < 6U; i++) {
    int32_t ridx = (int32_t)s_early_idx - (int32_t)s_early_taps[i];
    while (ridx < 0) {
      ridx += (int32_t)RVB_EARLY_MAX;
    }
    early += s_early_gains[i] * q15_to_float(s_early[(uint16_t)ridx]);
  }
  s_early_idx++;
  if (s_early_idx >= RVB_EARLY_MAX) {
    s_early_idx = 0U;
  }

  float excite = pre + (0.25f * early);
  for (uint32_t i = 0U; i < RVB_NUM_DIFF; i++) {
    excite = allpass_process(s_diff_bufs[i], s_diff_lens[i], &s_diff_idx[i], excite, s_diff_gains[i]);
  }

  float y[RVB_NUM_TANK];
  float sum = 0.0f;
  for (uint32_t i = 0U; i < RVB_NUM_TANK; i++) {
    y[i] = tank_read_modulated(i);
    sum += y[i];
  }

  const float hh_gain = 2.0f / (float)RVB_NUM_TANK;
  for (uint32_t i = 0U; i < RVB_NUM_TANK; i++) {
    float mix = (hh_gain * sum) - y[i];
    float lp = s_tank_lp[i] + (s_damp_cur * (mix - s_tank_lp[i]));
    s_tank_lp[i] = lp;

    float hp = lp - s_tank_hp_x[i] + (RVB_DCBLOCK_A * s_tank_hp_y[i]);
    s_tank_hp_x[i] = lp;
    s_tank_hp_y[i] = hp;

    float fb = hp * s_fb_cur;
    float in_tank = (((i & 1U) == 0U) ? excite : -excite) + (0.14f * early) + fb;
    in_tank *= 0.82f;
    in_tank = zap_denorm(in_tank);
    tank_write(i, in_tank);
  }

  float late = (0.38f * y[0]) - (0.30f * y[1]) + (0.24f * y[2]) - (0.20f * y[3]);
  float wet_sig = late + (0.20f * early);
  s_tone_lp += RVB_TONE_LP_A * (wet_sig - s_tone_lp);
  s_tone_lp = zap_denorm(s_tone_lp);
  float wet_post = dc_block(s_tone_lp, &s_out_hp_x, &s_out_hp_y);

  /* Wet-heavy presets naturally lose loudness because dry path is reduced and
     late tail has lower RMS. Apply wet-dependent compensation plus user gain. */
  float wet = s_wet_cur;
  float wet2 = wet * wet;
  float dry_mix = 1.0f - (0.58f * wet);
  float wet_mix = wet * (1.0f + (0.95f * wet) + (0.45f * wet2));
  float out = (dry_mix * dry) + (wet_mix * wet_post);
  out *= s_gain_cur;

  /* Smooth limiter: less buzzy than hard clipping under high wet/decay settings. */
  float a = absf(out);
  out = out / (1.0f + (0.35f * a));
  if (out > 1.0f) {
    out = 1.0f;
  } else if (out < -1.0f) {
    out = -1.0f;
  }

  return sat16_from_float(out);
}
