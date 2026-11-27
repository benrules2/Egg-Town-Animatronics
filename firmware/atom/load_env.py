# PlatformIO pre-build script: turns the tunnel settings and OTA password in the
# gitignored .env into -D flags. The firmware saves the tunnel settings to flash
# as defaults on first boot.
# Missing .env or keys just build without a tunnel.
#
# The values end up in the .bin, so don't share or commit builds.

import os

Import("env")

KEYS = ("ROBOT_HEAD_TUNNEL_HOST", "ROBOT_HEAD_CLIENT_ID", "ROBOT_HEAD_CLIENT_SECRET",
        "ROBOT_HEAD_OTA_PASSWORD")


def read_env(path):
    values = {}
    if not os.path.isfile(path):
        return values
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key.startswith("export "):
                key = key[len("export "):].strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values[key] = value
    return values


values = read_env(os.path.join(env.subst("$PROJECT_DIR"), ".env")) or read_env(os.path.join(env.subst("$PROJECT_DIR"), "..", ".env"))
found = []
for key in KEYS:
    value = values.get(key) or os.environ.get(key, "")
    if value:
        env.Append(CPPDEFINES=[(key, env.StringifyMacro(value))])
        found.append(key)

# WiFi updates (-e ota) authenticate with the same password the head was built with.
ota_password = values.get("ROBOT_HEAD_OTA_PASSWORD") or os.environ.get("ROBOT_HEAD_OTA_PASSWORD", "")
if ota_password and env.GetProjectOption("upload_protocol", "") == "espota":
    # Added at upload time: the platform script replaces UPLOADERFLAGS after this runs.
    env.AddPreAction("upload", lambda source, target, env: env.Append(
        UPLOADERFLAGS=["--auth=" + ota_password]))

if found:
    print("load_env.py: tunnel defaults from .env: " + ", ".join(found))
else:
    print("load_env.py: no tunnel settings in .env, building without a tunnel")
