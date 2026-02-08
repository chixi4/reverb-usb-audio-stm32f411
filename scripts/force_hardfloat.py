Import("env")


def _force_hardfloat_flags():
    hardfloat = ["-mfpu=fpv4-sp-d16", "-mfloat-abi=hard"]

    for key in ("CCFLAGS", "CXXFLAGS", "LINKFLAGS", "ASFLAGS"):
        values = [str(v) for v in env.get(key, [])]
        values = [v for v in values if v != "-mfloat-abi=soft"]
        env[key] = values
        env.AppendUnique(**{key: hardfloat})


_force_hardfloat_flags()
