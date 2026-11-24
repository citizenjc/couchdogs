#!/usr/bin/env bash
# Can a Couchdogs server run on Windows through WSL2? One-shot probe.
#
# Run it inside a WSL2 Ubuntu (`wsl --install -d Ubuntu`) on the Windows PC,
# as your normal user (it asks for sudo). It installs docker.io into that
# Ubuntu if missing and pulls a Fedora image (the same base as our screens);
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
IMAGE=registry.fedoraproject.org/fedora:45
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
DRI=(); for d in /dev/dri/*; do [ -e "$d" ] && DRI+=(--device "$d"); done
sudo timeout 1500 docker run --rm --name couchdogs-wsl2-probe \
  --memory 6g --device /dev/dxg "${DRI[@]}" \
  -v /usr/lib/wsl:/usr/lib/wsl:ro \
  -e LD_LIBRARY_PATH=/usr/lib/wsl/lib \
  -e MESA_D3D12_DEFAULT_ADAPTER_NAME=AMD \
  "$IMAGE" bash -c '
set -uo pipefail
say() { printf "\n== %s\n" "$*"; }
dnf -y -q install mesa-dri-drivers mesa-vulkan-drivers mesa-va-drivers \
  glx-utils vulkan-tools libva-utils xorg-x11-server-Xvfb ffmpeg-free \
  gamescope weston mesa-demos >/dev/null 2>&1 || echo "(some packages missing)"
rpm -q mesa-dri-drivers gamescope weston | sed "s/^/pkg: /"

say "1. GL rendering"
Xvfb :9 -screen 0 1920x1080x24 >/dev/null 2>&1 & sleep 2
R=$(DISPLAY=:9 GALLIUM_DRIVER=d3d12 timeout 20 glxinfo -B 2>&1 | grep -E "renderer string|version string" )
echo "$R"
echo "$R" | grep -qi d3d12 && echo "gl on gpu: PASS" || echo "gl on gpu: FAIL"
F=$(DISPLAY=:9 GALLIUM_DRIVER=d3d12 vblank_mode=0 timeout 12 glxgears 2>&1 | grep -m2 fps | tail -1)
echo "glxgears: ${F:-no output}"

say "2. VA-API encode"
NODE=$(ls /dev/dri/renderD* /dev/dri/card* 2>/dev/null | head -1)
echo "dri node: ${NODE:-none}"
if [ -n "$NODE" ]; then
  V=$(LIBVA_DRIVER_NAME=d3d12 timeout 20 vainfo --display drm --device "$NODE" 2>&1)
  HW="vaapi=va:$NODE"
else
  # No DRM node: try VA-API through the X display instead.
  V=$(DISPLAY=:9 LIBVA_DRIVER_NAME=d3d12 timeout 20 vainfo --display x11 2>&1)
  HW="vaapi=va:"
fi
echo "$V" | grep -E "Driver version|EncSlice|error|failed" | head -12
for c in hevc h264; do
  A=$(date +%s.%N)
  T=$(DISPLAY=:9 LIBVA_DRIVER_NAME=d3d12 timeout 60 ffmpeg -hide_banner -loglevel error \
       -init_hw_device "$HW" -filter_hw_device va \
       -f lavfi -i testsrc2=size=1920x1080:rate=60 -frames:v 600 \
       -vf format=nv12,hwupload -c:v ${c}_vaapi -b:v 20M -f null - 2>&1); RC=$?
  S=$(awk -v a="$A" -v b="$(date +%s.%N)" "BEGIN{print b-a}")
  if [ "$RC" = 0 ]; then
    echo "$c encode 1080p: $(awk -v s="$S" "BEGIN{printf \"%.1f fps\", 600/s}")"
  else
    echo "$c encode: FAIL"; echo "$T" | tail -3
  fi
done

say "3. Vulkan"
timeout 20 vulkaninfo --summary 2>&1 | grep -E "deviceName|driverName|apiVersion" | head -8
for e in VK_EXT_physical_device_drm VK_EXT_external_memory_dma_buf VK_EXT_image_drm_format_modifier VK_KHR_external_memory_fd; do
  timeout 20 vulkaninfo 2>/dev/null | grep -q "$e" && echo "$e: yes" || echo "$e: no"
done

say "4. Gamescope headless"
timeout 25 gamescope --backend headless -W 1920 -H 1080 -- glxgears >/tmp/gs.log 2>&1
echo "gamescope exit: $? (124 = still running after 25 s, good)"
grep -vE "^\s*$" /tmp/gs.log | head -40

say "5. Weston headless GL"
export XDG_RUNTIME_DIR=/tmp/xdg; mkdir -p -m 700 $XDG_RUNTIME_DIR
GALLIUM_DRIVER=d3d12 timeout 25 weston --backend=headless --renderer=gl --socket=wl-probe >/tmp/weston.log 2>&1 &
sleep 4
grep -iE "renderer|GL_RENDERER|error|failed" /tmp/weston.log | head -8
WAYLAND_DISPLAY=wl-probe GALLIUM_DRIVER=d3d12 timeout 10 weston-simple-egl 2>&1 | grep -iE "fps|frames|error" | tail -3
'
say "done: send $OUT"
