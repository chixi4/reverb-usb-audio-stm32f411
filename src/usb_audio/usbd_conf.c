#include "usbd_conf.h"

#include "usbd_core.h"
#include "usbd_audio.h"

PCD_HandleTypeDef hpcd_USB_OTG_FS;

/* Debug aid: set once we've seen a USB bus reset (host enumerated us). */
volatile uint8_t g_usb_bus_reset_seen = 0;

/* Debug aid: log the last N USB setup packets (8 bytes each) so we can inspect via SWD. */
#define SETUP_LOG_ENTRIES 32U
volatile uint8_t g_usb_setup_log[SETUP_LOG_ENTRIES][8];
volatile uint32_t g_usb_setup_log_idx = 0;

/* USB Device stack requires static memory (no malloc/free on baremetal). */
#define USBD_STATIC_ALLOC_SIZE ((uint32_t)sizeof(USBD_AUDIO_HandleTypeDef))
__ALIGN_BEGIN static uint32_t usbd_static_mem[(USBD_STATIC_ALLOC_SIZE + 3U) / 4U] __ALIGN_END;
static uint8_t usbd_static_allocated = 0;

void *USBD_static_malloc(uint32_t size) {
  if (usbd_static_allocated) {
    return NULL;
  }
  if (size > (uint32_t)sizeof(usbd_static_mem)) {
    return NULL;
  }
  usbd_static_allocated = 1;
  return usbd_static_mem;
}

void USBD_static_free(void *p) {
  (void)p;
  usbd_static_allocated = 0;
}

USBD_StatusTypeDef USBD_LL_Init(USBD_HandleTypeDef *pdev) {
  if (!pdev) {
    return USBD_FAIL;
  }

  hpcd_USB_OTG_FS.Instance = USB_OTG_FS;
  hpcd_USB_OTG_FS.Init.dev_endpoints = 4;
  hpcd_USB_OTG_FS.Init.speed = PCD_SPEED_FULL;
  hpcd_USB_OTG_FS.Init.dma_enable = DISABLE;
  hpcd_USB_OTG_FS.Init.ep0_mps = EP_MPS_64;
  hpcd_USB_OTG_FS.Init.phy_itface = PCD_PHY_EMBEDDED;
  hpcd_USB_OTG_FS.Init.Sof_enable = ENABLE;
  hpcd_USB_OTG_FS.Init.low_power_enable = DISABLE;
  hpcd_USB_OTG_FS.Init.lpm_enable = DISABLE;
  hpcd_USB_OTG_FS.Init.vbus_sensing_enable = DISABLE;
  hpcd_USB_OTG_FS.Init.use_dedicated_ep1 = DISABLE;

  hpcd_USB_OTG_FS.pData = pdev;
  pdev->pData = &hpcd_USB_OTG_FS;

  if (HAL_PCD_Init(&hpcd_USB_OTG_FS) != HAL_OK) {
    return USBD_FAIL;
  }

  // FIFO sizes are in 32-bit words.
  (void)HAL_PCDEx_SetRxFiFo(&hpcd_USB_OTG_FS, 0x80);
  (void)HAL_PCDEx_SetTxFiFo(&hpcd_USB_OTG_FS, 0, 0x40);
  return USBD_OK;
}

USBD_StatusTypeDef USBD_LL_DeInit(USBD_HandleTypeDef *pdev) {
  (void)pdev;
  (void)HAL_PCD_DeInit(&hpcd_USB_OTG_FS);
  return USBD_OK;
}

USBD_StatusTypeDef USBD_LL_Start(USBD_HandleTypeDef *pdev) {
  (void)pdev;
  (void)HAL_PCD_Start(&hpcd_USB_OTG_FS);
  return USBD_OK;
}

USBD_StatusTypeDef USBD_LL_Stop(USBD_HandleTypeDef *pdev) {
  (void)pdev;
  (void)HAL_PCD_Stop(&hpcd_USB_OTG_FS);
  return USBD_OK;
}

USBD_StatusTypeDef USBD_LL_OpenEP(USBD_HandleTypeDef *pdev, uint8_t ep_addr, uint8_t ep_type,
                                  uint16_t ep_mps) {
  (void)pdev;
  (void)HAL_PCD_EP_Open(&hpcd_USB_OTG_FS, ep_addr, ep_mps, ep_type);
  return USBD_OK;
}

USBD_StatusTypeDef USBD_LL_CloseEP(USBD_HandleTypeDef *pdev, uint8_t ep_addr) {
  (void)pdev;
  (void)HAL_PCD_EP_Close(&hpcd_USB_OTG_FS, ep_addr);
  return USBD_OK;
}

USBD_StatusTypeDef USBD_LL_FlushEP(USBD_HandleTypeDef *pdev, uint8_t ep_addr) {
  (void)pdev;
  (void)HAL_PCD_EP_Flush(&hpcd_USB_OTG_FS, ep_addr);
  return USBD_OK;
}

USBD_StatusTypeDef USBD_LL_StallEP(USBD_HandleTypeDef *pdev, uint8_t ep_addr) {
  (void)pdev;
  (void)HAL_PCD_EP_SetStall(&hpcd_USB_OTG_FS, ep_addr);
  return USBD_OK;
}

USBD_StatusTypeDef USBD_LL_ClearStallEP(USBD_HandleTypeDef *pdev, uint8_t ep_addr) {
  (void)pdev;
  (void)HAL_PCD_EP_ClrStall(&hpcd_USB_OTG_FS, ep_addr);
  return USBD_OK;
}

uint8_t USBD_LL_IsStallEP(USBD_HandleTypeDef *pdev, uint8_t ep_addr) {
  (void)pdev;
  uint8_t epnum = (uint8_t)(ep_addr & 0x7FU);
  if ((ep_addr & 0x80U) != 0U) {
    return hpcd_USB_OTG_FS.IN_ep[epnum].is_stall;
  }
  return hpcd_USB_OTG_FS.OUT_ep[epnum].is_stall;
}

USBD_StatusTypeDef USBD_LL_SetUSBAddress(USBD_HandleTypeDef *pdev, uint8_t dev_addr) {
  (void)pdev;
  (void)HAL_PCD_SetAddress(&hpcd_USB_OTG_FS, dev_addr);
  return USBD_OK;
}

USBD_StatusTypeDef USBD_LL_Transmit(USBD_HandleTypeDef *pdev, uint8_t ep_addr, uint8_t *pbuf,
                                    uint32_t size) {
  (void)pdev;
  (void)HAL_PCD_EP_Transmit(&hpcd_USB_OTG_FS, ep_addr, pbuf, (uint16_t)size);
  return USBD_OK;
}

USBD_StatusTypeDef USBD_LL_PrepareReceive(USBD_HandleTypeDef *pdev, uint8_t ep_addr, uint8_t *pbuf,
                                          uint32_t size) {
  (void)pdev;
  (void)HAL_PCD_EP_Receive(&hpcd_USB_OTG_FS, ep_addr, pbuf, (uint16_t)size);
  return USBD_OK;
}

uint32_t USBD_LL_GetRxDataSize(USBD_HandleTypeDef *pdev, uint8_t ep_addr) {
  (void)pdev;
  return HAL_PCD_EP_GetRxCount(&hpcd_USB_OTG_FS, ep_addr);
}

void USBD_LL_Delay(uint32_t Delay) {
  HAL_Delay(Delay);
}

/* PCD callbacks -> USB Device stack */
void HAL_PCD_SetupStageCallback(PCD_HandleTypeDef *hpcd) {
  uint32_t idx = (g_usb_setup_log_idx++) & (SETUP_LOG_ENTRIES - 1U);
  for (uint32_t i = 0; i < 8U; i++)
  {
    g_usb_setup_log[idx][i] = ((uint8_t *)hpcd->Setup)[i];
  }
  USBD_LL_SetupStage((USBD_HandleTypeDef *)hpcd->pData, (uint8_t *)hpcd->Setup);
}

void HAL_PCD_DataOutStageCallback(PCD_HandleTypeDef *hpcd, uint8_t epnum) {
  USBD_LL_DataOutStage((USBD_HandleTypeDef *)hpcd->pData, epnum, hpcd->OUT_ep[epnum].xfer_buff);
}

void HAL_PCD_DataInStageCallback(PCD_HandleTypeDef *hpcd, uint8_t epnum) {
  USBD_LL_DataInStage((USBD_HandleTypeDef *)hpcd->pData, epnum, hpcd->IN_ep[epnum].xfer_buff);
}

void HAL_PCD_SOFCallback(PCD_HandleTypeDef *hpcd) {
  USBD_LL_SOF((USBD_HandleTypeDef *)hpcd->pData);
}

void HAL_PCD_ResetCallback(PCD_HandleTypeDef *hpcd) {
  USBD_HandleTypeDef *pdev = (USBD_HandleTypeDef *)hpcd->pData;
  g_usb_bus_reset_seen = 1;
  USBD_LL_SetSpeed(pdev, USBD_SPEED_FULL);
  USBD_LL_Reset(pdev);
}

void HAL_PCD_SuspendCallback(PCD_HandleTypeDef *hpcd) {
  USBD_LL_Suspend((USBD_HandleTypeDef *)hpcd->pData);
}

void HAL_PCD_ResumeCallback(PCD_HandleTypeDef *hpcd) {
  USBD_LL_Resume((USBD_HandleTypeDef *)hpcd->pData);
}

void HAL_PCD_ISOOUTIncompleteCallback(PCD_HandleTypeDef *hpcd, uint8_t epnum) {
  USBD_LL_IsoOUTIncomplete((USBD_HandleTypeDef *)hpcd->pData, epnum);
}

void HAL_PCD_ISOINIncompleteCallback(PCD_HandleTypeDef *hpcd, uint8_t epnum) {
  USBD_LL_IsoINIncomplete((USBD_HandleTypeDef *)hpcd->pData, epnum);
}

void HAL_PCD_ConnectCallback(PCD_HandleTypeDef *hpcd) {
  USBD_LL_DevConnected((USBD_HandleTypeDef *)hpcd->pData);
}

void HAL_PCD_DisconnectCallback(PCD_HandleTypeDef *hpcd) {
  USBD_LL_DevDisconnected((USBD_HandleTypeDef *)hpcd->pData);
}
