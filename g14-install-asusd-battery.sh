#!/bin/sh
# Install Quiet DC (on-battery) PPT tunings in asusd without touching Silent on AC.
set -eu

TARGET=/etc/asusd/asusd.ron
if [ ! -f "$TARGET" ]; then
  echo "missing $TARGET" >&2
  exit 1
fi

python3 - "$TARGET" <<'PY'
import pathlib, re, sys

path = pathlib.Path(sys.argv[1])
text = path.read_text()
block = """dc_profile_tunings: {
        Quiet: (
            enabled: true,
            group: {
                PptPl1Spl: 30,
                PptPl2Sppt: 40,
                PptPl3Fppt: 50,
                DgpuTgp: 55,
                NvDynamicBoost: 5,
                NvTempTarget: 87,
            },
        ),
    },"""

if re.search(r"dc_profile_tunings:\s*\{\s*\}", text):
    text = re.sub(r"dc_profile_tunings:\s*\{\s*\}", block.rstrip(","), text, count=1)
elif "PptPl1Spl: 30" in text and "dc_profile_tunings" in text:
    pass
else:
    text = re.sub(
        r"dc_profile_tunings:\s*\{.*?\},",
        block,
        text,
        count=1,
        flags=re.S,
    )

path.write_text(text)
print("updated", path)
PY

systemctl restart asusd
