#include "usb_device.h"

#include "usbd_audio.h"
#include "usbd_audio_if.h"
#include "usbd_core.h"
#include "usbd_desc.h"

USBD_HandleTypeDef hUsbDeviceFS;

void MX_USB_DEVICE_Init(void) {
  extern USBD_DescriptorsTypeDef FS_Desc;

  // Device ID is used by the ST stack to index instances (FS vs HS); we use 0 (FS-only).
  (void)USBD_Init(&hUsbDeviceFS, &FS_Desc, 0);
  (void)USBD_RegisterClass(&hUsbDeviceFS, &USBD_AUDIO);
  (void)USBD_AUDIO_RegisterInterface(&hUsbDeviceFS, &USBD_AUDIO_fops_FS);
  (void)USBD_Start(&hUsbDeviceFS);
}
