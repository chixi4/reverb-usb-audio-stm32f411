Import("env")

import os


def _add_st_usb_device_library():
    platform = env.PioPlatform()
    framework_dir = platform.get_package_dir("framework-stm32cubef4")
    if not framework_dir:
        raise RuntimeError("framework-stm32cubef4 package dir not found")

    usb_dir = os.path.join(framework_dir, "Middlewares", "ST", "STM32_USB_Device_Library")

    core_inc = os.path.join(usb_dir, "Core", "Inc")
    core_src = os.path.join(usb_dir, "Core", "Src")
    audio_inc = os.path.join(usb_dir, "Class", "AUDIO", "Inc")
    audio_src = os.path.join(usb_dir, "Class", "AUDIO", "Src")

    env.Append(
        CPPPATH=[
            core_inc,
            audio_inc,
        ]
    )

    env.BuildSources(
        os.path.join("$BUILD_DIR", "st_usb_device_core"),
        core_src,
        src_filter=[
            "+<usbd_core.c>",
            "+<usbd_ctlreq.c>",
            "+<usbd_ioreq.c>",
        ],
    )

    # Audio class: we compile a local, patched copy at src/usb_audio/usbd_audio.c
    # (fixes descriptor channel mismatch on Windows), so don't build the packaged one.


_add_st_usb_device_library()
