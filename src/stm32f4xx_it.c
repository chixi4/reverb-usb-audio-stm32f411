#include "stm32f4xx_hal.h"

#include "fault_log.h"

void SysTick_Handler(void) {
  HAL_IncTick();
  HAL_SYSTICK_IRQHandler();
}

__attribute__((naked)) void HardFault_Handler(void) {
  __asm volatile(
      "tst lr, #4\n"
      "ite eq\n"
      "mrseq r0, msp\n"
      "mrsne r0, psp\n"
      "mov r1, lr\n"
      "b HardFault_HandlerC\n");
}

void HardFault_HandlerC(uint32_t *stacked, uint32_t exc_return) {
  g_fault_log.magic = 0xDEADBEEFU;

  g_fault_log.r0 = stacked[0];
  g_fault_log.r1 = stacked[1];
  g_fault_log.r2 = stacked[2];
  g_fault_log.r3 = stacked[3];
  g_fault_log.r12 = stacked[4];
  g_fault_log.lr = stacked[5];
  g_fault_log.pc = stacked[6];
  g_fault_log.psr = stacked[7];

  g_fault_log.cfsr = SCB->CFSR;
  g_fault_log.hfsr = SCB->HFSR;
  g_fault_log.dfsr = SCB->DFSR;
  g_fault_log.afsr = SCB->AFSR;
  g_fault_log.mmfar = SCB->MMFAR;
  g_fault_log.bfar = SCB->BFAR;

  g_fault_log.exc_return = exc_return;
  g_fault_log.stacked_sp = (uint32_t)stacked;

  __disable_irq();
  while (1) {
  }
}

#ifdef USB_AUDIO_APP

extern PCD_HandleTypeDef hpcd_USB_OTG_FS;
extern DMA_HandleTypeDef hdma_spi2_tx;

void OTG_FS_IRQHandler(void) {
  HAL_PCD_IRQHandler(&hpcd_USB_OTG_FS);
}

void DMA1_Stream4_IRQHandler(void) {
  HAL_DMA_IRQHandler(&hdma_spi2_tx);
}

#endif /* USB_AUDIO_APP */

#ifdef I2S_TONE_TEST_APP

extern DMA_HandleTypeDef hdma_spi2_tx;

void DMA1_Stream4_IRQHandler(void) {
  HAL_DMA_IRQHandler(&hdma_spi2_tx);
}

#endif /* I2S_TONE_TEST_APP */
