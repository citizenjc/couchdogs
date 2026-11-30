# Using Couchdogs

## Controls

Everything works with a controller or a remote. The same buttons work on every screen. The pad's names follow the pad in your hands (the **Button labels** choice at the top of Settings > **Controls** changes them if a pad reports the wrong maker); a remote's OK, Back and Menu never change.

| Action | Xbox pad | PlayStation pad | Nintendo pad |
|---|---|---|---|
| Open | A / OK | cross / OK | B / OK |
| Back | B / Back | circle / Back | A / Back |
| Options for the app you are on (stop it, uninstall it) | Menu | Options | plus |
| Go home from any app. On a screen you joined, leave it. | Guide (hold) | PS (hold) | Home (hold) |
| The same as holding Guide, for pads and keyboards without one | View or Esc (hold 1 s, alone) | Create or Esc (hold 1 s, alone) | minus or Esc (hold 1 s, alone) |

Settings > **Controls** shows this list on the TV, with the **Button labels** choice above it.

## Apps

Pick an app's tile to open it. Going home does not close it: its tile says **Running**, and opening it again picks up where you were, from any screen.

To close an app, highlight its tile, press Menu (Options on a PlayStation pad) and pick **Stop**. Anything you have not saved in the app is lost.

On a phone or tablet with no controller, swipe to scroll in watch apps: a quick flick glides on and slows, a tap is a click, and to use a slider hold still for a moment then drag. This works the same on Android Moonlight with trackpad mode off. Games keep the one-finger drag. An app in front shows a small menu badge at the top left: tap it for **Back** (the same as a remote's Back), **Home** (the same as holding Guide, so the app keeps running) or **Close <app>**, and tap anywhere else to dismiss it. It is there only when no controller is connected and you are not joined to another screen; connecting a pad hides it. A joined device's ring menu is **Back**, **Leave** and **Close <app>**.

Each app runs once per household. If it is already open on another screen, Couchdogs offers to [join that screen](#join-another-screen) instead.

## The store

Open **Store** on the home screen to add apps. Pick an app to see what it is and how much space it needs, then **Install**. It appears on the home screen when it is ready.

- **Update:** an installed app with a newer version shows **Update** on its tile in the store.
- **Uninstall:** pick the app in the store, or press Start on its home tile. Its settings and saves stay in your [data folder](data.md).
- **Missing an app?** [Ask for it](https://github.com/citizenjc/couchdogs-store/issues/new?template=app-request.yml), or [add it yourself](https://github.com/citizenjc/couchdogs-store#add-or-change-an-app).

Every app is checked against the store's signature before it installs, and each runs in its own container with a memory limit.

## Join another screen

Pick **Join** to see every screen in the house and what is on it. Join one and you see its picture, hear its sound, and your controller becomes another player there. Hold Guide to leave.

Ideas: watch the TV's Plex from the bedroom, join a friend's game on the handheld, or join a device from the TV.

On the screen being watched, Join lists who is watching, with **Stop sharing** to end it. To stop anyone joining a screen, turn off **Settings > Others can join this screen**.

## Controllers and remotes

**Pair one:** open **Settings > Bluetooth** on the TV. With nothing connected yet, a controller or remote in pairing mode pairs by itself within a few seconds. Plugging one into the server works too.

**Remotes:** keys reach the app in front, and the volume keys change the box's sound. A number pad types letters like an old phone (press 2 twice for B). Couchdogs has no HDMI-CEC, so the TV's own power, volume and input need a remote that learns the TV's IR codes. We suggest the BOXPUT BPR3S: Bluetooth, a number pad, and IR learning for those keys. Learning copies most remotes that use the common NEC code reliably; with Samsung and LG TVs only power, volume and input are known to work. Check it with your TV within the return window.

**Typing from your phone:** the [LAN page](#the-lan-page)'s **Type** box types into whatever screen you pick.

**Voice:** on a remote with a mic button, open an app's search box, press the mic and speak. The words are typed in. **Settings > Voice search** picks the languages it listens for.

## The LAN page

A web page for your phone or laptop, at `http://<server address>:8970`. Use it to pair devices, manage the store and type into a screen.

To sign in, open **Settings > Sign-in code** on any Couchdogs screen and type the six digits. The code changes every minute. Without a screen, run `./couchdogs code` in the install folder.

## Settings

| Setting | What it does |
|---|---|
| Devices | Paired devices: rename or forget them |
| Bluetooth | Pair controllers, remotes and keyboards (TV only) |
| Sign-in code | The code for the LAN page |
| Resolution | The TV's picture size (TV only) |
| Others can join this screen | Lets other screens join this one |
| Clock | 12-hour or 24-hour |
| Group apps by kind | Splits home and the store into Watch and Play |
| Voice search | The languages voice typing listens for (shown once a remote with a mic has been used) |
| Controls | The **Button labels** choice (Automatic, Xbox, PlayStation, Nintendo) and the gesture legend, in the names of the pad in your hands |
| About | The version, the LAN page address and the image revision |
