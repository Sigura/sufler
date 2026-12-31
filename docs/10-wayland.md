# Wayland

Sufler starts on X11, because the notebook runs Plasma 5.27 on X11. Plasma 6 uses Wayland by default and its X11 session is being retired, so a move to the next Kubuntu release brings Wayland. Facts on this page are from memory and need a check on a Plasma 6 machine.

## The Desktop interface

Everything that touches the desktop goes through one interface with two implementations. The rest of Sufler does not know which one runs.

| Call | X11 now | Wayland later |
|---|---|---|
| Active window title | `xdotool` | KWin over D-Bus or a KWin script |
| Selected text | `xclip -o -selection primary` | `wl-paste --primary` |
| Screenshot | `import` | the desktop portal, or KWin's screenshot call with a permission in the app's desktop file |
| Global shortcuts | key grab | KDE's global shortcut service or the shortcuts portal |
| Find the screen a window is on | `xdotool getwindowgeometry` with `xrandr` | a KWin script |
| Keep a window from taking focus | KWin window rule | the default behaviour, plus a window rule |
| List screens | `xrandr` | KWin over D-Bus |
| Sound | PulseAudio commands | the same commands; PipeWire answers them |

`wmctrl` and `xdotool` do not see Wayland windows.

## What gets better

- Screen sharing goes through a portal where you pick one window or one screen, so sharing the whole desktop by mistake is harder.
- Plasma 6 is reported to have a way to keep chosen windows out of screen capture. If that holds, the window could stay hidden even on a shared screen. To check.
- A window cannot take the keyboard without being asked to, which is the rule Sufler wants.

## What gets harder

- Reading the active window and finding the screen it is on need KWin's own interfaces. Other Wayland desktops would need their own code.
- Screenshots ask for permission once.
- An app cannot place its own windows on Wayland. Sufler never places its window, you do, so this limit does not touch it.

## Order of work

1. Keep every desktop call behind the interface from the first piece.
2. Run the window and capture scenarios on X11.
3. When the notebook moves to Plasma 6, write the Wayland implementation and run the same scenarios again.
