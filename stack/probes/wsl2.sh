#!/usr/bin/env bash
# Can a Couchdogs server run on Windows through WSL2? One-shot probe.
#
# Run it inside a WSL2 Ubuntu (`wsl --install -d Ubuntu`) on the Windows PC,
# as your normal user (it asks for sudo). It installs docker.io into that
# Ubuntu if missing and pulls an Ubuntu 26.04 image;
# nothing outside WSL changes. `wsl --unregister Ubuntu` removes everything.
#
# What it answers (each line ends in PASS, FAIL or a number):
#   1. GPU rendering: does Mesa's d3d12 driver draw on the GPU inside a
#      container? Wolf's WSL2 attempt rendered on the CPU (llvmpipe) because
#      its containers never got /dev/dxg and /usr/lib/wsl, so we mount both.
#   2. HEVC/H.264 encode through the d3d12 VA-API driver, and at what fps.
#   3. Vulkan: is dozen (Vulkan on D3D12) there, and what does it lack that
#      Gamescope wants (DRM node, dmabuf, modifiers)?
#   4. Gamescope headless: does it start, and where does it die?
#   5. Weston headless on GL (the fallback compositor route).
#   6. uinput for virtual pads.
#
# Output goes to the screen and to ~/couchdogs-wsl2-probe.txt. It prints no
# addresses or names; send the file back as is.
set -uo pipefail

OUT="$HOME/couchdogs-wsl2-probe.txt"
IMAGE=ubuntu:26.04
exec > >(tee "$OUT") 2>&1

say() { printf '\n== %s\n' "$*"; }

say "host"
uname -r
grep -m1 PRETTY_NAME /etc/os-release
[ -e /dev/dxg ] && echo "dxg: present" || echo "dxg: MISSING (not WSL2 with GPU support?)"
for f in /usr/lib/wsl/lib/*d3d12* /usr/lib/wsl/lib/*dxcore*; do [ -e "$f" ] && printf '%s ' "${f##*/}"; done; echo
# WSL's d3d12 VA-API driver opens /dev/dri/card0, which the WSL kernel makes
# with its vgem module; some installs do not load it at boot.
[ -d /dev/dri ] || sudo modprobe vgem 2>&1 | tail -1
ls -l /dev/dri 2>/dev/null || echo "no /dev/dri"
systemctl is-system-running 2>/dev/null || echo "(systemd state above; 'offline' means no systemd)"

say "uinput"
sudo modprobe uinput 2>&1 | tail -1
[ -e /dev/uinput ] && echo "uinput: PASS" || echo "uinput: FAIL"

say "docker"
if ! command -v docker >/dev/null; then
  # A fresh Ubuntu runs unattended-upgrades first and holds the dpkg lock;
  # wait for it instead of failing.
  echo "installing docker.io (waits for Ubuntu's own updates to finish)"
  sudo apt-get -o DPkg::Lock::Timeout=900 update -qq &&
    sudo DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=900 \
      install -y -qq docker.io >/dev/null
fi
command -v docker >/dev/null || { echo "docker install: FAIL (rerun once 'sudo apt-get install docker.io' works)"; exit 1; }
sudo systemctl start docker 2>/dev/null || sudo service docker start
sudo timeout 600 docker pull -q "$IMAGE" || { echo "docker pull: FAIL"; exit 1; }

# Everything below runs in one throwaway container with the WSL GPU bridge.
# Ubuntu 26.04 (Mesa 26.0, ffmpeg 8.0): the one tested base whose D3D12
# VA-API driver encoded H.264 under WSL. Fedora 45's Mesa 26.2 could not open
# the D3D12 device; Ubuntu 24.04's Mesa 25.2 asserted in HEVC, 25.0 crashed.
DRI=(); for d in /dev/dri/*; do [ -e "$d" ] && DRI+=(--device "$d"); done
sudo timeout -k 10 1500 docker run --rm --name couchdogs-wsl2-probe \
  --memory 6g --device /dev/dxg "${DRI[@]}" \
  -v /usr/lib/wsl:/usr/lib/wsl:ro \
  -e LD_LIBRARY_PATH=/usr/lib/wsl/lib \
  -e GALLIUM_DRIVER=d3d12 -e LIBVA_DRIVER_NAME=d3d12 \
  -e MESA_D3D12_DEFAULT_ADAPTER_NAME=AMD \
  -e PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/games \
  "$IMAGE" bash -c '
set -uo pipefail
say() { printf "\n== %s\n" "$*"; }
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq >/dev/null
apt-get install -y -qq mesa-utils mesa-va-drivers mesa-vulkan-drivers vulkan-tools \
  vainfo ffmpeg weston xvfb >/dev/null 2>&1 || echo "(some packages missing)"
apt-get install -y -qq gamescope >/dev/null 2>&1 || echo "(no gamescope package in this Ubuntu)"
dpkg-query -W -f "pkg: \${Package} \${Version}\n" mesa-va-drivers weston gamescope 2>/dev/null

say "1. GL rendering, no display (EGL surfaceless)"
R=$(timeout 20 eglinfo -p surfaceless 2>&1 | grep -m3 -iE "renderer|rror")
echo "$R"
echo "$R" | grep -qi d3d12 && echo "gl on gpu: PASS" || echo "gl on gpu: FAIL"
Xvfb :9 -screen 0 1920x1080x24 >/dev/null 2>&1 & sleep 2
echo "glx on Xvfb: $(DISPLAY=:9 timeout 20 glxinfo -B 2>&1 | grep -m1 -E "Device:|renderer string|rror")"

say "2. VA-API encode"
NODE=$(ls /dev/dri/card* /dev/dri/renderD* 2>/dev/null | head -1)
echo "dri node: ${NODE:-none}"
timeout 20 vainfo --display drm --device "${NODE:-/dev/dri/card0}" 2>&1 | grep -E "Driver version|EncSlice|rror" | head -12
# Same options as the server (encoder.cpp): no B-frames, one frame in flight,
# VBR. HEVC stopped after 2 frames on the first tested PC (Mesa 26.0), so it
# runs under a hard timeout; -nostdin keeps ffmpeg off the terminal.
for c in hevc h264; do
  A=$(date +%s.%N)
  T=$(timeout -k 5 60 ffmpeg -nostdin -hide_banner -loglevel error \
       -init_hw_device "vaapi=va:${NODE:-/dev/dri/card0}" -filter_hw_device va \
       -f lavfi -i testsrc2=size=1920x1080:rate=60 -frames:v 600 \
       -vf format=nv12,hwupload -c:v ${c}_vaapi -bf 0 -async_depth 1 -rc_mode VBR \
       -g 32767 -b:v 20M -maxrate 20M -bufsize 333k -f null - 2>&1); RC=$?
  S=$(awk -v a="$A" -v b="$(date +%s.%N)" "BEGIN{print b-a}")
  if [ "$RC" = 0 ]; then
    echo "$c encode 1080p: $(awk -v s="$S" "BEGIN{printf \"%.1f fps\", 600/s}") (includes CPU test pattern + upload)"
  else
    echo "$c encode: FAIL"; echo "$T" | tail -3
  fi
done

say "3. Vulkan (dozen)"
ls /usr/share/vulkan/icd.d/ 2>/dev/null | tr "\n" " "; echo
timeout 20 vulkaninfo --summary 2>&1 | grep -E "deviceName|driverName|apiVersion|rror" | head -8
VI=$(timeout 20 vulkaninfo 2>/dev/null)
for e in VK_EXT_physical_device_drm VK_EXT_external_memory_dma_buf VK_EXT_image_drm_format_modifier VK_KHR_external_memory_fd; do
  echo "$VI" | grep -q "$e" && echo "$e: yes" || echo "$e: no"
done

say "4. Gamescope headless"
if command -v gamescope >/dev/null; then
  timeout -k 5 25 gamescope --backend headless -W 1920 -H 1080 -- glxgears >/tmp/gs.log 2>&1
  echo "gamescope exit: $? (124 = still running after 25 s, good)"
  grep -vE "^\s*$|scriptmgr" /tmp/gs.log | head -30
else
  echo "gamescope: not packaged here (skipped)"
fi

say "5. Weston headless GL"
export XDG_RUNTIME_DIR=/tmp/xdg; mkdir -p -m 700 $XDG_RUNTIME_DIR
timeout -k 5 25 weston --backend=headless --renderer=gl --socket=wl-probe >/tmp/weston.log 2>&1 &
sleep 4
grep -iE "renderer|GL_RENDERER|error|failed" /tmp/weston.log | head -8
'
say "done: send $OUT"
