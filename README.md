# reverb-usb-audio-stm32f411

这是一个基于 STM32F411 的 USB 音频混响工程。你可以把电脑音频通过 USB 送进板子，板子完成混响处理后再通过 I2S 输出到功放模块。项目同时提供一个本机图形界面，用来实时调参和一键刷机。

当前版本聚焦最小可用控制面，避免复杂配置，方便直接听效果和快速迭代。

## 你现在能直接做的事

- 实时调 `wet`
- 实时调 `gain`
- 开关 `killdry`
- 调整 8 级参数 `D0..D7`
- 用板载 `KEY` 做混响开关，按下开，松开关
- 点击 GUI 一键把当前参数固化为默认并刷入

## 当前默认行为

- 上电默认无混响
- `KEY` 控制混响总开关
- 默认运行 8 级算法
- 默认参数写在 `include/reverb_defaults_override.h`

## 快速开始

### 第一步 安装依赖

- Python 3.12 或兼容版本
- PlatformIO
- pyOCD
- GitHub CLI 只在发布到 GitHub 时需要

### 第二步 连接硬件

- 探针使用 CMSIS-DAP，序列号示例为 `LU_2022_8888`
- 板卡目标为 `stm32f411ceux`
- 音频输出为 I2S 到 MAX98357

### 第三步 编译与刷机

```powershell
platformio run -e usb_audio
python -m pyocd flash -u LU_2022_8888 -t stm32f411ceux .pio\build\usb_audio\firmware.bin
```

## GUI 使用

启动命令

```powershell
python tools/reverb_control_gui_lite.py --probe LU_2022_8888 --target stm32f411ceux --elf .pio\build\usb_audio\firmware.elf
```

界面里重点按钮和参数如下。

- `Connect` 连接板子
- `Pull` 从板子读回当前参数
- `Apply` 立即下发当前参数
- `Flash D8` 固定 8 级版本编译并刷入
- `Flash Current Minimal Params` 把当前参数写入默认并刷入

## 参数解释

- `wet` 控制混响占比，值越大混响占比越高
- `gain` 控制整体输出音量
- `killdry` 打开后更多保留湿声，关闭后保留干声和湿声混合
- `D0..D7` 是 8 级内部强度，前级通常高于后级，决定尾音密度和衰减形态

## 目录说明

- `src/usb_audio/` 固件核心代码
- `include/` 头文件与默认参数定义
- `tools/reverb_control_gui_lite.py` 最小控制 GUI
- `tools/reverb_minimal_optimize.py` 本机量化优化脚本

## 常见问题

### 刷机失败并提示 already open 或 busy

一般是探针占用导致。关闭占用探针的工具后重试，或者直接在 GUI 内重试，当前 GUI 已带自动重试逻辑。

### 切换开关时感觉过渡或音量不一致

当前固件已经加入平滑切换和动态补偿。如果你需要特定风格，直接在 GUI 里微调 `wet` `gain` 和 `D0..D7`。

## 构建环境

关键配置在 `platformio.ini`。

- 默认环境 `usb_audio`
- 采样率 `48k`
- 上传命令通过 pyOCD 执行

## 许可证

本项目使用 MIT 许可证，见 `LICENSE`。

