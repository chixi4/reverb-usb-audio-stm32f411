#ifndef __USBD_AUDIO_IF_H
#define __USBD_AUDIO_IF_H

#ifdef __cplusplus
extern "C" {
#endif

#include "usbd_audio.h"

extern USBD_AUDIO_ItfTypeDef USBD_AUDIO_fops_FS;

/* Updated by the USB audio receive path.
   - last_packet_ms: last time we received any audio packet from host
   - last_signal_ms: last time the audio amplitude exceeded a small threshold */
extern volatile uint32_t g_usb_audio_last_packet_ms;
extern volatile uint32_t g_usb_audio_last_signal_ms;

/* Current ring buffer fill level (samples). */
extern volatile uint32_t g_usb_audio_ring_level_hw;
extern volatile uint32_t g_usb_audio_ring_capacity_hw;

/* USB Audio feedback value in 10.14 format (unused in adaptive mode). */
void USBD_AUDIOIF_GetFeedback(uint8_t out3[3]);

#ifdef __cplusplus
}
#endif

#endif /* __USBD_AUDIO_IF_H */
