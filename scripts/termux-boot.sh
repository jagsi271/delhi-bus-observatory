#!/data/data/com.termux/files/usr/bin/sh
# Copied to ~/.termux/boot/ so the collector starts when the phone does.
termux-wake-lock
crond 2>/dev/null
sh "$HOME/delhi-bus-observatory/scripts/run-collector.sh"
