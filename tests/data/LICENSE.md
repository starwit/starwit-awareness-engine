# Test data provenance

## traffic.mp4
- Source: [File:Motorway A40 - on bridge above the traffic.webm](https://commons.wikimedia.org/wiki/File:Motorway_A40_-_on_bridge_above_the_traffic.webm) (Wikimedia Commons)
- Original: http://www.soundsofchanges.eu/sound/motorway-a40-on-bridge-above-the-traffic
- Author: Kathinka Engels
- License: [CC BY 3.0](https://creativecommons.org/licenses/by/3.0)
- Changes: cut to 15 s (from 0:03), scaled to 960x540, 15 fps, audio removed, re-encoded to H.264 with a keyframe every second:
  ```
  ffmpeg -ss 3 -t 15 -i a40.webm -an -vf "scale=960:-2,fps=15" -c:v libx264 -profile:v main -preset slow -crf 28 \
    -g 15 -keyint_min 15 -sc_threshold 0 -pix_fmt yuv420p -movflags +faststart traffic.mp4
  ```
