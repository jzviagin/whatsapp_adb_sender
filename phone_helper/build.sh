#!/bin/bash
# Builds wa_sender/screen_reader.jar from ScreenReader.java (only needed after changing it).
# Needs a JDK and the Android SDK (ANDROID_HOME, default ~/Library/Android/sdk).
set -euo pipefail
cd "$(dirname "$0")"
SDK="${ANDROID_HOME:-$HOME/Library/Android/sdk}"
PLATFORM="$(ls -d "$SDK"/platforms/android-* | sort -V | tail -1)"
D8="${D8:-$(ls "$SDK"/build-tools/*/d8 | sort -V | tail -1)}"
OUT="$(mktemp -d)"
trap 'rm -rf "$OUT"' EXIT
javac -nowarn --release 8 -cp "$PLATFORM/android.jar" -d "$OUT" ScreenReader.java
"$D8" --min-api 26 --lib "$PLATFORM/android.jar" --output "$OUT/screen_reader.jar" "$OUT"/*.class
mv "$OUT/screen_reader.jar" ../wa_sender/screen_reader.jar
ls -l ../wa_sender/screen_reader.jar
