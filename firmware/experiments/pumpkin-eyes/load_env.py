# PlatformIO pre-build script: turns the WiFi network and OTA password in the
# gitignored .env (this folder's, else the repo root's) into -D flags.
# Missing keys just build without WiFi updates.
#
# The values end up in the .bin, so don't share or commit builds.

import os

Import("env")

KEYS = ("PUMPKIN_WIFI_SSID", "PUMPKIN_WIFI_PASSWORD", "ROBOT_HEAD_OTA_PASSWORD")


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


project = env.subst("$PROJECT_DIR")
values = read_env(os.path.join(project, ".env")) or read_env(os.path.join(project, "..", "..", ".env"))
found = []
for key in KEYS:
    value = values.get(key) or os.environ.get(key, "")
    if value:
        env.Append(CPPDEFINES=[(key, env.StringifyMacro(value))])
        found.append(key)

# WiFi updates (-e ota) authenticate with the same password the board was built with.
ota_password = values.get("ROBOT_HEAD_OTA_PASSWORD") or os.environ.get("ROBOT_HEAD_OTA_PASSWORD", "")
if ota_password and env.GetProjectOption("upload_protocol", "") == "espota":
    # Added at upload time: the platform script replaces UPLOADERFLAGS after this runs.
    env.AddPreAction("upload", lambda source, target, env: env.Append(
        UPLOADERFLAGS=["--auth=" + ota_password]))

print("load_env.py: from .env: " + (", ".join(found) or "nothing (no WiFi updates)"))
