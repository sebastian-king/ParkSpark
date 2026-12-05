#!/bin/bash
# Print the first Arduino serial port, or fail if there is not one. It used
# to print an empty string, which became --port "" and a crash loop.
port="$(ls /dev/ttyACM* 2>/dev/null | head -n 1)"
[ -n "$port" ] || exit 1
printf '%s' "$port"
