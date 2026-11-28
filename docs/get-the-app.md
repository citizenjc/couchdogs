# Get the app

The Couchdogs app gives a phone, tablet, laptop, handheld or TV box its own home screen, running on your server. It is [Moonlight](https://moonlight-stream.org) with a few changes, so it streams with low lag and works with touch, mouse, keyboard and controllers.

## Download

From the [latest client release](https://github.com/citizenjc/couchdogs/releases?q=client-v&expanded=true):

| Device | File |
|---|---|
| Windows | `Couchdogs-windows-x64.zip` |
| macOS | `Couchdogs-macos.dmg` |
| Linux | `Couchdogs-linux-x86_64.AppImage` |
| Android (phones, tablets, handhelds, Android TV boxes) | `Couchdogs-android.apk` |

The LAN page's **Get the app** card links the latest release, where these files are attached; an install can point it at another build with `CLIENT_RELEASES_URL`.

## First open

The desktop builds are not signed yet, so each system warns once:

- **Windows:** SmartScreen says it protected your PC. Click **More info**, then **Run anyway**.
- **macOS:** open Couchdogs.app once, then go to **System Settings > Privacy & Security** and click **Open Anyway**.
- **Linux:** make the file runnable first: `chmod +x Couchdogs-linux-x86_64.AppImage`.

On Android, allow installing apps from your browser or file manager when it asks.

## Pair it

1. Open the app on the same network as the server. It finds Couchdogs by itself ("Looking for Couchdogs on your network"). If it does not, add the server by its address.
2. Pick the server. The app shows a four-digit PIN.
3. On the TV, a **Pair <device name>?** card appears. Type the PIN with the controller: Up and Down change a digit, Left and Right move, A sends.

   No TV? Run `./couchdogs pair` in the install folder and type the PIN there.

From then on the app opens straight into your Couchdogs home every time.

## Next to stock Moonlight

The Couchdogs app installs beside Moonlight; it does not replace it. Moonlight keeps working for other game-streaming servers. If you used Moonlight with this server before, the desktop app copies that pairing on its first start, so there is no new PIN.

Building the app yourself is covered in [client/README.md](https://github.com/citizenjc/couchdogs/blob/main/client/README.md).
