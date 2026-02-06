#ifndef __REVERB_FX_H
#define __REVERB_FX_H

#ifdef __cplusplus
extern "C" {
#endif

#include <stdint.h>

#define REVERB_DEFAULT_WET   86U
#define REVERB_DEFAULT_DECAY 93U
#define REVERB_DEFAULT_GAIN  100U

typedef struct {
  uint32_t sat_count;
  uint8_t wet_pct;
  uint8_t decay_pct;
  uint8_t gain_pct;
} ReverbStats;

void Reverb_Init(uint32_t sample_rate_hz, uint8_t wet_pct, uint8_t decay_pct,
                 uint8_t gain_pct);
void Reverb_Reset(void);

void Reverb_SetParams(uint8_t wet_pct, uint8_t decay_pct, uint8_t gain_pct);
void Reverb_GetParams(uint8_t *wet_pct, uint8_t *decay_pct, uint8_t *gain_pct);
void Reverb_GetStats(ReverbStats *stats);

int16_t Reverb_ProcessSample(int16_t in_sample);

#ifdef __cplusplus
}
#endif

#endif /* __REVERB_FX_H */
