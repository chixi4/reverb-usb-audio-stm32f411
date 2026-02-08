#include "reverb_fx.h"

#include <string.h>

/* Baseline mono hall algorithm.
 * Structure:
 * input HP -> optional pre-delay -> optional early reflections -> optional multi diffusers
 * -> 4-line modulated FDN (optional feedback)
 * -> optional no-feedback washout extension (long feed-forward taps)
 * -> optional tone -> optional output HP -> optional limiter.
 */

#define Q15_TO_F (1.0f / 32768.0f)
#define F_TO_Q15 32767.0f

#define RVB_PRE_MAX   2048U
#define RVB_EARLY_MAX 1536U

#define RVB_NUM_DIFF 8U
#define RVB_MAX_DIFF 8U
#define RVB_NUM_TANK 4U

#if (RVB_NUM_DIFF > RVB_MAX_DIFF)
#error "RVB_NUM_DIFF exceeds RVB_MAX_DIFF"
#endif

#define RVB_DIFF0_LEN 277U
#define RVB_DIFF1_LEN 401U
#define RVB_DIFF2_LEN 613U
#define RVB_DIFF3_LEN 887U
#define RVB_DIFF4_LEN 1279U
#define RVB_DIFF5_LEN 1823U
#define RVB_DIFF6_LEN 157U
#define RVB_DIFF7_LEN 239U

#define RVB_TANK0_LEN 1783U
#define RVB_TANK1_LEN 1999U
#define RVB_TANK2_LEN 2239U
#define RVB_TANK3_LEN 2477U

#define RVB_SLEW_WET  0.0012f
#define RVB_SLEW_FB   0.00025f
#define RVB_SLEW_DAMP 0.00025f
#define RVB_SLEW_GAIN 0.0010f
#define RVB_SLEW_TAIL 0.00025f
#define RVB_SLEW_KDRY 0.00150f

#define RVB_WASH_BUF_LEN   8192U
#define RVB_WASH_DECIM_MIN 4U
#define RVB_WASH_DECIM_MAX 14U

#define RVB_WASH_MIN_TAIL_SCALE 0.35f
#define RVB_WASH_MAX_TAIL_SCALE 1.70f

#define RVB_LITE_BUF_LEN 2048U
#define RVB_LITE_TAP0    389U
#define RVB_LITE_TAP1    1201U
#define RVB_LITE_LP_A    0.06f

#define RVB_INPUT_DRIVE 0.58f
#define RVB_WET_MAX     0.95f
#define RVB_DCBLOCK_A   0.9955f
#define RVB_TONE_LP_A   0.18f
#define RVB_DENORM_EPS  1.0e-12f

#define RVB_BASELINE_MAX_WET       REVERB_MAX_WET
#define RVB_BASELINE_MAX_DECAY     100U
#define RVB_BASELINE_MAX_GAIN      REVERB_MAX_GAIN

static const uint16_t s_early_taps[6] = {31U, 79U, 149U, 211U, 331U, 421U};
static const float s_early_gains[6] = {0.21f, 0.17f, 0.13f, 0.10f, 0.07f, 0.05f};

static float s_diff_gains[RVB_MAX_DIFF] = {
    (float)REVERB_DEFAULT_DIFF_GAIN0 * 0.001f,
    (float)REVERB_DEFAULT_DIFF_GAIN1 * 0.001f,
    (float)REVERB_DEFAULT_DIFF_GAIN2 * 0.001f,
    (float)REVERB_DEFAULT_DIFF_GAIN3 * 0.001f,
    (float)REVERB_DEFAULT_DIFF_GAIN4 * 0.001f,
    (float)REVERB_DEFAULT_DIFF_GAIN5 * 0.001f,
    (float)REVERB_DEFAULT_DIFF_GAIN6 * 0.001f,
    (float)REVERB_DEFAULT_DIFF_GAIN7 * 0.001f,
};
static const uint16_t s_diff_lens[RVB_MAX_DIFF] = {
    RVB_DIFF0_LEN,
    RVB_DIFF1_LEN,
    RVB_DIFF2_LEN,
    RVB_DIFF3_LEN,
    RVB_DIFF4_LEN,
    RVB_DIFF5_LEN,
    RVB_DIFF6_LEN,
    RVB_DIFF7_LEN,
};

static const uint16_t s_tank_lens[RVB_NUM_TANK] = {
    RVB_TANK0_LEN,
    RVB_TANK1_LEN,
    RVB_TANK2_LEN,
    RVB_TANK3_LEN,
};

static const uint8_t s_mod_depth[RVB_NUM_TANK] = {2U, 3U, 4U, 5U};
static const float s_lfo_rates[RVB_NUM_TANK] = {0.11f, 0.14f, 0.18f, 0.23f};

static int16_t s_predelay[RVB_PRE_MAX];
static int16_t s_early[RVB_EARLY_MAX];

static int16_t s_diff0[RVB_DIFF0_LEN];
static int16_t s_diff1[RVB_DIFF1_LEN];
static int16_t s_diff2[RVB_DIFF2_LEN];
static int16_t s_diff3[RVB_DIFF3_LEN];
static int16_t s_diff4[RVB_DIFF4_LEN];
static int16_t s_diff5[RVB_DIFF5_LEN];
static int16_t s_diff6[RVB_DIFF6_LEN];
static int16_t s_diff7[RVB_DIFF7_LEN];
static int16_t *const s_diff_bufs[RVB_MAX_DIFF] = {s_diff0, s_diff1, s_diff2, s_diff3, s_diff4, s_diff5,
                                                   s_diff6, s_diff7};

static int16_t s_tank0[RVB_TANK0_LEN];
static int16_t s_tank1[RVB_TANK1_LEN];
static int16_t s_tank2[RVB_TANK2_LEN];
static int16_t s_tank3[RVB_TANK3_LEN];
static int16_t *const s_tank_bufs[RVB_NUM_TANK] = {s_tank0, s_tank1, s_tank2, s_tank3};

static int16_t s_wash_buf[RVB_WASH_BUF_LEN];
static int16_t s_lite_buf[RVB_LITE_BUF_LEN];

static uint16_t s_predelay_len = RVB_PRE_MAX;
static uint16_t s_predelay_idx = 0U;
static uint16_t s_early_idx = 0U;
static uint16_t s_diff_idx[RVB_MAX_DIFF];
static uint16_t s_tank_idx[RVB_NUM_TANK];
static uint16_t s_wash_wr = 0U;
static uint8_t s_wash_phase = 0U;
static uint16_t s_lite_wr = 0U;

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
static float s_wash_acc = 0.0f;
static float s_lite_lp = 0.0f;

static uint16_t s_wet_pct = REVERB_DEFAULT_WET;
static uint16_t s_decay_pct = REVERB_DEFAULT_DECAY;
static uint16_t s_gain_pct = REVERB_DEFAULT_GAIN;
static uint16_t s_tail_pct = REVERB_DEFAULT_TAIL;
static uint16_t s_killdry = REVERB_DEFAULT_KILLDRY;
static uint16_t s_safety = REVERB_DEFAULT_SAFETY;
static uint32_t s_fx_mask = REVERB_FX_DEFAULT_MASK;

static float s_wet_cur = 0.0f;
static float s_wet_tgt = 0.0f;
static float s_fb_cur = 0.45f;
static float s_fb_tgt = 0.45f;
static float s_damp_cur = 0.30f;
static float s_damp_tgt = 0.30f;
static float s_gain_cur = 1.0f;
static float s_gain_tgt = 1.0f;
static float s_tail_cur = 1.0f;
static float s_tail_tgt = 1.0f;
static float s_killdry_cur = 0.0f;
static float s_killdry_tgt = 0.0f;

static uint32_t s_sample_rate_hz = 48000U;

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
  return x / (1.0f + (0.5f * a));
}

static uint16_t clamp_wet_pct(int32_t v) {
  if (v < 0) {
    return 0U;
  }
  if (v > (int32_t)RVB_BASELINE_MAX_WET) {
    return RVB_BASELINE_MAX_WET;
  }
  return (uint16_t)v;
}

static uint16_t clamp_decay_pct(int32_t v) {
  if (v < 0) {
    return 0U;
  }
  if (v > (int32_t)RVB_BASELINE_MAX_DECAY) {
    return RVB_BASELINE_MAX_DECAY;
  }
  return (uint16_t)v;
}

static uint16_t clamp_gain_pct(int32_t v) {
  if (v < (int32_t)REVERB_MIN_GAIN) {
    return (uint16_t)REVERB_MIN_GAIN;
  }
  if (v > (int32_t)RVB_BASELINE_MAX_GAIN) {
    return RVB_BASELINE_MAX_GAIN;
  }
  return (uint16_t)v;
}

static uint16_t clamp_tail_pct(int32_t v) {
  if (v < 0) {
    return 0U;
  }
  if (v > (int32_t)REVERB_MAX_TAIL) {
    return (uint16_t)REVERB_MAX_TAIL;
  }
  return (uint16_t)v;
}

static uint16_t clamp_killdry(int32_t v) {
  if (v <= 0) {
    return 0U;
  }
  if (v >= (int32_t)REVERB_MAX_KILLDRY) {
    return REVERB_MAX_KILLDRY;
  }
  return (uint16_t)v;
}

static uint16_t clamp_safety(int32_t v) {
  if (v <= 0) {
    return 0U;
  }
  if (v >= (int32_t)REVERB_MAX_SAFETY) {
    return REVERB_MAX_SAFETY;
  }
  return (uint16_t)v;
}

static uint8_t fx_enabled(uint32_t fx_flag) {
  return ((s_fx_mask & fx_flag) != 0U) ? 1U : 0U;
}

static uint8_t fx_is_early_diff_only(void) {
  const uint32_t required = REVERB_FX_EARLY | REVERB_FX_DIFFUSER;
  return ((s_fx_mask & REVERB_FX_ALL_MASK) == required) ? 1U : 0U;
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

static float map_wet(uint16_t pct) {
  if (pct <= 100U) {
    float x = (float)pct * 0.01f;
    float smooth = x * x * (3.0f - (2.0f * x));
    return RVB_WET_MAX * smooth;
  }

  {
    float x = (float)(pct - 100U) / (float)(REVERB_MAX_WET - 100U);
    if (x < 0.0f) {
      x = 0.0f;
    } else if (x > 1.0f) {
      x = 1.0f;
    }
    return RVB_WET_MAX + (0.13f * x);
  }
}

static float map_feedback(uint16_t pct) {
  float x = (float)pct * 0.01f;
  float x2 = x * x;
  float x3 = x2 * x;
  return 0.42f + (0.50f * (0.45f * x2 + 0.55f * x3));
}

static float map_damp(uint16_t pct) {
  float x = (float)pct * 0.01f;
  return 0.40f - (0.18f * x);
}

static float map_gain(uint16_t pct) { return (float)pct * 0.01f; }

static float map_tail_scale(uint16_t pct) {
  if (pct <= 100U) {
    float x = (float)pct * 0.01f;
    return 0.35f + (0.65f * x);
  }
  if (pct <= 200U) {
    float x = (float)(pct - 100U) * 0.01f;
    return 1.00f + (0.25f * x * x);
  }
  {
    float x = (float)(pct - 200U) / (float)(REVERB_MAX_TAIL - 200U);
    return 1.25f + (0.45f * x * x);
  }
}

static float map_wash_tail(uint16_t pct) {
  float t = map_tail_scale(pct);
  float x = (t - RVB_WASH_MIN_TAIL_SCALE) / (RVB_WASH_MAX_TAIL_SCALE - RVB_WASH_MIN_TAIL_SCALE);
  if (x < 0.0f) {
    x = 0.0f;
  } else if (x > 1.0f) {
    x = 1.0f;
  }
  return x;
}

static float washout_process(float in) {
  uint32_t sr;
  float sr_scale;
  uint32_t decim;
  float ext;
  uint32_t d0;
  uint32_t d1;
  uint16_t r0;
  uint16_t r1;
  float y;
  float tail;

  if (fx_enabled(REVERB_FX_WASHOUT) == 0U) {
    return in;
  }
  if (fx_enabled(REVERB_FX_FEEDBACK) != 0U) {
    return in;
  }

  ext = map_wash_tail(s_tail_pct);
  decim = (uint32_t)(RVB_WASH_DECIM_MIN + (uint32_t)((RVB_WASH_DECIM_MAX - RVB_WASH_DECIM_MIN) * ext));
  if (decim < RVB_WASH_DECIM_MIN) {
    decim = RVB_WASH_DECIM_MIN;
  }
  if (decim > RVB_WASH_DECIM_MAX) {
    decim = RVB_WASH_DECIM_MAX;
  }

  if (s_wash_phase == 0U) {
    s_wash_buf[s_wash_wr] = sat16_from_float(in);
    s_wash_wr++;
    if (s_wash_wr >= RVB_WASH_BUF_LEN) {
      s_wash_wr = 0U;
    }
  }
  s_wash_phase++;
  if (s_wash_phase >= decim) {
    s_wash_phase = 0U;
  }

  tail = ext;

  sr = s_sample_rate_hz;
  if (sr < 8000U) {
    sr = 48000U;
  }
  sr_scale = (float)sr / 48000.0f;

  d0 = (uint32_t)((900.0f + (1500.0f * tail)) * sr_scale);
  d1 = (uint32_t)((3000.0f + (5000.0f * tail)) * sr_scale);

  if (d0 >= RVB_WASH_BUF_LEN) {
    d0 = RVB_WASH_BUF_LEN - 1U;
  }
  if (d1 >= RVB_WASH_BUF_LEN) {
    d1 = RVB_WASH_BUF_LEN - 1U;
  }
  r0 = (uint16_t)((s_wash_wr + RVB_WASH_BUF_LEN - (uint16_t)d0) % RVB_WASH_BUF_LEN);
  r1 = (uint16_t)((s_wash_wr + RVB_WASH_BUF_LEN - (uint16_t)d1) % RVB_WASH_BUF_LEN);

  y = in;
  y += ((0.30f + 0.30f * tail) * q15_to_float(s_wash_buf[r0]));
  y += ((0.18f + 0.22f * tail) * q15_to_float(s_wash_buf[r1]));

  s_wash_acc += 0.010f * (y - s_wash_acc);
  y -= s_wash_acc;
  return y;
}

static float lite_cluster_process(float excite, float early) {
  uint32_t sr;
  float sr_scale;
  uint32_t d0;
  uint32_t d1;
  uint16_t r0;
  uint16_t r1;
  float y;

  sr = s_sample_rate_hz;
  if (sr < 8000U) {
    sr = 48000U;
  }
  sr_scale = (float)sr / 48000.0f;

  d0 = (uint32_t)((float)RVB_LITE_TAP0 * sr_scale);
  d1 = (uint32_t)((float)RVB_LITE_TAP1 * sr_scale);

  if (d0 < 1U) {
    d0 = 1U;
  }
  if (d1 < 1U) {
    d1 = 1U;
  }
  if (d0 >= RVB_LITE_BUF_LEN) {
    d0 = RVB_LITE_BUF_LEN - 1U;
  }
  if (d1 >= RVB_LITE_BUF_LEN) {
    d1 = RVB_LITE_BUF_LEN - 1U;
  }

  s_lite_buf[s_lite_wr] = sat16_from_float(excite);
  s_lite_wr++;
  if (s_lite_wr >= RVB_LITE_BUF_LEN) {
    s_lite_wr = 0U;
  }

  r0 = (uint16_t)((s_lite_wr + RVB_LITE_BUF_LEN - (uint16_t)d0) % RVB_LITE_BUF_LEN);
  r1 = (uint16_t)((s_lite_wr + RVB_LITE_BUF_LEN - (uint16_t)d1) % RVB_LITE_BUF_LEN);

  y = (0.72f * excite) + (0.22f * early);
  y += 0.19f * q15_to_float(s_lite_buf[r0]);
  y += 0.08f * q15_to_float(s_lite_buf[r1]);

  s_lite_lp += RVB_LITE_LP_A * (y - s_lite_lp);
  s_lite_lp = zap_denorm(s_lite_lp);
  return (0.84f * y) + (0.16f * s_lite_lp);
}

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
  {
    int32_t mod = 0;
    if (fx_enabled(REVERB_FX_MODULATION) != 0U) {
      uint16_t p = (uint16_t)(s_lfo_phase[line] >> 16);
      int32_t tri = (p < 32768U) ? (((int32_t)p << 1) - 32768) : (98303 - ((int32_t)p << 1));
      mod = (tri * (int32_t)s_mod_depth[line]) >> 15;
    }

    {
      int32_t ridx = (int32_t)w + mod;
      while (ridx < 0) {
        ridx += (int32_t)len;
      }
      while (ridx >= (int32_t)len) {
        ridx -= (int32_t)len;
      }
      return q15_to_float(buf[(uint16_t)ridx]);
    }
  }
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
  (void)memset(s_diff4, 0, sizeof(s_diff4));
  (void)memset(s_diff5, 0, sizeof(s_diff5));
  (void)memset(s_diff6, 0, sizeof(s_diff6));
  (void)memset(s_diff7, 0, sizeof(s_diff7));
  (void)memset(s_tank0, 0, sizeof(s_tank0));
  (void)memset(s_tank1, 0, sizeof(s_tank1));
  (void)memset(s_tank2, 0, sizeof(s_tank2));
  (void)memset(s_tank3, 0, sizeof(s_tank3));
  (void)memset(s_wash_buf, 0, sizeof(s_wash_buf));
  (void)memset(s_lite_buf, 0, sizeof(s_lite_buf));
  (void)memset(s_diff_idx, 0, sizeof(s_diff_idx));
  (void)memset(s_tank_idx, 0, sizeof(s_tank_idx));
  (void)memset(s_tank_lp, 0, sizeof(s_tank_lp));
  (void)memset(s_tank_hp_x, 0, sizeof(s_tank_hp_x));
  (void)memset(s_tank_hp_y, 0, sizeof(s_tank_hp_y));

  s_predelay_idx = 0U;
  s_early_idx = 0U;
  s_wash_wr = 0U;
  s_wash_phase = 0U;
  s_lite_wr = 0U;
  s_in_hp_x = 0.0f;
  s_in_hp_y = 0.0f;
  s_out_hp_x = 0.0f;
  s_out_hp_y = 0.0f;
  s_tone_lp = 0.0f;
  s_wash_acc = 0.0f;
  s_lite_lp = 0.0f;
  s_stats.sat_count = 0U;

  s_lfo_phase[0] = 0x12345678U;
  s_lfo_phase[1] = 0x34567812U;
  s_lfo_phase[2] = 0x56781234U;
  s_lfo_phase[3] = 0x78123456U;
}

void Reverb_Init(uint32_t sample_rate_hz, uint16_t wet_pct, uint16_t decay_pct,
                 uint16_t gain_pct, uint16_t tail_pct, uint16_t killdry) {
  uint32_t pre = (sample_rate_hz * 22U) / 1000U;
  if (pre < 96U) {
    pre = 96U;
  }
  if (pre > RVB_PRE_MAX) {
    pre = RVB_PRE_MAX;
  }
  s_predelay_len = (uint16_t)pre;

  s_wet_pct = clamp_wet_pct((int32_t)wet_pct);
  s_decay_pct = clamp_decay_pct((int32_t)decay_pct);
  s_gain_pct = clamp_gain_pct((int32_t)gain_pct);
  s_tail_pct = clamp_tail_pct((int32_t)tail_pct);
  s_killdry = clamp_killdry((int32_t)killdry);
  s_safety = clamp_safety((int32_t)s_safety);
  s_fx_mask &= REVERB_FX_ALL_MASK;

  s_stats.wet_pct = s_wet_pct;
  s_stats.decay_pct = s_decay_pct;
  s_stats.gain_pct = s_gain_pct;
  s_stats.tail_pct = s_tail_pct;
  s_stats.killdry = s_killdry;
  s_stats.safety = s_safety;
  s_stats.fx_mask = s_fx_mask;

  s_wet_tgt = map_wet(s_wet_pct);
  s_fb_tgt = map_feedback(s_decay_pct);
  s_damp_tgt = map_damp(s_decay_pct);
  s_gain_tgt = map_gain(s_gain_pct);
  s_tail_tgt = map_tail_scale(s_tail_pct);
  s_killdry_tgt = (s_killdry != 0U) ? 1.0f : 0.0f;

  s_wet_cur = s_wet_tgt;
  s_fb_cur = s_fb_tgt;
  s_damp_cur = s_damp_tgt;
  s_gain_cur = s_gain_tgt;
  s_tail_cur = s_tail_tgt;
  s_killdry_cur = s_killdry_tgt;

  if (sample_rate_hz == 0U) {
    sample_rate_hz = 48000U;
  }
  s_sample_rate_hz = sample_rate_hz;
  {
    uint32_t i;
    for (i = 0U; i < RVB_NUM_TANK; i++) {
      double inc = ((double)s_lfo_rates[i] * 4294967296.0) / (double)sample_rate_hz;
      if (inc < 1.0) {
        inc = 1.0;
      }
      s_lfo_inc[i] = (uint32_t)inc;
    }
  }

  Reverb_Reset();
  s_inited = 1U;
}

void Reverb_SetParams(uint16_t wet_pct, uint16_t decay_pct, uint16_t gain_pct,
                      uint16_t tail_pct, uint16_t killdry) {
  s_wet_pct = clamp_wet_pct((int32_t)wet_pct);
  s_decay_pct = clamp_decay_pct((int32_t)decay_pct);
  s_gain_pct = clamp_gain_pct((int32_t)gain_pct);
  s_tail_pct = clamp_tail_pct((int32_t)tail_pct);
  s_killdry = clamp_killdry((int32_t)killdry);
  s_safety = clamp_safety((int32_t)s_safety);
  s_fx_mask &= REVERB_FX_ALL_MASK;

  s_stats.wet_pct = s_wet_pct;
  s_stats.decay_pct = s_decay_pct;
  s_stats.gain_pct = s_gain_pct;
  s_stats.tail_pct = s_tail_pct;
  s_stats.killdry = s_killdry;
  s_stats.safety = s_safety;
  s_stats.fx_mask = s_fx_mask;

  s_wet_tgt = map_wet(s_wet_pct);
  s_fb_tgt = map_feedback(s_decay_pct);
  s_damp_tgt = map_damp(s_decay_pct);
  s_gain_tgt = map_gain(s_gain_pct);
  s_tail_tgt = map_tail_scale(s_tail_pct);
  s_killdry_tgt = (s_killdry != 0U) ? 1.0f : 0.0f;
}

void Reverb_GetParams(uint16_t *wet_pct, uint16_t *decay_pct, uint16_t *gain_pct,
                      uint16_t *tail_pct, uint16_t *killdry) {
  if (wet_pct) {
    *wet_pct = s_wet_pct;
  }
  if (decay_pct) {
    *decay_pct = s_decay_pct;
  }
  if (gain_pct) {
    *gain_pct = s_gain_pct;
  }
  if (tail_pct) {
    *tail_pct = s_tail_pct;
  }
  if (killdry) {
    *killdry = s_killdry;
  }
}

void Reverb_GetStats(ReverbStats *stats) {
  if (!stats) {
    return;
  }
  s_stats.safety = s_safety;
  s_stats.fx_mask = s_fx_mask;
  *stats = s_stats;
}

void Reverb_SetFxMask(uint32_t fx_mask) {
  uint32_t prev = s_fx_mask;
  s_fx_mask = fx_mask & REVERB_FX_ALL_MASK;
  if (((prev & REVERB_FX_FEEDBACK) != 0U) && ((s_fx_mask & REVERB_FX_FEEDBACK) == 0U)) {
    (void)memset(s_tank_lp, 0, sizeof(s_tank_lp));
    (void)memset(s_tank_hp_x, 0, sizeof(s_tank_hp_x));
    (void)memset(s_tank_hp_y, 0, sizeof(s_tank_hp_y));
  }
  if (((prev & REVERB_FX_WASHOUT) == 0U) && ((s_fx_mask & REVERB_FX_WASHOUT) != 0U)) {
    (void)memset(s_wash_buf, 0, sizeof(s_wash_buf));
    s_wash_wr = 0U;
    s_wash_phase = 0U;
    s_wash_acc = 0.0f;
  }
  if (((prev & REVERB_FX_WASHOUT) != 0U) && ((s_fx_mask & REVERB_FX_WASHOUT) == 0U)) {
    s_wash_acc = 0.0f;
  }
  s_stats.fx_mask = s_fx_mask;
}

uint32_t Reverb_GetFxMask(void) { return s_fx_mask; }

void Reverb_SetSafety(uint16_t safety) {
  s_safety = clamp_safety((int32_t)safety);
  s_stats.safety = s_safety;
}

uint16_t Reverb_GetSafety(void) { return s_safety; }

void Reverb_SetDiffGain(uint8_t stage, uint16_t gain) {
  float g;
  if (stage >= (uint8_t)RVB_NUM_DIFF) {
    return;
  }
  if (gain > REVERB_MAX_DIFF_GAIN) {
    gain = REVERB_MAX_DIFF_GAIN;
  }
  g = (float)gain * 0.001f;
  if (g < 0.0f) {
    g = 0.0f;
  } else if (g > 1.0f) {
    g = 1.0f;
  }
  s_diff_gains[stage] = g;
}

void Reverb_GetDiffGains(uint16_t gains[REVERB_NUM_DIFF_STAGES]) {
  uint32_t i;
  if (!gains) {
    return;
  }
  for (i = 0U; i < REVERB_NUM_DIFF_STAGES; i++) {
    float g = s_diff_gains[i];
    uint32_t v;
    if (g < 0.0f) {
      g = 0.0f;
    } else if (g > 1.0f) {
      g = 1.0f;
    }
    v = (uint32_t)(g * 1000.0f + 0.5f);
    if (v > (uint32_t)REVERB_MAX_DIFF_GAIN) {
      v = (uint32_t)REVERB_MAX_DIFF_GAIN;
    }
    gains[i] = (uint16_t)v;
  }
}

int16_t Reverb_ProcessSample(int16_t in_sample) {
  float dry;
  float x;
  float pre;
  float early = 0.0f;
  float excite;
  float y[RVB_NUM_TANK];
  float sum = 0.0f;
  float wet_sig;
  float wet_tone;
  float wet_post;
  float wet;
  float wet2;
  float dry_mix;
  float wet_mix;
  float out;

  if (s_inited == 0U) {
    return in_sample;
  }

  slew(&s_wet_cur, s_wet_tgt, RVB_SLEW_WET);
  slew(&s_fb_cur, s_fb_tgt, RVB_SLEW_FB);
  slew(&s_damp_cur, s_damp_tgt, RVB_SLEW_DAMP);
  slew(&s_gain_cur, s_gain_tgt, RVB_SLEW_GAIN);
  slew(&s_tail_cur, s_tail_tgt, RVB_SLEW_TAIL);
  slew(&s_killdry_cur, s_killdry_tgt, RVB_SLEW_KDRY);

  dry = q15_to_float(in_sample);
  if (fx_enabled(REVERB_FX_INPUT_DC) != 0U) {
    x = dc_block(dry, &s_in_hp_x, &s_in_hp_y) * RVB_INPUT_DRIVE;
  } else {
    x = dry * RVB_INPUT_DRIVE;
  }

  if (fx_enabled(REVERB_FX_PREDELAY) != 0U) {
    pre = q15_to_float(s_predelay[s_predelay_idx]);
    s_predelay[s_predelay_idx] = sat16_from_float(x);
    s_predelay_idx++;
    if (s_predelay_idx >= s_predelay_len) {
      s_predelay_idx = 0U;
    }
  } else {
    pre = x;
  }

  if (fx_enabled(REVERB_FX_EARLY) != 0U) {
    uint32_t i;
    s_early[s_early_idx] = sat16_from_float(pre);
    for (i = 0U; i < 6U; i++) {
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
  }

  excite = pre + (0.25f * early);
  if (fx_enabled(REVERB_FX_DIFFUSER) != 0U) {
    uint32_t i;
    for (i = 0U; i < RVB_NUM_DIFF; i++) {
      excite = allpass_process(s_diff_bufs[i], s_diff_lens[i], &s_diff_idx[i], excite, s_diff_gains[i]);
    }
  }

  if (fx_is_early_diff_only() != 0U) {
    wet_sig = lite_cluster_process(excite, early);
  } else {
    {
      uint32_t i;
      for (i = 0U; i < RVB_NUM_TANK; i++) {
        y[i] = tank_read_modulated(i);
        sum += y[i];
      }
    }

    {
      const float hh_gain = 2.0f / (float)RVB_NUM_TANK;
      uint32_t i;
      for (i = 0U; i < RVB_NUM_TANK; i++) {
        float mix = (hh_gain * sum) - y[i];
        float lp = s_tank_lp[i] + (s_damp_cur * (mix - s_tank_lp[i]));
        float hp;
        float fb = 0.0f;
        float in_tank;

        s_tank_lp[i] = lp;
        hp = lp - s_tank_hp_x[i] + (RVB_DCBLOCK_A * s_tank_hp_y[i]);
        s_tank_hp_x[i] = lp;
        s_tank_hp_y[i] = hp;

        if (fx_enabled(REVERB_FX_FEEDBACK) != 0U) {
          float fb_gain = s_fb_cur * s_tail_cur;
          if (fb_gain > 0.992f) {
            fb_gain = 0.992f;
          }
          fb = hp * fb_gain;
        }

        in_tank = (((i & 1U) == 0U) ? excite : -excite) + (0.14f * early) + fb;
        in_tank *= 0.82f;
        in_tank = zap_denorm(in_tank);
        tank_write(i, in_tank);
      }
    }

    wet_sig = (0.38f * y[0]) - (0.30f * y[1]) + (0.24f * y[2]) - (0.20f * y[3]);
    wet_sig += 0.20f * early;
  }

  if (fx_enabled(REVERB_FX_TONE) != 0U) {
    s_tone_lp += RVB_TONE_LP_A * (wet_sig - s_tone_lp);
    s_tone_lp = zap_denorm(s_tone_lp);
    wet_tone = s_tone_lp;
  } else {
    wet_tone = wet_sig;
  }

  if (fx_enabled(REVERB_FX_OUTPUT_DC) != 0U) {
    wet_post = dc_block(wet_tone, &s_out_hp_x, &s_out_hp_y);
  } else {
    wet_post = wet_tone;
  }

  wet_post = washout_process(wet_post);

  wet = s_wet_cur;
  wet2 = wet * wet;
  dry_mix = 1.0f - (0.58f * wet);
  wet_mix = wet * (1.0f + (0.95f * wet) + (0.45f * wet2));

  if (s_killdry_cur > 0.0f) {
    float kd = s_killdry_cur;
    if (kd > 1.0f) {
      kd = 1.0f;
    }
    dry_mix *= (1.0f - kd);
    wet_mix *= 1.0f + (0.45f * kd);
  }

  out = (dry_mix * dry) + (wet_mix * wet_post);
  out *= s_gain_cur;

  if (fx_enabled(REVERB_FX_LIMITER) != 0U) {
    float a = absf(out);
    out = out / (1.0f + (0.35f * a));
    if (s_safety != 0U) {
      float kd = s_killdry_cur;
      float safe_ceiling;
      if (kd < 0.0f) {
        kd = 0.0f;
      } else if (kd > 1.0f) {
        kd = 1.0f;
      }
      safe_ceiling = 0.95f - (0.10f * kd);
      if (safe_ceiling < 0.80f) {
        safe_ceiling = 0.80f;
      }
      if (a > safe_ceiling) {
        float sign = (out >= 0.0f) ? 1.0f : -1.0f;
        float over = absf(out) - safe_ceiling;
        out = sign * (safe_ceiling + (over / (1.0f + (10.0f * over))));
      }
    }
  }

  if (out > 1.0f) {
    out = 1.0f;
  } else if (out < -1.0f) {
    out = -1.0f;
  }

  return sat16_from_float(out);
}
