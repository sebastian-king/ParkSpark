#!/bin/bash
# Print the first Arduino serial port, or fail if there is not one. It used
# to print an empty string, which became --port "" and a crash loop.
for port in /dev/ttyACM*; do
  [ -e "$port" ] || continue
  printf '%s' "$port"
  exit 0
done
exit 1
