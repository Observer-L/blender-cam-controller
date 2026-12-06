#!/bin/bash
cd "$(dirname "$0")" || exit 1
BLENDER_BIN="/Applications/Blender.app/Contents/MacOS/Blender"
if [ ! -x "$BLENDER_BIN" ]; then
  BLENDER_BIN="$(command -v blender)"
fi
if [ -z "$BLENDER_BIN" ]; then
  echo "Error: Blender executable not found."
  exit 1
fi
"$BLENDER_BIN" "./scene/japanese_kitchen_whitebox.blend" --python "./iphone_vcam_controller.py"
