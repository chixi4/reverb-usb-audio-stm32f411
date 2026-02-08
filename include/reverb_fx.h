#ifndef __REVERB_FX_H
#define __REVERB_FX_H

#ifdef __cplusplus
extern "C" {
#endif

#include <stdint.h>

#include "reverb_defaults_override.h"

#ifndef REVERB_DEFAULT_WET
#define REVERB_DEFAULT_WET   100U
#endif

#ifndef REVERB_DEFAULT_DECAY
#define REVERB_DEFAULT_DECAY 0U
#endif

#ifndef REVERB_DEFAULT_GAIN
#define REVERB_DEFAULT_GAIN  170U
#endif

#ifndef REVERB_DEFAULT_TAIL
#define REVERB_DEFAULT_TAIL  1200U
#endif

#ifndef REVERB_DEFAULT_KILLDRY
#define REVERB_DEFAULT_KILLDRY 1U
#endif

#ifndef REVERB_DEFAULT_SAFETY
#define REVERB_DEFAULT_SAFETY 0U
#endif

#ifndef REVERB_DEFAULT_DIFF_GAIN0
#define REVERB_DEFAULT_DIFF_GAIN0 720U
#endif

#ifndef REVERB_DEFAULT_DIFF_GAIN1
#define REVERB_DEFAULT_DIFF_GAIN1 670U
#endif

#ifndef REVERB_DEFAULT_DIFF_GAIN2
#define REVERB_DEFAULT_DIFF_GAIN2 620U
#endif

#ifndef REVERB_DEFAULT_DIFF_GAIN3
#define REVERB_DEFAULT_DIFF_GAIN3 560U
#endif

#ifndef REVERB_DEFAULT_DIFF_GAIN4
#define REVERB_DEFAULT_DIFF_GAIN4 500U
#endif

#ifndef REVERB_DEFAULT_DIFF_GAIN5
#define REVERB_DEFAULT_DIFF_GAIN5 430U
#endif

#ifndef REVERB_DEFAULT_DIFF_GAIN6
#define REVERB_DEFAULT_DIFF_GAIN6 360U
#endif

#ifndef REVERB_DEFAULT_DIFF_GAIN7
#define REVERB_DEFAULT_DIFF_GAIN7 300U
#endif

#define REVERB_MAX_WET       1200U
#define REVERB_MAX_DECAY     1200U
#define REVERB_MAX_TAIL      1200U
#define REVERB_MIN_GAIN      40U
#define REVERB_MAX_GAIN      400U
#define REVERB_MAX_KILLDRY   1U
#define REVERB_MAX_SAFETY    1U
#define REVERB_NUM_DIFF_STAGES 8U
#define REVERB_MAX_DIFF_GAIN 1000U

#define REVERB_FX_INPUT_DC      (1UL << 0)
#define REVERB_FX_PREDELAY      (1UL << 1)
#define REVERB_FX_EARLY         (1UL << 2)
#define REVERB_FX_DIFFUSER      (1UL << 3)
#define REVERB_FX_MODULATION    (1UL << 4)
#define REVERB_FX_FEEDBACK      (1UL << 5)
#define REVERB_FX_TONE          (1UL << 6)
#define REVERB_FX_OUTPUT_DC     (1UL << 7)
#define REVERB_FX_NOISE_GATE    (1UL << 8)
#define REVERB_FX_ADAPTIVE_NORM (1UL << 9)
#define REVERB_FX_WASHOUT       (1UL << 10)
#define REVERB_FX_LIMITER       (1UL << 11)
#define REVERB_FX_ALL_MASK      ((1UL << 12) - 1UL)

#ifndef REVERB_FX_DEFAULT_MASK
#define REVERB_FX_DEFAULT_MASK \
  (REVERB_FX_EARLY | REVERB_FX_DIFFUSER | REVERB_FX_TONE)
#endif

typedef struct {
  uint32_t sat_count;
  uint16_t wet_pct;
  uint16_t decay_pct;
  uint16_t gain_pct;
  uint16_t tail_pct;
  uint16_t killdry;
  uint16_t safety;
  uint32_t fx_mask;
} ReverbStats;

void Reverb_Init(uint32_t sample_rate_hz, uint16_t wet_pct, uint16_t decay_pct,
                 uint16_t gain_pct, uint16_t tail_pct, uint16_t killdry);
void Reverb_Reset(void);

void Reverb_SetParams(uint16_t wet_pct, uint16_t decay_pct, uint16_t gain_pct,
                      uint16_t tail_pct, uint16_t killdry);
void Reverb_GetParams(uint16_t *wet_pct, uint16_t *decay_pct, uint16_t *gain_pct,
                      uint16_t *tail_pct, uint16_t *killdry);
void Reverb_GetStats(ReverbStats *stats);
void Reverb_SetFxMask(uint32_t fx_mask);
uint32_t Reverb_GetFxMask(void);
void Reverb_SetSafety(uint16_t safety);
uint16_t Reverb_GetSafety(void);
void Reverb_SetDiffGain(uint8_t stage, uint16_t gain);
void Reverb_GetDiffGains(uint16_t gains[REVERB_NUM_DIFF_STAGES]);

int16_t Reverb_ProcessSample(int16_t in_sample);

#ifdef __cplusplus
}
#endif

#endif /* __REVERB_FX_H */
