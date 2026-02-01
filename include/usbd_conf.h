#ifndef __USBD_CONF_H
#define __USBD_CONF_H

#ifdef __cplusplus
extern "C" {
#endif

#include "stm32f4xx_hal.h"

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

/* Core configuration */
#define USBD_MAX_NUM_INTERFACES        1U
#define USBD_MAX_NUM_CONFIGURATION     1U
#define USBD_MAX_STR_DESC_SIZ          0x100U
#define USBD_SELF_POWERED              0U
#define USBD_DEBUG_LEVEL               0U

/* Audio class configuration */
#ifndef USBD_AUDIO_FREQ
#define USBD_AUDIO_FREQ                48000U
#endif

/* Memory management: static allocation only */
#define USBD_malloc                    (void *)USBD_static_malloc
#define USBD_free                      USBD_static_free
#define USBD_memset                    memset
#define USBD_memcpy                    memcpy

void *USBD_static_malloc(uint32_t size);
void USBD_static_free(void *p);

#define USBD_Delay                     HAL_Delay

#ifdef __cplusplus
}
#endif

#endif /* __USBD_CONF_H */

