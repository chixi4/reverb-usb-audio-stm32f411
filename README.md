# STM32F411CE (TMM32F4 Pico / STM32F4 Pico) PlatformIO 工程

基于你提供的原理图/引脚图，这块板子核心是 **STM32F411CEU6**，外部晶振 **25MHz**，板载用户 LED 在 **PC13**。

## 快速使用

当前环境里 `pio` 不在 PATH，可直接用：

- `C:\Users\lenovo\.platformio\penv\Scripts\pio.exe run`
- `C:\Users\lenovo\.platformio\penv\Scripts\pio.exe run -t upload`

工程包含两个环境：

- `usb_audio`：USB 音频接收（UAC1）→ I2S 输出到 MAX98357（默认）
- `flash_test`：SPI Flash / JEDEC 测试（之前用来排查 16MB Flash）

指定环境构建/烧录示例：

- `C:\Users\lenovo\.platformio\penv\Scripts\pio.exe run -e usb_audio -t upload`
- `C:\Users\lenovo\.platformio\penv\Scripts\pio.exe run -e flash_test -t upload`

## 烧录/调试（CMSIS-DAP）

工程已配置 OpenOCD + CMSIS-DAP（对应你识别到的 `jixin.pro CMSIS-DAP_LU`）。

SWD 连接参考（来自你的原理图 P3）：

- `SWDIO` → `PA13`
- `SWCLK` → `PA14`
- `GND` → `GND`
- `3V3` → `3V3`
- `NRST`（可选）→ `NRST`

## USB 音频 + MAX98357

### 接线（I2S2 / SPI2）

MAX98357 常用引脚：`DIN`、`BCLK`、`LRC/LRCLK`、`SD/EN`、`GAIN`、`VIN`、`GND`。

本工程使用 STM32F411 的 **I2S2 (SPI2)**：

- `PB15` → MAX98357 `DIN`
- `PB13` → MAX98357 `BCLK`
- `PB12` → MAX98357 `LRC/LRCLK`
- `5V`（或 `3V3`）→ MAX98357 `VIN`（多数模块建议 5V 供电更有力）
- `GND` → `GND`
- `SD/EN`：可直接拉到 `3V3` 常开（或接到任意 GPIO 后续软件控制）

### 使用

1. 烧录 `usb_audio`：`C:\Users\lenovo\.platformio\penv\Scripts\pio.exe run -e usb_audio -t upload`
2. 用 USB-C 把板子连到电脑（数据线），系统里会出现一个 USB 音频输出设备
3. 把它选为输出设备播放音乐即可

