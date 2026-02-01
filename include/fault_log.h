#pragma once

#include <stdint.h>

typedef struct {
  uint32_t magic;

  uint32_t r0;
  uint32_t r1;
  uint32_t r2;
  uint32_t r3;
  uint32_t r12;
  uint32_t lr;
  uint32_t pc;
  uint32_t psr;

  uint32_t cfsr;
  uint32_t hfsr;
  uint32_t dfsr;
  uint32_t afsr;
  uint32_t mmfar;
  uint32_t bfar;

  uint32_t exc_return;
  uint32_t stacked_sp;
} fault_log_t;

extern volatile fault_log_t g_fault_log;

