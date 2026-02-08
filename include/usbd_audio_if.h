#ifndef __USBD_AUDIO_IF_H
#define __USBD_AUDIO_IF_H

#ifdef __cplusplus
extern "C" {
#endif

#include "usbd_audio.h"
#include "reverb_fx.h"

extern USBD_AUDIO_ItfTypeDef USBD_AUDIO_fops_FS;

/* Updated by the USB audio receive path.
   - last_packet_ms: last time we received any audio packet from host
   - last_signal_ms: last time the audio amplitude exceeded a small threshold */
extern volatile uint32_t g_usb_audio_last_packet_ms;
extern volatile uint32_t g_usb_audio_last_signal_ms;

/* Current ring buffer fill level (samples). */
extern volatile uint32_t g_usb_audio_ring_level_hw;
extern volatile uint32_t g_usb_audio_ring_capacity_hw;

extern volatile uint32_t g_underruns;
extern volatile uint32_t g_overruns;
extern volatile uint32_t g_dbg_fill_calls;
extern volatile uint32_t g_dbg_usb_packets;
extern volatile uint32_t g_dbg_level_min;
extern volatile uint32_t g_dbg_level_max;
extern volatile int32_t g_dbg_rs_step_ppm;
extern volatile uint32_t g_dbg_event_flags;
extern volatile uint32_t g_dbg_break_reason;
extern volatile uint32_t g_dbg_usb_samples_in;
extern volatile uint32_t g_dbg_i2s_samples_out;
extern volatile uint32_t g_dbg_fill_cycles_last;
extern volatile uint32_t g_dbg_fill_cycles_max;
extern volatile uint16_t g_reverb_wet_target;
extern volatile uint16_t g_reverb_decay_target;
extern volatile uint16_t g_reverb_gain_target;
extern volatile uint16_t g_reverb_tail_target;
extern volatile uint16_t g_reverb_killdry_target;
extern volatile uint16_t g_reverb_safety_target;
extern volatile uint32_t g_reverb_fx_mask_target;
extern volatile uint16_t g_reverb_wet_applied;
extern volatile uint16_t g_reverb_decay_applied;
extern volatile uint16_t g_reverb_gain_applied;
extern volatile uint16_t g_reverb_tail_applied;
extern volatile uint16_t g_reverb_killdry_applied;
extern volatile uint16_t g_reverb_safety_applied;
extern volatile uint32_t g_reverb_fx_mask_applied;
extern volatile uint32_t g_reverb_ctrl_seq;
extern volatile uint32_t g_reverb_ctrl_ack;
extern volatile uint32_t g_reverb_sat_count;
extern volatile uint8_t g_reverb_key_gate_target;
extern volatile uint8_t g_reverb_key_gate_applied;
extern volatile uint16_t g_reverb_diff_gain_target[REVERB_NUM_DIFF_STAGES];
extern volatile uint16_t g_reverb_diff_gain_applied[REVERB_NUM_DIFF_STAGES];

/* USB Audio feedback value in 10.14 format (unused in adaptive mode). */
void USBD_AUDIOIF_GetFeedback(uint8_t out3[3]);
void USBD_AUDIOIF_Process(void);

#ifdef __cplusplus
}
#endif

#endif /* __USBD_AUDIO_IF_H */
