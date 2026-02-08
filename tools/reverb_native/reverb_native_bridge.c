#include <stddef.h>
#include <stdint.h>

#include "reverb_fx.h"

#if defined(_WIN32)
#define RVB_EXPORT __declspec(dllexport)
#else
#define RVB_EXPORT __attribute__((visibility("default")))
#endif

RVB_EXPORT void rvb_init(uint32_t sample_rate_hz, uint16_t wet_pct, uint16_t decay_pct,
                         uint16_t gain_pct, uint16_t tail_pct, uint16_t killdry) {
  Reverb_Init(sample_rate_hz, wet_pct, decay_pct, gain_pct, tail_pct, killdry);
}

RVB_EXPORT void rvb_reset(void) { Reverb_Reset(); }

RVB_EXPORT void rvb_set_params(uint16_t wet_pct, uint16_t decay_pct, uint16_t gain_pct,
                               uint16_t tail_pct, uint16_t killdry) {
  Reverb_SetParams(wet_pct, decay_pct, gain_pct, tail_pct, killdry);
}

RVB_EXPORT void rvb_get_params(uint16_t *wet_pct, uint16_t *decay_pct, uint16_t *gain_pct,
                               uint16_t *tail_pct, uint16_t *killdry) {
  Reverb_GetParams(wet_pct, decay_pct, gain_pct, tail_pct, killdry);
}

RVB_EXPORT void rvb_set_fx_mask(uint32_t fx_mask) { Reverb_SetFxMask(fx_mask); }

RVB_EXPORT uint32_t rvb_get_fx_mask(void) { return Reverb_GetFxMask(); }

RVB_EXPORT void rvb_set_safety(uint16_t safety) { Reverb_SetSafety(safety); }

RVB_EXPORT uint16_t rvb_get_safety(void) { return Reverb_GetSafety(); }

RVB_EXPORT void rvb_set_diff_gain(uint8_t stage, uint16_t gain) {
  Reverb_SetDiffGain(stage, gain);
}

RVB_EXPORT void rvb_get_diff_gains(uint16_t out8[REVERB_NUM_DIFF_STAGES]) {
  Reverb_GetDiffGains(out8);
}

RVB_EXPORT int16_t rvb_process_sample(int16_t in_sample) {
  return Reverb_ProcessSample(in_sample);
}

RVB_EXPORT int32_t rvb_process_block(const int16_t *in_samples, int16_t *out_samples,
                                     uint32_t sample_count) {
  uint32_t i;
  if ((in_samples == NULL) || (out_samples == NULL)) {
    return -1;
  }
  for (i = 0U; i < sample_count; i++) {
    out_samples[i] = Reverb_ProcessSample(in_samples[i]);
  }
  return 0;
}

RVB_EXPORT uint32_t rvb_get_sat_count(void) {
  ReverbStats st;
  Reverb_GetStats(&st);
  return st.sat_count;
}
